import logging
from pathlib import Path
from anthropic import AsyncAnthropic
from fastapi import Depends, FastAPI, HTTPException, Query, Security
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.security import APIKeyHeader
# from pydantic import BaseModel
import httpx
import asyncio
import secrets
import time

import datetime as dt
import json

# from . import clients, config, vectorstore
# from .betting import analyze, guidance_topics
from .betting_guidance import ingest_guidance
from .prompt import SYSTEM, build_prompt
from .betting import analyze, guidance_topics, rank_opportunities
from pydantic import BaseModel, Field
# from . import clients, config, portfolio, vectorstore

from . import clients, cloud_logging, config, news, portfolio, storage, tracking, vectorstore

cloud_logging.setup()
log = logging.getLogger("orchestrator")
API_DESCRIPTION = """
The public API behind The Better Bettor's web page. It predicts college football scores, compares them
with sportsbook lines, and tracks a weekly betting plan against the real results.

**Access code.** Endpoints that call the LLM or write data need the `X-Access-Code` header when the
server has a code set (it does on Cloud Run). On this page, click **Authorize** and enter the code.

**Typical weekly flow:** `POST /week` → `POST /allocate` → `POST /lock` (before kickoff) →
`POST /grade` (after the games) → `GET /performance`.

Team names must match the CFBD spelling exactly, e.g. `Ohio State`, `Texas A&M`, `Miami`.
The 2025 backtest found no edge over the closing line, so picks are paper picks (see `GET /status`).
"""

TAGS = [
    {"name": "Service", "description": "Health and the settings the web page needs on load."},
    {"name": "Matchup", "description": "One game: prediction, line comparison and an LLM analysis."},
    {"name": "Weekly plan", "description": "Every game in a week, suggested stakes, and a locked plan."},
    {"name": "Tracking", "description": "Grading locked plans against final scores and closing lines."},
]

GUARDED = {401: {"description": "Missing or wrong `X-Access-Code`"},
           502: {"description": "The ETL or regression service (or CFBD behind it) failed"}}

app = FastAPI(title="The Better Bettor API", version="3.0.0", description=API_DESCRIPTION,
              openapi_tags=TAGS)


def cors_options() -> dict | None:
    """CORSMiddleware settings for the Vercel-hosted page, or None to stay same-origin only."""
    if not (config.CORS_ORIGINS or config.CORS_ORIGIN_REGEX):
        return None
    return {"allow_origins": config.CORS_ORIGINS, "allow_origin_regex": config.CORS_ORIGIN_REGEX or None,
            "allow_methods": ["GET", "POST"], "allow_headers": ["Content-Type", "X-Access-Code"]}


if (cors := cors_options()) is not None:
    app.add_middleware(CORSMiddleware, **cors)
llm = AsyncAnthropic()  # reads ANTHROPIC_API_KEY from env


access_code_header = APIKeyHeader(name="X-Access-Code", auto_error=False,
                                  description="The team's access code (required when the server has one set)")


def require_code(x_access_code: str | None = Security(access_code_header)):
    """Guards the endpoints that spend money or write data. Staff get the code with the URL."""
    x_access_code = x_access_code or ""
    if config.ACCESS_CODE and not secrets.compare_digest(x_access_code.encode(), config.ACCESS_CODE.encode()):
        raise HTTPException(401, "That access code is not right. Enter the code at the top of the page.")



def _upstream_error(e: httpx.HTTPError) -> HTTPException:
    """Log a failed call to another service (an alert counts these) and turn it into a 502."""
    try:
        url = str(e.request.url)
    except RuntimeError:      # httpx raises when the error has no request attached
        url = None
    cloud_logging.event(log, "upstream_error", f"upstream service error: {e}", logging.WARNING, url=url)
    return HTTPException(502, f"Upstream service error: {e}")


@app.on_event("startup")
def load_vectors():
    """With no Qdrant server (Cloud Run), refill the in-memory collection from its snapshot."""
    if not config.QDRANT_URL:
        try:
            log.info("restored %d vector points", vectorstore.load_snapshot())
        except Exception:
            log.warning("could not restore the vector snapshot; starting empty", exc_info=True)


@app.get("/", include_in_schema=False)
def ui():
    return FileResponse(STATIC_DIR / "index.html")

@app.get("/health", tags=["Service"], summary="Liveness check")
def health():
    """Returns `{"status": "ok"}` when the service is up. The uptime check calls this."""
    return {"status": "ok"}


@app.get("/status", tags=["Service"], summary="App settings and paper mode")
def status():
    """What the web page needs on load: whether to ask for a code, whether picks are paper picks
    (the backtest's calibrated model weight was 0), and the calibration in use."""
    return {
        "access_code_required": bool(config.ACCESS_CODE),
        "paper_mode": config.PAPER_MODE,
        "backtest_season": config.CALIBRATION.get("season"),
        "settings": {"home_field_pts": config.HOME_FIELD_PTS, "margin_sd": config.MARGIN_SD,
                     "model_weight": config.MODEL_WEIGHT},
    }


STATIC_DIR = Path(__file__).parent / "static"

class PredictRequest(BaseModel):
    home_team: str = Field(description="Home team, CFBD spelling", examples=["Ohio State"])
    away_team: str = Field(description="Away team, CFBD spelling", examples=["Michigan"])
    season: int = Field(2026, description="Season whose stats feed the prediction")
    refresh: bool = Field(False, description="Re-scrape CFBD and re-embed both teams' stats first "
                                             "(needed once on an empty vector store; takes a few minutes)")


@app.post("/predict", dependencies=[Depends(require_code)], tags=["Matchup"],
          summary="Predict one game and write an LLM analysis", responses=GUARDED)
async def predict(req: PredictRequest):
    """Predicts both scores (the median of a Monte Carlo simulation), compares them with the betting
    line, retrieves both teams' stats and betting guidance from the vector store, and asks the LLM
    for an analysis with a "betting coach" section. One call costs one LLM request.

    Returns `predicted_score`, `odds`, `betting_analysis` (edge, probabilities and expected value per
    market), `narrative` (Markdown), `coach_topics`, `news` (recent Exa headlines per team; empty without
    an Exa key) and `plot_png_base64` (the score distributions)."""
    h, a, s = req.home_team, req.away_team, req.season
    try:
        if req.refresh:
            docs = await clients.etl_ingest([h, a], s)
            n = await asyncio.to_thread(vectorstore.upsert_documents, docs)
            # n = vectorstore.upsert_documents(docs)
            ingest_guidance()
            log.info("ingested %d documents", n)

        pred = await clients.regression_predict(h, a, s)
        odds = await clients.etl_odds(h, a, s)
    except httpx.HTTPError as e:
        raise _upstream_error(e)

    analysis = analyze(h, a, pred, odds)
    topics = guidance_topics(analysis)
    guidance = vectorstore.get_guidance(topics)
    q = "offense defense scoring efficiency recent form strength of schedule"
    home_ctx = await asyncio.to_thread(vectorstore.search_team, h, s, q)
    # home_ctx = vectorstore.search_team(h, s, q)
    away_ctx = vectorstore.search_team(a, s, q)
    home_news, away_news = await asyncio.gather(news.team_news(h), news.team_news(a))
    prompt = build_prompt(h, a, s, pred, odds, analysis, home_ctx, away_ctx, guidance, home_news, away_news)

    started = time.monotonic()
    msg = await llm.messages.create(
        model=config.ANTHROPIC_MODEL,
        max_tokens=4000,
        system=SYSTEM,
        messages=[{"role": "user", "content": prompt}],
    )
    narrative = "".join(b.text for b in msg.content if b.type == "text")
    usage = getattr(msg, "usage", None)
    cloud_logging.event(log, "llm_call", f"LLM analysis for {a} at {h}", model=config.ANTHROPIC_MODEL,
                        seconds=round(time.monotonic() - started, 1),
                        input_tokens=getattr(usage, "input_tokens", None),
                        output_tokens=getattr(usage, "output_tokens", None))
    return {
        "predicted_score": {h: pred["home_score"], a: pred["away_score"]},
        "odds": odds,
        "betting_analysis": analysis,
        "narrative": narrative,
        "coach_topics": topics, 
        "news": {h: home_news, a: away_news},
        "plot_png_base64": pred.get("plot_png_base64"),
    }

class WeekRequest(BaseModel):
    season: int = Field(2026, description="Season")
    week: int | None = Field(None, description="Week number; leave it out for the upcoming week", examples=[10])
    refresh: bool = Field(False, description="Re-scrape CFBD stats before predicting (a few minutes)")


@app.post("/week", dependencies=[Depends(require_code)], tags=["Weekly plan"],
          summary="Predict every game in a week and rank the bets", responses=GUARDED)
async def predict_week(req: WeekRequest):
    """Predicts every FBS-vs-FBS game in a week and runs the betting math on each (no LLM call).

    Returns `games` (prediction, 50% ranges, best line and analysis per game), `opportunities`
    (at most one bet per game with enough expected value, caution games last; pass this list to
    `/allocate`) and `skipped` (games with a team that has no stats yet)."""
    try:
        if req.refresh:
            await clients.etl_refresh(req.season)
        slate = await clients.etl_slate(req.season, req.week)
        batch = await clients.regression_predict_batch(
            [{"home_team": g["home_team"], "away_team": g["away_team"]} for g in slate["games"]],
            req.season,
        )
    except httpx.HTTPError as e:
        raise _upstream_error(e)

    preds = {(p["home_team"], p["away_team"]): p for p in batch["predictions"]}
    games = []
    for g in slate["games"]:
        h, a = g["home_team"], g["away_team"]
        pred = preds.get((h, a))
        if pred is None:          # regression skipped it (no stats for a team)
            continue
        games.append({
            **g,
            "predicted_score": {h: pred["home_score"], a: pred["away_score"]},
            "predicted_range_50": {h: pred["home_range_50"], a: pred["away_range_50"]},
            # "betting_analysis": analyze(h, a, pred, g["odds"]) if g["odds"] else None,
            "betting_analysis": analyze(h, a, pred, g["odds"], g.get("neutral_site", False)) if g["odds"] else None,
        })
    opportunities = rank_opportunities(games)
    cloud_logging.event(log, "week_predicted", f"week {slate['week']}: predicted {len(games)} games, skipped {len(batch['skipped'])}",
                        season=slate["season"], week=slate["week"], games=len(games),
                        skipped=len(batch["skipped"]), opportunities=len(opportunities))
    return {
        "season": slate["season"],
        "week": slate["week"],
        "opportunities": opportunities,
        "games": games,
        "skipped": batch["skipped"],
    }


class AllocateRequest(BaseModel):
    bankroll: float = Field(gt=0, description="Money set aside for betting, in dollars", examples=[1000])
    opportunities: list[dict] = Field(description='The "opportunities" list from `/week`')
    kelly_multiplier: float = Field(0.25, gt=0, le=1, description="Fraction of the Kelly stake (0.25 = quarter Kelly)")
    max_bet_pct: float = Field(0.03, gt=0, le=1, description="Cap on any single bet, as a fraction of the bankroll")
    max_total_pct: float = Field(0.15, gt=0, le=1, description="Cap on the whole week, as a fraction of the bankroll")
    include_caution: bool = Field(False, description="Stake caution-flagged games too")


@app.post("/allocate", tags=["Weekly plan"], summary="Suggest stakes for the week's bets")
def allocate(req: AllocateRequest):
    """Suggests how to spread a bankroll across the week's opportunities: fractional Kelly stakes
    with per-bet and weekly caps, plus a seeded Monte Carlo summary of the week's outcomes.
    Stateless and free: nothing is saved and no other service is called."""
    return portfolio.allocate(req.opportunities, req.bankroll, req.kelly_multiplier,
                              req.max_bet_pct, req.max_total_pct, req.include_caution)


def _data_version() -> dict | None:
    """The ETL's fingerprint of the stats file currently feeding the model, if any."""
    try:
        with open(Path(config.DATA_DIR) / "data_version.json") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class LockRequest(BaseModel):
    week: dict = Field(description="The `/week` response the plan was built from")
    allocation: dict = Field(description="The `/allocate` response being locked")


@app.post("/lock", dependencies=[Depends(require_code)], tags=["Weekly plan"],
          summary="Save the week's plan before kickoff",
          responses={**GUARDED, 409: {"description": "This week is already locked"}})
def lock_plan(req: LockRequest):
    """Saves every game's prediction and line plus the stakes, write-once, to
    `weeks/<season>/week-NN/plan.json` in the plans bucket. Games that already kicked off are
    dropped. A week can be locked once, so the record can't be edited after the fact."""
    plan = tracking.build_plan(req.week, req.allocation, dt.datetime.now(dt.timezone.utc), _data_version())
    path = f"{tracking.week_dir(plan['season'], plan['week'])}/plan.json"
    try:
        storage.write_json(path, plan)
    except FileExistsError:
        raise HTTPException(409, f"Week {plan['week']} is already locked; a locked plan can't be changed.")
    except Exception as e:
        log.exception("saving plan failed")
        raise HTTPException(502, f"Could not save the plan: {e}")

    if plan["data_version"]:     # keep the stats behind the plan, once per data version
        try:
            storage.write_file(f"stats/{plan['data_version']['id']}.csv",
                               str(Path(config.DATA_DIR) / "complete_df.csv"), "text/csv")
        except FileExistsError:
            pass
        except Exception:
            log.warning("could not save the stats snapshot", exc_info=True)
    cloud_logging.event(log, "plan_locked", f"locked week {plan['week']}: {len(plan['bets'])} bets",
                        season=plan["season"], week=plan["week"], bets=len(plan["bets"]),
                        total_staked=plan["total_staked"])
    return {"path": path, "bets": len(plan["bets"]), "total_staked": plan["total_staked"],
            "excluded_started": plan["excluded_started"]}


class GradeRequest(BaseModel):
    season: int = Field(2026, description="Season whose locked weeks to grade")


@app.post("/grade", dependencies=[Depends(require_code)], tags=["Tracking"],
          summary="Grade locked weeks against the final scores", responses=GUARDED)
async def grade_weeks(req: GradeRequest):
    """Grades every locked week that isn't fully graded yet: each bet's result and profit,
    closing-line value, and the model's error next to the market's. Saves `results.json` per week
    and returns the same season record as `GET /performance`."""
    now = dt.datetime.now(dt.timezone.utc)
    try:
        for week in tracking.locked_weeks(storage.list_paths(f"weeks/{req.season}/")):
            folder = tracking.week_dir(req.season, week)
            old = storage.read_json(f"{folder}/results.json")
            if old and old["complete"]:
                continue
            final = await clients.etl_slate(req.season, week)
            results = tracking.grade(storage.read_json(f"{folder}/plan.json"), final["games"], now)
            storage.write_json(f"{folder}/results.json", results, overwrite=True)
            cloud_logging.event(log, "week_graded", f"graded week {week}", season=req.season, week=week,
                                complete=results["complete"])
    except httpx.HTTPError as e:
        raise _upstream_error(e)
    return performance(req.season)


@app.get("/performance", tags=["Tracking"], summary="Season record so far",
         responses={502: {"description": "The plans bucket could not be read"}})
def performance(season: int = Query(2026, description="Season")):
    """The season's record from the stored plans and results: bets, profit, ROI, closing-line value
    and model-vs-market error, overall and per week. Reads only."""
    try:
        paths = storage.list_paths(f"weeks/{season}/")
        plans, results = {}, {}
        for week in tracking.locked_weeks(paths):
            folder = tracking.week_dir(season, week)
            plans[week] = storage.read_json(f"{folder}/plan.json")
            if f"{folder}/results.json" in paths:
                results[week] = storage.read_json(f"{folder}/results.json")
    except Exception as e:
        log.exception("reading plans failed")
        raise HTTPException(502, f"Could not read saved plans: {e}")
    return tracking.season_summary(season, plans, results)
