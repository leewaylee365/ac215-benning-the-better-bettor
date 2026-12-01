# Market Intelligence: Milestone 4 Addendum

## 1. Purpose

Market intelligence turns college-football news into traceable injury and
availability information. It serves team analysts who submit reports, review
extracted claims, and investigate possible new data providers. Readers can ask
questions against indexed reports and receive supporting quotations rather than
an unsupported injury prediction. It is a separate analyst service, not yet an
injury feed for the main app, and does not manage or modify the odds pipeline.

## 2. What is built

The branch contains a FastAPI service and a sign-in dashboard in
[`src/market_intelligence/static/index.html`](src/market_intelligence/static/index.html).
Paths below are relative to `market-intelligence/`; implementation files are in
`src/market_intelligence/`. The routes are implemented in `api.py`, except the
Gameplan and paper-agent routes installed by `gameplan.py` and `betting_agent.py`.
Analyst routes require allowlisted Google identity (`auth.py`); task routes use
worker authentication. Public entry points are `/`, `/health`, and `/api/v1/config`.

| API routes (prefix `/api/v1` unless shown otherwise) | Code and purpose |
|---|---|
| `GET /`, `GET /health`, `GET /api/v1/config` | `api.py`: dashboard, liveness, public sign-in configuration |
| `POST /reports/urls`, `/reports/uploads`, `/reports/feeds`; `GET /reports`, `/reports/{document_id}`, `/reports/{document_id}/detail` | `api.py`, `processor.py`: submit and inspect reports |
| `POST /reports/{document_id}/corrections`, `/reports/{document_id}/retry`; `DELETE /reports/{document_id}` | `api.py`, `deletion.py`: revisions, retry, deletion |
| `GET /signals`; `POST /signals/{signal_id}/review`, `/questions` | `repository.py`, `qa.py`: review claims and ask cited questions |
| `POST /source-evaluations`; `GET /source-evaluations`, `/source-evaluations/{evaluation_id}`; `POST /source-evaluations/{evaluation_id}/decision` | `source_evaluation.py`: documented provider capabilities and human decisions |
| `GET /pipelines/summary`, `/pipelines/runs`, `/pipelines/runs/{run_id}` | `pipeline_observability.py`: read-only pipeline monitoring |
| `GET /gameday/games`, `/gameday/games/{game_id}` | `gameday.py`: score forecasts, quotes, and analysis |
| `GET /gamereplay/games`, `/gamereplay/games/{game_id}`, `/gamereplay/runs`, `/gamereplay/runs/{run_id}`, `/gamereplay/runs/{run_id}/training-snapshots/{training_snapshot_id}`; `POST /gamereplay/runs`, `/gamereplay/runs/{run_id}/retry` | `game_replay.py`: historical paper replay, displayed as Gamehut |
| `POST /gameplan/preview`, `/gameplan/plans`; `GET /gameplan/plans`, `/gameplan/plans/{plan_id}`, `/gameplan/plans/{plan_id}/results` | `gameplan.py`: frozen paper plans and results |
| `GET /betting-agent/model`, `/betting-agent/recommendations/{recommendation_id}`, `/betting-agent/portfolios/{portfolio_id}/results`; `POST /betting-agent/recommendations`, `/betting-agent/recommendations/{recommendation_id}/approve` | `betting_agent.py`, `weekly_agent.py`: experimental, human-approved paper recommendations |
| `POST /tasks/process`, `POST /tasks/game-replay/tick` (no `/api/v1` prefix) | `api.py`, `task_queue.py`: report and replay workers |

**Sources and storage.** Analysts supply public HTTPS articles, authorized
PDF/TXT/Markdown uploads, RSS/Atom feeds, and public provider documentation
(`public_sources.py`, `upload_parser.py`, `api.py`). Gemini extracts structured
claims (`injury_extraction.py`); provider evaluation is advisory, not a provider
API integration. PostgreSQL/Cloud SQL stores reports, signals, reviews, and
evaluations (`database.py`, `repository.py`); analysis also reads existing
`game_tracker` game/score/quote and `pipeline_ops` telemetry tables.
Cloud Storage holds uploads and permitted report text (`content_storage.py`).
Vertex AI RAG Engine indexes text using `RagManagedDb` (`rag_engine.py`);
`qa.py` checks citations against stored source metadata and exact quotations.
These paths are checked in code and exercised with fakes; this addendum does
not claim a fresh live-cloud verification.

## 3. Architecture

```mermaid
flowchart LR
    S["Public articles, feeds,<br/>authorized uploads, provider docs"]
    I["FastAPI ingestion<br/>and analyst sign-in"]
    T["Cloud Tasks worker<br/>fetch / parse / Gemini extraction"]
    DB[("PostgreSQL / Cloud SQL<br/>claims, reviews, evaluations")]
    GCS[("Cloud Storage<br/>permitted text / uploads")]
    RAG[("Vertex AI RAG Engine<br/>RagManagedDb index")]
    A["FastAPI reads / review / Q&A"]
    U["Analyst dashboard"]
    O[("Existing game, quote,<br/>score and telemetry tables")]
    S --> I --> T
    I -->|"metadata / evaluations"| DB
    T --> DB
    T --> GCS --> RAG
    DB --> A
    RAG --> A
    O --> A
    A --> U
```

## 4. Testing

Run on 2026-12-01, from `market-intelligence/`, on `mi-addendum` based on
`milestone4` commit `5026af6`, using Python 3.11.14:

```sh
uv sync --extra test
uv run --with pytest-cov pytest --cov=market_intelligence
```

**Result: 251 passed, 24 skipped, 0 failed; total line coverage 67%**
(5,245 statements, 1,752 missed). The 24 skips were 22 canonical PostgreSQL
cases and two pipeline PostgreSQL cases; disposable database URLs were not set.
Tests cover API behavior, parsing, extraction, processing, citation rejection,
source evaluation, analysis, and paper-plan logic. Cloud/model dependencies use
fakes. Dashboard checks inspect HTML and JavaScript syntax, not a complete
browser journey. **These tests do not yet run in CI**: the existing workflow
targets `cfb-predictor/`, not this service.

## 5. Known gaps

- The main Matchup availability card remains a placeholder; no integration is
  delivered here. Injury extraction and research forecasts are not evidence of
  improved prediction accuracy.
- Live cloud behavior and database persistence were not established by this
  test run. Repository coverage is only 15%; deletion is 34%. Cloud setup,
  permissions, and external SQL migrations remain prerequisites.
- Websites can block fetching; source permission and licensing require human
  judgment. Upload revision replacement is not implemented.
- Citation checks establish quotation provenance, not medical truth or that
  every generated sentence is fully supported. Human review remains necessary.
- Generic Gameday failures hide the underlying exception in the API response
  and log only "Gameday read unavailable," limiting diagnosis (`api.py`).
- No service-specific lint/coverage gate or automated browser workflow is
  configured. The run emitted 15 dependency/deprecation warnings.

## 6. Milestone 5 plan

Connect reviewed availability signals to the Matchup page's **"Coming in
Milestone 5"** card, without automatically changing model scores:

1. Define a small response contract: game/team/player, availability status,
   report timestamp, review state, and supporting source link/quotation.
2. Resolve team and game identities; return only current, approved evidence.
   Define freshness, conflicts, corrections, and deletion behavior.
3. Add a read-only service endpoint and an authenticated orchestrator client;
   keep credentials out of the browser and bound request timeouts.
4. Replace the placeholder with cited availability information plus loading,
   empty, stale, and unavailable states.
5. Add contract, database, and browser tests and service CI; verify an end-to-end
   staging flow before deployment. Evaluate signal quality separately before
   considering any effect on predictions.
