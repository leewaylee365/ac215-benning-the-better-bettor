## The Better Bettor
# Milestone 3: Training, Deployment and Operations in Google Cloud

Course: AC215/E115  |  Fall 2026

Team: Liwei Li   |  Dilzafer Singh  |  Michael Benning

The "Better Bettor" predicts college football scores using the most recently published statistical data, compares them with online sportsbook lines, retrieves the key supporting stats from a vector database, and produces a written analysis with a "betting coach" section. It also proposes and builds a weekly betting plan across every game on the schedule and grades that plan against the real results.

The popularity of wagering on collegiate and professional sports has exploded.  According to the [NCAA](https://www.ncaa.org/media-center-ncaa-releases-sports-wagering-survey-data/), 58% of 18–22-year-olds have engaged in at least one sports betting activity, and on college campuses, over 67% of students are bettors.  In 2024, over [$10 billion](https://www.collegefootballpoll.com/news/why-betting-on-college-football-has-become-more-popular-than-ever-before/) was wagered on college football alone.

**The live app:** can be found at https://bettor-orchestrator-541963950064.us-central1.run.app (the access code needed for predictions is shared with course staff separately).
The Milestone 2 write-up is preserved in [cfb-predictor/docs/milestone2/README.md](cfb-predictor/docs/milestone2/README.md).

## Contents

- [1. Milestone 3 at a Glance](#1-milestone-3-at-a-glance)
- [2. Architecture](#2-architecture)
- [3. Model Training with Weights & Biases on Vertex AI](#3-model-training-with-weights--biases-on-vertex-ai)
- [4. Vertex AI Pipeline and the Backtest](#4-vertex-ai-pipeline-and-the-backtest)
- [5. Serverless Deployment on Cloud Run](#5-serverless-deployment-on-cloud-run)
- [6. Production Monitoring](#6-production-monitoring)
- [7. API Documentation and Tests](#7-api-documentation-and-tests)
- [8. Running the App Locally](#8-running-the-app-locally)
- [9. Notes, Limitations and Next Steps](#9-notes-limitations-and-next-steps)

## 1. Milestone 3 at a Glance

| Objective | What was built | Details |
|---|---|---|
| Experiment tracking and cloud training | A reproducible training container that logs every run (settings, metrics, charts, dataset and model) to Weights & Biases and runs as a Vertex AI custom job | [Section 3](#3-model-training-with-weights--biases-on-vertex-ai), [model_training/README.md](cfb-predictor/src/model_training/README.md) |
| Serverless deployment | The three app services on Cloud Run, scaling to zero, with private service-to-service calls, secrets in Secret Manager and data in Cloud Storage | [Section 5](#5-serverless-deployment-on-cloud-run), [cloud_run_deployment.md](cfb-predictor/docs/cloud_run_deployment.md) |
| ML pipeline | A four-step Vertex AI Pipeline: prepare → train → backtest → evaluate, which promotes a model to production only if it passes its checks and outperforms the legacy model | [Section 4](#4-vertex-ai-pipeline-and-the-backtest) |
| Monitoring | Structured logs, five log-based metrics, an uptime check, three email alerts and a dashboard in Cloud Monitoring | [Section 6](#6-production-monitoring), [monitoring.md](cfb-predictor/docs/monitoring.md) |
| Documented and tested API | OpenAPI (Swagger) documentation for all three services, 93 automated tests, and GitHub Actions running them on every push | [Section 7](#7-api-documentation-and-tests), [api.md](cfb-predictor/docs/api.md) |

It should be noted the app itself has grown since Milestone 2. Where the app initially produced a single-game analysis, the **weekly workflow** predicts every FBS-vs-FBS game in the week's schedule, ranks the betting opportunities, suggests stakes with fractional Kelly sizing, locks the plan before kickoff, and grades it afterwards against final scores and closing lines.

## 2. Architecture

In Milestone 2, the app ran as four Docker Compose containers on a single VM. In Milestone 3, the same code runs serverless on Cloud Run, and the model it serves now comes from a training pipeline instead of a notebook.

```mermaid
flowchart LR
    user([Browser]) -->|HTTPS| orch

    subgraph run[Cloud Run]
        orch[bettor-orchestrator<br/>UI + API + in-memory Qdrant]
        etl[bettor-etl<br/>private]
        reg[bettor-regression<br/>private]
    end

    orch -->|ID token| etl
    orch -->|ID token| reg
    orch --> llm[Anthropic API]
    etl --> cfbd[CFBD API]

    subgraph gcs[Cloud Storage]
        data[(app-data<br/>season stats)]
        plans[(weekly-plans<br/>plans, results,<br/>vector snapshot)]
        prod[(ml/production<br/>model + calibration)]
    end

    etl -->|writes| data
    reg -->|reads| data
    reg -->|reads| prod
    orch -->|reads| prod
    orch <--> plans

    subgraph vertex[Vertex AI Pipeline]
        p1[prepare] --> p2[train] --> p3[backtest] --> p4[evaluate]
    end
    p2 -.->|runs and artifacts| wandb[Weights & Biases]
    p4 -->|promotes| prod
```

| Cloud Run service | Folder | Access | Role |
|---|---|---|---|
| `bettor-orchestrator` | `cfb-predictor/src/orchestrator/` | Public; the costly endpoints need an access code | Web page and API; coordinates the other services, the vector search and the LLM call |
| `bettor-etl` | `cfb-predictor/src/etl_worker/` | Private | Scrapes CFBD stats, builds text chunks, fetches games and betting lines |
| `bettor-regression` | `cfb-predictor/src/regression_service/` | Private | Monte Carlo score predictions from the promoted model |

What changed moving from Compose to Cloud Run:

- **Shared data.** The `cfb_data` Docker volume became the bucket `gs://bettor-project-app-data`, mounted at the same path in each service, so the code did not change.
- **Vector database.** There is no longer a separate Qdrant server. Qdrant now runs in memory inside the orchestrator and is restored at startup from a snapshot in the plans bucket. That is why the orchestrator runs as a single instance.
- **The model.** The regression service loads whatever the pipeline last promoted to `gs://bettor-project-ml/production/`, rather than a model file baked into the image.
- **Security.** The ETL and regression services accept calls only from the orchestrator's service account (Google ID tokens). API keys and the access code live in Secret Manager.

From a functionality perspective, Milestone 3 adds the opportunity for users to view a prioritized list of the week's college football betting opportunities (versus one individual matchup), accompanied by suggested individual bets.  In addition, Milestone 3 enables tracking of betting outcomes from week to week.

## 3. Model Training with Weights & Biases on Vertex AI

The Milestone 2 model was trained in a Jupyter notebook. For Milestone 3, that notebook became a script, `train.py`, packaged in a container (`cfb-predictor/src/model_training/`) that runs the same way on a laptop, as a Vertex AI custom job, or as a step of the pipeline.

**What the model learns.** Each training row is one team in one game (12,257 rows, 2018–2025). A gradient-boosted random forest regressor predicts that team's points from 68 game statistics (success rate, explosiveness, predicted points added and others). At prediction time, the regression service feeds it Monte Carlo samples of each team's games played this season.

**What every run records in W&B** (project `better-bettor`):

| Where | What |
|---|---|
| Run config | Every training argument, the data's sha256 fingerprint, row counts, seasons, the git commit, the scikit-learn version |
| Metrics | Train and test MAE, RMSE, R², residual standard deviation |
| Charts | Top 20 feature importances |
| Artifacts | The dataset it read (`cfb-team-games`) and the model it produced (`points-model-gb`) |

The model is tested on a single, whole held-out season (2025), not a random 20% of rows, so it is judged on games later than anything it trained on.

| | Test MAE (points) | Test RMSE | Test R² |
|---|---|---|---|
| Gradient boosting, 2025 held out | 4.84 | 6.20 | 0.811 |

**Running it on Vertex AI.** `scripts/setup_gcp.sh` (run once) creates the bucket, the Artifact Registry repository and a dedicated `bettor-trainer` service account, and stores the W&B and CFBD keys in Secret Manager. `scripts/train_vertex.sh` builds the image, tags it with the git commit, and submits the custom job. The job reads the W&B key from Secret Manager at startup, so the key never appears in the job's settings.

```bash
cd cfb-predictor/src/model_training
bash scripts/setup_gcp.sh                                    # once
bash scripts/train_vertex.sh                                 # gradient boosting, 2025 held out
bash scripts/train_vertex.sh --model rf --n-estimators 200   # another experiment, side by side in W&B
```

These are scikit-learn tree models on approximately 12,000 rows; they train in about 30 seconds on one CPU machine, so GPU or distributed training does not apply.

The custom job finished on Vertex AI, with the image tagged by its git commit:

![Vertex AI custom job](cfb-predictor/docs/milestone3/images/wandb_snap8.png)

The job's logs show it signing in to W&B and reporting the test metrics:

![Job logs: W&B sign-in](cfb-predictor/docs/milestone3/images/wandb_snap1.png)
![Job logs: metrics](cfb-predictor/docs/milestone3/images/wandb_snap2.png)

In W&B, the run's feature importances and test metrics:

![W&B feature importances](cfb-predictor/docs/milestone3/images/wandb_snap3.png)
![W&B test RMSE and MAE](cfb-predictor/docs/milestone3/images/wandb_snap4.png)
![W&B test residual SD and R²](cfb-predictor/docs/milestone3/images/wandb_snap5.png)

The training data is versioned as a W&B artifact, with its row count, sha256 and Cloud Storage location:

![W&B dataset artifact](cfb-predictor/docs/milestone3/images/wandb_snap7.png)
![W&B dataset metadata](cfb-predictor/docs/milestone3/images/wandb_snap6.png)

The model artifact records the full run configuration, including the git commit and data fingerprint, so any run can be reproduced:

![W&B model artifact](cfb-predictor/docs/milestone3/images/wandb_snap10.png)

The training data and each run's model files in Cloud Storage:

![Cloud Storage ML bucket](cfb-predictor/docs/milestone3/images/wandb_snap9.png)

## 4. Vertex AI Pipeline and the Backtest

Training a model is only half the question. The other half is whether it would have made money against online sportsbooks. The pipeline (`pipeline.py`, Kubeflow Pipelines SDK) answers both, every run, in four steps:

| Step | Script | What it does |
|---|---|---|
| prepare | `prepare.py` | Validates the training data and fetches the backtest season's games, scores and closing lines from CFBD |
| train | `train.py` | Trains on the seasons prior to the backtest season and logs the run to W&B |
| backtest | `backtest.py` | Replays the held-out season week by week, as the app would have seen it, and calibrates the betting settings |
| evaluate | `evaluate.py` | Promotes the model and calibration to `production/` only if they pass the checks |

```bash
bash scripts/run_pipeline.sh                # build the image, compile and submit
bash scripts/run_pipeline.sh --no-promote   # a dry run that leaves production alone
```

**The backtest.** For each game of the 2025 season from week 4 on, the backtest predicts both team's scores using only that season's earlier games, so nothing from the future leaks in. It then calibrates three settings the app uses: home-field advantage, the spread of actual margins around the prediction, and how much weight the model gets against the market's own probability. Finally it replays the app's betting rules and grades every bet.

**The promotion checks.** The calibrated settings must be in a plausible range, and a new model may not be worse than production's on the same held-out season. Before replacing production, the old files are copied to `production-archive/`, so a promotion can be rolled back.

**The 2025 results** (601 games, weeks 4–16):

| | Model | Market (closing line) |
|---|---|---|
| Mean absolute error of the final margin | 13.5 points | 11.8 points |
| Against the spread, picking every game | 49.6% | — |

With the app's default settings, the model would have made 461 bets and gone 214–244–3, a +0.6% return against the +15.4% return its edges suggested. The calibrated model weight came out at 0: the market alone predicted winners better than any blend with the model. This is an honest and important result. The app in its current form shows the calibration on screen and labels its picks as **paper picks**, a tracked experiment rather than advice, and the 2025 backtest is the yardstick for improving the model.

The pipeline completed all four steps (prepare, train, backtest, evaluate):

![Vertex AI pipeline graph](cfb-predictor/docs/milestone3/images/vertex_ai-pipeline1.png)
![Vertex AI pipeline logs](cfb-predictor/docs/milestone3/images/vertex_ai-pipeline2.png)

The promoted files in `gs://bettor-project-ml/production/`, and the promotion decision with each check and its warning:

![Production folder](cfb-predictor/docs/milestone3/images/vertex_ai-pipeline3.png)
![promotion.json](cfb-predictor/docs/milestone3/images/promotion-json-output.png)

## 5. Serverless Deployment on Cloud Run

Two scripts in `cfb-predictor/scripts/` do the whole deployment, and both are safe to rerun:

```bash
cd cfb-predictor
bash scripts/setup_cloud_run.sh        # once: APIs, buckets, service accounts, secrets
bash scripts/deploy_cloud_run.sh       # build, push and deploy all three services
bash scripts/deploy_cloud_run.sh bettor-orchestrator   # redeploy one service
```

Each deploy tags the images with the git commit and creates a new Cloud Run revision, so rolling back is one command (see [cloud_run_deployment.md](cfb-predictor/docs/cloud_run_deployment.md)). The script finishes by checking `/health` and `/status` on the new revision.

| Service | Memory / CPU | Max instances | Reads / writes |
|---|---|---|---|
| `bettor-orchestrator` | 2 GiB / 2 | 1 | Season stats (read), the production calibration, the plans bucket |
| `bettor-etl` | 1 GiB / 1 | 2 | Season stats (write) |
| `bettor-regression` | 2 GiB / 2 | 2 | Season stats (read), the production model |

The list of Cloud Run Services:
![Cloud run services list](cfb-predictor/docs/milestone3/images/cloud_run_svc_snap1.png)

All three scale to zero, so the app costs nothing when idle and the VM no longer needs to run. A first request after a quiet spell typically takes about 20 seconds while an instance starts.

**Web page on Vercel.** The same page can also be hosted on Vercel, calling this API directly (the orchestrator allows the Vercel origin with `CORS_ORIGIN_REGEX`). See [vercel_deployment.md](cfb-predictor/docs/vercel_deployment.md).

**Access.** The web page and the read-only endpoints are public. The endpoints that call the LLM, call CFBD or write data (`/predict`, `/week`, `/lock`, `/grade`) need an access code, entered once at the top of the page.

The top of the web page:
![Cloud run access](cfb-predictor/docs/milestone3/images/cloud_run_app_snap1.png)

**Problems found and fixed in the cloud.** CFBD occasionally took longer than the ETL's 15-second timeout from Cloud Run (particularly early in the week soon after publishing statistics from the previous weekend), which surfaced as 502 errors in the app. The logs pointed straight to it; all CFBD calls now go through one helper (`cfbd.py`) with a 60-second timeout and three retries.


## 6. Production Monitoring

`scripts/setup_monitoring.sh` sets up everything below in Cloud Logging and Cloud Monitoring, and is safe to rerun.

- **Structured logs.** On Cloud Run, each service writes one JSON object per log line, with named events for the things worth counting: `llm_call` (with seconds and tokens), `week_predicted`, `plan_locked`, `week_graded`, `upstream_error`, `cfbd_retry`, `scrape_failed` and others.
- **Log-based metrics.** Five counters built from those logs: server errors, CFBD retries, data failures, LLM calls and locked plans.
- **Uptime check.** `/health` on the public URL every 15 minutes, from several regions.
- **Alerts by email.** A server error, the app going down, or more than 40 LLM analyses in an hour (a sign that someone other than the team has the access code, which costs money).
- **Dashboard.** Eight charts and a log panel: requests and latency by service, errors, CFBD retries, LLM calls and plans, memory use, running instances, and recent warnings.

[monitoring.md](cfb-predictor/docs/monitoring.md) lists every event and metric, and the log queries to investigate each alert.

The "Better Bettor" dashboard:

![Monitoring dashboard](cfb-predictor/docs/milestone3/images/monitoring_snap1.png)
![Requests by service](cfb-predictor/docs/milestone3/images/monitoring_snap2.png)
![Running instances](cfb-predictor/docs/milestone3/images/monitoring_snap4.png)
![Warnings and errors panel](cfb-predictor/docs/milestone3/images/monitoring_snap3.png)

The instance count shows the services scaling up for a session and back toward zero afterwards, and the request count shows only successful (2xx) responses:

![Instance count in Metrics Explorer](cfb-predictor/docs/milestone3/images/monitoring_snap5.png)
![Request count in Metrics Explorer](cfb-predictor/docs/milestone3/images/monitoring_snap6.png)

The three alert policies, and one in detail with its email channel and the documentation sent with the alert:

![Alert policies](cfb-predictor/docs/milestone3/images/alerts_snap1.png)
![Server errors policy](cfb-predictor/docs/milestone3/images/alerts_snap2.png)

## 7. API Documentation and Tests

**Documentation.** Each service is a FastAPI app, so its OpenAPI documentation is generated from the code and can't drift from what the service actually accepts. The public API's documentation is live at [`/docs`](https://bettor-orchestrator-541963950064.us-central1.run.app/docs) (Swagger UI) and [`/redoc`](https://bettor-orchestrator-541963950064.us-central1.run.app/redoc). Every endpoint has a summary and description, every request field is described with an example, and the possible errors are listed. Clicking **Authorize** and entering the access code lets a reader try the guarded endpoints from the page. [api.md](cfb-predictor/docs/api.md) adds an endpoint table, the error codes, a curl walk-through of the weekly flow, and how to open the two private services' documentation.

| Method and path | Access code | What it does |
|---|---|---|
| `GET /health` | No | Liveness check |
| `GET /status` | No | Whether a code is needed, paper mode, and the calibration in use |
| `POST /predict` | Yes | One game: prediction, line comparison, retrieved stats and an LLM analysis |
| `POST /week` | Yes | Every game in a week, with the betting math and ranked opportunities |
| `POST /allocate` | No | Fractional Kelly stakes for the week's opportunities |
| `POST /lock` | Yes | Saves the week's plan, write-once, before kickoff |
| `POST /grade` | Yes | Grades locked weeks against final scores and closing lines |
| `GET /performance` | No | The season record so far |

![Swagger UI](cfb-predictor/docs/milestone3/images/api_docs_snap1.png)
![Authorize with the access code](cfb-predictor/docs/milestone3/images/api_docs_snap2.png)
![The /predict endpoint](cfb-predictor/docs/milestone3/images/api_docs_snap4.png)
![A live /predict call from the docs page](cfb-predictor/docs/milestone3/images/api_docs_snap5.png)

**Tests.** Every service has a `unittest` suite. External services (CFBD, the Anthropic API, Google Cloud, W&B) are mocked, so the 93 tests run offline in seconds and need no keys.

| Suite | Tests | What they cover |
|---|---|---|
| `orchestrator` | 35 | Every endpoint over HTTP, the access code, the published API contract, betting math, Kelly stakes, write-once plans, grading, service sign-in, the vector snapshot, structured logs |
| `etl_worker` | 16 | Ingest, odds and slate, including error handling, the upcoming-week logic, CFBD retries |
| `regression_service` | 6 | Single and batch predictions, unknown teams and seasons, missing data |
| `model_training` | 36 | Data preparation, training, the backtest and calibration, promotion checks, the compiled pipeline |

`tests/test_api_docs.py` tests the documentation itself: every endpoint is listed and described, the guarded endpoints declare the access code and their errors, and the header works the way the docs say.

GitHub Actions ([`.github/workflows/cfb-predictor-tests.yml`](.github/workflows/cfb-predictor-tests.yml)) runs the four suites in parallel on every push and pull request that touches `cfb-predictor/`. To run a suite yourself:

```bash
cd cfb-predictor/src/orchestrator
uv run --python 3.12 --frozen python -m unittest discover -s tests -v
```
The orchestrator tests:

![GitHub Actions](cfb-predictor/docs/milestone3/images/ci_run_snap1.png)


## 8. Running the App Locally

Docker Compose still runs the whole app on a laptop or VM, with a Qdrant container instead of the in-memory store. It needs Docker, a [collegefootballdata.com](https://collegefootballdata.com) API key and an Anthropic API key. An [Exa](https://exa.ai) API key (`EXA_API_KEY`) is optional: with it, the matchup analysis adds recent team news (injuries, suspensions, weather); without it, the app runs exactly as before.

```bash
git clone https://github.com/leewaylee365/ac215-benning-the-better-bettor.git
cd ac215-benning-the-better-bettor/cfb-predictor
cp .env.example .env            # then add ANTHROPIC_API_KEY and CFBD_API_KEY
docker compose up --build -d
```

Open http://localhost:8003/ (Compose maps the orchestrator's port 8000 to 8003 on the host). On the first run, tick **Refresh data first** (or send `"refresh": true` to `/predict`) to load stats into the empty database. Team names must match the CFBD spelling exactly: **Ohio State**, not **Ohio St**. The Milestone 2 README has the full walk-through, data versioning and RAG details.

## 9. Notes, Limitations and Next Steps

- **The model has no edge over the market yet.** The backtest discussion in Section 4 above details this, and the app says so on the webpage. Not surprisingly, the model, not the betting rules, is what needs to improve. Naturally, given the scope of the course, development of a model to compete with online sportsbooks was not the priority focus of this project.  The backtest now gives every model change an honest yardstick.
- **One season is a small sample.** 601 games is enough to see that the model trails the closing line, but too few to tune the betting thresholds, so they are reported on rather than tuned.
- **The orchestrator runs as one instance**, because the vector store lives in its memory. That is plenty for a class project; a larger deployment would move Qdrant back to its own server.
- **Other team components.** `odds-pipeline/` ingests NCAAF odds and scores on a schedule into Cloud SQL, and `market-intelligence/` is a separate Cloud Run service that uses Gemini on Vertex AI to extract injury signals from news, with a Vertex AI RAG corpus for cited questions. Connecting the injury signals to the predictions is a natural next step.
- **Milestone 4.** In addtion to specific Milestone 4 deliverables, the project will focus on improving the user interface: making it as clean and inviting as possible, taking cues from online sportsbooks and prediction-market sites such as Kalshi and Polymarket.

