import json
import logging
import os
import re

log = logging.getLogger("orchestrator")

QDRANT_URL = os.getenv("QDRANT_URL", "http://vector-db:6333")   # empty = embedded in this process (Cloud Run)
ETL_URL = os.getenv("ETL_URL", "http://etl-worker:8001")
REGRESSION_URL = os.getenv("REGRESSION_URL", "http://regression-service:8002")
SERVICE_AUTH = os.getenv("SERVICE_AUTH", "") == "true"          # sign calls to private Cloud Run services
ACCESS_CODE = os.getenv("ACCESS_CODE", "")                      # empty = no code needed (laptop)
# Browser origins allowed to call the API from another site (the Vercel-hosted page): exact
# origins, separated by spaces or commas, and/or a regex for preview URLs. Empty = same-origin only.
def split_origins(value: str) -> list[str]:
    return [o for o in re.split(r"[\s,]+", value) if o]


CORS_ORIGINS = split_origins(os.getenv("CORS_ORIGINS", ""))
CORS_ORIGIN_REGEX = os.getenv("CORS_ORIGIN_REGEX", "")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
# Optional: recent team news from Exa. Leave EXA_API_KEY unset to skip the news lookup
EXA_API_KEY = os.getenv("EXA_API_KEY")
EXA_NEWS_DAYS = int(os.getenv("EXA_NEWS_DAYS", "7"))
COLLECTION = "cfb_stats"
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
GCS_BUCKET = os.getenv("GCS_BUCKET", "")           # empty = save plans to PLANS_DIR instead
PLANS_DIR = os.getenv("PLANS_DIR", "/app/plans")
DATA_DIR = os.getenv("DATA_DIR", "/app/data")       # the ETL's complete_df.csv and data_version.json
VECTOR_SNAPSHOT = "vector-store/snapshot.json"      # embedded Qdrant's saved copy, in the plans store
CALIBRATION_PATH = os.getenv("CALIBRATION_PATH", "")  # the pipeline's calibration.json; empty = the defaults below


def _load_calibration() -> dict:
    """The settings the pipeline promoted, or {} to use the defaults. Read once at startup,
    so a new promotion reaches the app on its next cold start or redeploy."""
    if not CALIBRATION_PATH:
        return {}
    try:
        with open(CALIBRATION_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        log.warning("could not read %s; using the default calibration", CALIBRATION_PATH, exc_info=True)
        return {}


CALIBRATION = _load_calibration()
# Std dev of the actual final margin around a pre-game prediction. College football
# margins vs. even the closing line have a std dev of roughly 15 points.
MARGIN_SD = CALIBRATION.get("margin_sd", 15.0)
# The regression has no home/away feature, so add home-field points (not at neutral sites).
HOME_FIELD_PTS = CALIBRATION.get("home_field_pts", 3.0)
# Weight on the model when blending its win probability with the market's (0 = trust
# the market, 1 = trust the model). Deliberately not read from the calibration: a backtest
# weight of 0 means no bets at all, so the app stays at 0.5 and labels its picks as paper
# picks (PAPER_MODE) to keep the live track record going.
MODEL_WEIGHT = 0.5
PAPER_MODE = CALIBRATION.get("model_weight") == 0
# CFBD lines don't include spread prices; assume the standard -110.
SPREAD_PRICE = -110
