## The Better Bettor
# Milestone 5: Kubernetes, Scaling, Continuous Deployment and Automated Retraining

Course: AC215/E115  |  Fall 2026

Team: Liwei Li   |  Dilzafer Singh  |  Michael Benning

The "Better Bettor" predicts college football scores using the most recently published statistical data, compares them with online sportsbook lines, and offers an LLM-driven "betting coach" to explain what the numbers mean in terms of a betting opportunity. Users see every scheduled game of the week - prioritized by potential value, research a matchup with the coach, size a weekly betting plan, lock it before kickoff, and grade it against real outcomes. It is an educational project: the model has not been shown to beat the market, and the app says so.

**Try it live:** [bettor-web-541963950064.us-central1.run.app](https://bettor-web-541963950064.us-central1.run.app). The app asks for an access code (shared with the teaching staff) the first time it loads the week's games, since that and the coach's analysis run the model and the LLM; the code is remembered until the browser tab is closed. A first visit after a quiet spell can take about 20 seconds while Cloud Run starts the services.

**Video:** [The Better Bettor, Milestone 5](https://www.youtube.com/watch?v=XNSXRJD4Q3o)  |  **Blog post:** [The Better Bettor on the AC215 projects site](https://harvard-iacs.github.io/AC215-Projects/projects/ac215-fall-2026/the-better-bettor/)

Previous milestone documentation: [Milestone 4](cfb-predictor/docs/milestone4/README.md) (app design, frontend, CI and testing), [Milestone 3](cfb-predictor/docs/milestone3/README.md) (training, pipeline, Cloud Run, monitoring) and [Milestone 2](cfb-predictor/docs/milestone2/README.md) (the app's services and data).

## Contents

- [1. Milestone 5 at a Glance](#1-milestone-5-at-a-glance)
- [2. The App](#2-the-app)
- [3. Kubernetes Deployment](#3-kubernetes-deployment)
- [4. Scaling Demonstration](#4-scaling-demonstration)
- [5. Continuous Deployment](#5-continuous-deployment)
- [6. Automated Retraining](#6-automated-retraining)
- [7. Continuous Integration and Testing](#7-continuous-integration-and-testing)
- [8. Market Intelligence](#8-market-intelligence)
- [9. Setup and Running Locally](#9-setup-and-running-locally)
- [10. Deploying to Google Cloud](#10-deploying-to-google-cloud)
- [11. Using the App](#11-using-the-app)
- [12. Known Issues and Limitations](#12-known-issues-and-limitations)

## 1. Milestone 5 at a Glance

| Objective | What was built | Details |
|---|---|---|
| Kubernetes deployment | The whole app on **GKE Autopilot**, created and updated with **Pulumi** (Python). Qdrant now runs as its own service with a persistent disk, so the API is stateless and can scale out | [Section 3](#3-kubernetes-deployment), [gke_deployment.md](cfb-predictor/docs/gke_deployment.md) |
| Scaling | HorizontalPodAutoscalers on the orchestrator, regression service and web front end. A Locust load test took the orchestrator from 1 to 3 pods and back, with no failed requests | [Section 4](#4-scaling-demonstration) |
| Continuous deployment | Every merge to `main` runs the full test suite, then builds and deploys to Cloud Run (and to GKE when the cluster is up). GitHub signs in to Google Cloud with Workload Identity Federation, so no keys are stored | [Section 5](#5-continuous-deployment), [continuous_deployment.md](cfb-predictor/docs/continuous_deployment.md) |
| Automated retraining | A weekly workflow refreshes the season's stats, runs the Vertex AI Pipeline, and promotes the new model only if it does at least as well as production on the same held-out games, then rolls it out | [Section 6](#6-automated-retraining), [retraining.md](cfb-predictor/docs/retraining.md) |
| CI and testing | 279 tests in 8 parallel CI jobs, each with a 70% coverage floor; every suite is between 78% and 99% | [Section 7](#7-continuous-integration-and-testing), [testing.md](cfb-predictor/docs/testing.md) |

## 2. The App

The app is the Milestone 4 React frontend, now deployed on both Cloud Run and Kubernetes. Its screens:

| Screen | What it does |
|---|---|
| **Gameintel** (the home page) | Every FBS game of the week as a card: the predicted score, the line, the model's and the market's win chance side by side, and the best bet with its expected value, tagged *Value*, *Caution* or *No value bet*. Filters, search, a week picker and **Refresh data** |
| **Matchup** | The scoreboard, our side of each bet, a chart of how the final margin could land (with the line marked), recent news, and the **Betting coach**: its analysis streams in as the LLM writes it, then **Ask the coach** takes follow-up questions |
| **Bet slip** | The chosen bets, sizing settings, **Suggest stakes** (fractional Kelly with caps) with a simulated summary of the week, and **Lock plan** |
| **Track record** | Return on stakes, record, beat-the-close rate and margin error, a season profit chart, and a table by week, with **Update results** to grade locked weeks |
| **Gametime**, **Gameplan**, **Gamehut** | Subscriber tools from the market-intelligence service, behind a Google sign-in; see [Section 8](#8-market-intelligence) |

A header toggle switches between the light and dark themes. Screenshots and the design document are in the [Milestone 4 write-up](cfb-predictor/docs/milestone4/README.md) and [design.md](cfb-predictor/docs/milestone4/design.md).

![The week's games](cfb-predictor/docs/milestone4/images/app_this_week.png)

## 3. Kubernetes Deployment

The Pulumi program [deployment/gke/bettor_stack.py](cfb-predictor/deployment/gke/bettor_stack.py) creates an Autopilot cluster and everything in it. It uses the same images, buckets, secrets and Google service accounts as Cloud Run, so the two deployments run side by side.

```mermaid
flowchart LR
    U(("Browser")) -->|"http, load balancer"| WEB["web<br/>nginx + React<br/>1–3 pods"]
    WEB -->|"/api/*"| OR["orchestrator<br/>1–5 pods"]
    OR --> ETL["etl-worker<br/>1 pod"]
    OR --> REG["regression-service<br/>1–3 pods"]
    OR --> VDB[("vector-db<br/>Qdrant + 10 GiB disk")]
    OR --> LLM["Anthropic API"]
    ETL --> CFBD["College Football Data"]
    ETL & REG & OR -.-> GCS[("Cloud Storage<br/>stats, model, plans")]
```

| Kubernetes object | What it's for |
|---|---|
| Autopilot cluster `bettor-cluster` (us-central1) | Google manages the nodes; the project pays for the pods' requests |
| StatefulSet + Service `vector-db` | Qdrant as its own service with a persistent disk. On Cloud Run the vector store lived inside the orchestrator, which limited it to one instance |
| Deployments + Services for the four app containers | Names match Docker Compose, so the apps' default URLs work unchanged |
| HorizontalPodAutoscalers | `orchestrator` 1–5, `regression-service` 1–3, `web` 1–3 pods, adding a pod when average CPU passes 60% of the request. The ETL stays at one pod because it writes the shared stats file |
| Service `web` of type LoadBalancer | The only public address. nginx forwards `/api/*` inside the cluster, so the API, ETL, model and Qdrant can't be reached from outside |
| Workload Identity | Each pod acts as the Google service account its Cloud Run service uses; no key files |
| Secrets | Copied from Secret Manager at deploy time and encrypted with Cloud KMS in Pulumi's state |
| Cloud Storage FUSE volumes | The stats bucket at `/app/data` and the production model at `/app/production`, as on Cloud Run |
| Health checks | Startup, readiness and liveness probes on every app container; readiness and liveness allow 5 seconds to answer (see [Section 4](#4-scaling-demonstration) for why) |

Everything runs from a deployment container ([deployment/Dockerfile](cfb-predictor/deployment/Dockerfile)) with gcloud, kubectl, Pulumi and uv, so a laptop needs only Docker and gcloud. A cluster costs roughly $5–6 a day, so we bring it up for demos and destroy it afterwards ([Section 10](#10-deploying-to-google-cloud)). The public app stays on Cloud Run, which costs nothing when idle.

## 4. Scaling Demonstration

The load test, [loadtest/locustfile.py](cfb-predictor/loadtest/locustfile.py), simulates visitors who open the app, check its status and ask for **Suggest stakes**. That endpoint runs a 5,000-week Monte Carlo in the orchestrator, so it uses real CPU. It needs no access code and makes no LLM calls, so a load test costs nothing beyond the cluster. We watched the autoscalers with `kubectl get hpa,pods` while Locust ran.

| | First run | Second run |
|---|---|---|
| Simulated users | 100 (5 started per second) | 250 (10 per second) |
| Health-check timeout | 1 s (Kubernetes' default) | 5 s |
| Requests | about 23,400 | 32,504 |
| Failed requests | **13%** (502 Bad Gateway) | **0** |
| Orchestrator restarts | 1 | 0 |
| Orchestrator pods | 1 → 2 | 1 → 3 → back to 1 after the test |
| Peak throughput | about 77 requests/s | about 159 requests/s |

**What the first run taught us.** The autoscaler worked: CPU passed 60% within a minute and a second pod started. But a busy orchestrator answers `/health` slowly while it runs simulations, and Kubernetes allows one second by default. After three missed liveness checks it restarted the pod, and nginx returned 502s while the pod came back. Raising the probes' timeout to 5 seconds ([PR 40](https://github.com/leewaylee365/ac215-benning-the-better-bettor/pull/40)) fixed it. The second run, at 2.5 times the load, had no failures or restarts. The orchestrator settled at 3 of its 5 allowed pods, because at that load 3 pods kept CPU near the 60% target. The extra pods were removed a few minutes after the test stopped.

### Logs from a fresh cluster (December 12, 2026)

We recreated the cluster from `main` and repeated both kinds of scaling, saving the raw output in [docs/milestone5/scaling/](cfb-predictor/docs/milestone5/scaling/).

**Manual scaling** ([manual_scaling.log](cfb-predictor/docs/milestone5/scaling/manual_scaling.log)). Changing the replica count by hand, from a shell in the cluster (`bash scripts/gke_shell.sh`):

```text
$ kubectl scale deployment/orchestrator --replicas=3
deployment.apps/orchestrator scaled
$ kubectl rollout status deployment/orchestrator --timeout=300s
deployment "orchestrator" successfully rolled out
$ kubectl get pods -l app=orchestrator
NAME                            READY   STATUS    RESTARTS   AGE
orchestrator-587c8c9dd9-2c6jr   2/2     Running   0          12m
orchestrator-587c8c9dd9-kw874   2/2     Running   0          3m26s
orchestrator-587c8c9dd9-xt2l6   2/2     Running   0          23s
$ kubectl scale deployment/orchestrator --replicas=1
deployment.apps/orchestrator scaled
$ kubectl get deployment orchestrator
NAME           READY   UP-TO-DATE   AVAILABLE   AGE
orchestrator   1/1     1            1           13m
```

The autoscaler stays in charge afterwards: within its limits (1–5 pods) it moves the count back to whatever CPU calls for.

**Autoscaling under load** ([hpa_watch.log](cfb-predictor/docs/milestone5/scaling/hpa_watch.log), `kubectl get hpa` and the orchestrator's pods every 15 seconds; [locust.log](cfb-predictor/docs/milestone5/scaling/locust.log)). Locust ran 250 users, started 10 a second, for 6 minutes from 14:50 UTC. It made 37,152 requests with **no failures**:

```text
== 14:49:42 UTC   (before the load)
orchestrator   Deployment/orchestrator   cpu: 0%/60%    1   5   1
== 14:50:47 UTC   (load running: CPU passes the 60% target, a second pod starts)
orchestrator   Deployment/orchestrator   cpu: 80%/60%   1   5   2
orchestrator-587c8c9dd9-2c6jr   2/2   Running   0     19m
orchestrator-587c8c9dd9-r5q95   1/2   Running   0     15s
== 14:57:25 UTC   (load stopped at 14:56: back to one pod)
orchestrator   Deployment/orchestrator   cpu: 1%/60%    1   5   1
orchestrator-587c8c9dd9-r5q95   2/2   Terminating   0     6m54s
```

The Google Cloud console shows the same thing (times in EST, so 9:50 AM is 14:50 UTC). The autoscaler's own events record each rescale and its reason. The first pair, at 9:40 and 9:44, came from clicking **Refresh data** after the cluster started:

![HPA events: SuccessfulRescale to 2 pods at 9:40 (CPU above target), back to 1 at 9:44 (below target), and to 2 again at 9:50 when the load test started](cfb-predictor/docs/milestone5/scaling/GKE_HPA_logs.png)

![HPA analysis: the orchestrator's average CPU against the dashed 60% HPA target, crossing it at 9:40 and again during the load test from 9:50](cfb-predictor/docs/milestone5/scaling/GKE_pods.png)

![The orchestrator's CPU and memory usage per container over the hour, with CPU peaking around 0.8 cores during the load test between 9:50 and 9:56](cfb-predictor/docs/milestone5/scaling/GKE_CPU_and_memory.png)

![The orchestrator's Scaling tab during the load test: 2 of 2 pods, CPU utilization 60.23%, HPA with 1 to 5 replicas and a 60-second scale-down window](cfb-predictor/docs/milestone5/scaling/GKE_summary_table.png)

This time two pods held CPU just under the 60% target (about 58%), so the autoscaler stopped at 2. Locust ran on a laptop and reached about 103 requests/s, against 159 on December 7, when 3 pods were needed.

How to repeat the demonstration is in [gke_deployment.md](cfb-predictor/docs/gke_deployment.md#scaling-demo).

## 5. Continuous Deployment

[.github/workflows/cfb-predictor-deploy.yml](.github/workflows/cfb-predictor-deploy.yml) runs on every merge to `main`:

```mermaid
flowchart LR
    M["Merge to main"] --> T["tests<br/>(the whole CI workflow)"]
    T -->|"pass"| CR["Cloud Run<br/>build, push, deploy"]
    CR -->|"GKE_ENABLED = true"| G["GKE<br/>pulumi up"]
    T -->|"fail"| X["nothing deploys"]
```

- **Tests first.** The full CI workflow (Section 7) runs; if anything fails, nothing deploys.
- **Cloud Run.** The four images are built, tagged with the commit and deployed, so the live app always matches `main`.
- **GKE.** `pulumi up` with the same images, only while the repository variable `GKE_ENABLED` is `true`, so a merge never recreates a cluster that was destroyed to save money. **Run workflow** deploys to either target by hand.
- **No stored keys.** GitHub gives each run a short-lived token, which Google exchanges for the `bettor-deployer` service account through Workload Identity Federation. Only workflows in our two repositories (the team repository and its fork) are trusted.

**Deploying to Kubernetes on a merge (December 12, 2026).** With the cluster up and `GKE_ENABLED` set to `true`, merging [PR 53](https://github.com/leewaylee365/ac215-benning-the-better-bettor/pull/53) started [deploy run 26](https://github.com/leewaylee365/ac215-benning-the-better-bettor/actions/runs/49004009458). Every test job passed. The run deployed the market-intelligence services and the app to Cloud Run, then ran `pulumi up` to roll the commit's images out to the GKE cluster, in 20 minutes overall. Afterwards the cluster was destroyed and `GKE_ENABLED` set back to `false`.

![Deploy run 26 after merging PR 53: scope, the test jobs, both Cloud Run deployments and deploy to GKE all succeeded, in 20 minutes 18 seconds](cfb-predictor/docs/milestone5/scaling/completed_gke_tests.png)

## 6. Automated Retraining

[.github/workflows/cfb-predictor-retrain.yml](.github/workflows/cfb-predictor-retrain.yml) retrains the points model and the betting calibration every Tuesday from September through January, after the weekend's games, and on demand.

```mermaid
flowchart LR
    S["Tuesday schedule<br/>or Run workflow"] --> R["Refresh the season's stats<br/>(ETL /refresh)"]
    R --> B["Build the trainer image"]
    B --> P["Vertex AI Pipeline<br/>prepare → train → backtest → evaluate"]
    P -->|"challenger at least as good"| PR["Promote to production<br/>archive the old model"]
    PR --> RO["New revisions of the regression<br/>service and orchestrator"]
    P -->|"worse"| K["Keep production"]
```

**Champion vs. challenger.** The current season is held out. The challenger trains on every earlier season and is tested on this season's games so far. The evaluate step then measures the production model on exactly the same games, with the same simulation seed, and promotes the challenger only if it is no worse (within a small tolerance) on both the points error and the backtested margin error, and its calibration is in a sensible range. Every decision is written to `decision.json` and to the run's summary page.

**The first run** (December 6, 2026) held out the 2026 season:

| Check | New model | Production | Result |
|---|---|---|---|
| Points error, 1,675 team-games of 2026 | 4.641 | 4.631 | Pass (+0.010, within 0.05) |
| Margin error, 614 replayed games of 2026 | 13.17 | 13.21 | Pass |
| Calibration in range | home field 3.24, margin SD 16.79 | 3.65, 17.05 | Pass |

The new model and calibration were promoted, and the app picked them up within a minute. The calibrated model weight is still 0: the market alone predicted winners better than any blend with our model, so the app keeps showing **paper picks**. Details: [retraining.md](cfb-predictor/docs/retraining.md).

## 7. Continuous Integration and Testing

[.github/workflows/cfb-predictor-tests.yml](.github/workflows/cfb-predictor-tests.yml) runs on every push and pull request that touches the app, and as the first job of every deployment. Eight jobs run in parallel:

| Job | What it checks | Tests | Line coverage |
|---|---|---|---|
| `lint (ruff)` | Python linting for all services, with the rules in [ruff.toml](cfb-predictor/ruff.toml) | | |
| `orchestrator` | Every endpoint, the betting math, Kelly stakes, grading, storage, the access code, the subscriber proxy and the API documentation contract | 64 | 80% |
| `etl_worker` | CFBD retries, the stats file, retrieval documents, the weekly slate (bowls and playoff included) and odds | 35 | 83% |
| `regression_service` | Model loading, predictions and reproducible simulations | 8 | 78% |
| `model_training` | Data validation, training, the backtest, calibration, champion vs. challenger, promotion and the pipeline definition | 44 | 89% |
| `gke_deployment` | The Pulumi program against Pulumi's mocks: service names, secrets, autoscalers, the single public address, health-check timeouts | 3 | 99% |
| `frontend` | ESLint, the type check, every screen and component (including the subscriber tabs), and the production build | 124 | 98% |
| `end-to-end (Playwright)` | A real browser runs the weekly flow against the real frontend and orchestrator | 1 | |

**279 tests in all**, and every suite must keep at least **70%** line coverage or the job fails. External services (College Football Data, Anthropic, Google Cloud, W&B) are replaced with fakes, so CI needs no secrets. [testing.md](cfb-predictor/docs/testing.md) describes what each suite covers and how to run every check by hand.

## 8. Market Intelligence

The team's **market-intelligence** service ([market-intelligence/](market-intelligence/README.md)) is a separate Cloud Run service that turns college-football news into traceable injury and availability information. Analysts submit articles, feeds or uploads; Gemini on Vertex AI extracts structured claims; reviewers accept or correct them; and questions are answered from the indexed reports with supporting quotations (Vertex AI RAG Engine). It also hosts subscriber tools for game forecasts, frozen paper plans and historical replays. It has its own tests ([market-intelligence-tests.yml](.github/workflows/market-intelligence-tests.yml)) and its own design document ([docs/market-intelligence-mvp.md](docs/market-intelligence-mvp.md)); the Milestone 4 summary is [market-intelligence/MILESTONE4.md](market-intelligence/MILESTONE4.md).

**How it connects to the app.** The frontend's **Gametime**, **Gameplan** and **Gamehut** tabs show these subscriber tools. They use a Google sign-in, not the app's access code, and reach the service through the orchestrator's `/subscriber/*` routes, which pass the sign-in through. The orchestrator forwards them only when `SUBSCRIBER_API_URL` points at a running market-intelligence service; otherwise those routes answer 503 and the tabs say subscriber sign-in is unavailable. The rest of the app does not depend on it.

## 9. Setup and Running Locally

**Prerequisites:** Docker with Compose, a [collegefootballdata.com](https://collegefootballdata.com) API key, and an Anthropic API key. Optional: an [Exa](https://exa.ai) key for recent team news. To run the tests outside Docker: [uv](https://docs.astral.sh/uv/) with Python 3.12, and Node 22 or newer.

```bash
git clone https://github.com/leewaylee365/ac215-benning-the-better-bettor.git
cd ac215-benning-the-better-bettor/cfb-predictor
cp .env.example .env            # then add ANTHROPIC_API_KEY and CFBD_API_KEY (EXA_API_KEY is optional)
docker compose up --build -d
```

Open **http://localhost:3000**. Locally no access code is needed.

**First run.** The stats volume and the vector store start empty, so click **Refresh data** on the home page once. It downloads the season's stats from College Football Data for the model and loads every team's stats into the vector store for the coach, which takes a few minutes. Do it again whenever you want the latest week's stats.

| What | Local URL |
|---|---|
| **The app** | http://localhost:3000 |
| Orchestrator API and its docs | http://localhost:8003, http://localhost:8003/docs |
| ETL worker / regression service docs | http://localhost:8001/docs, http://localhost:8002/docs |
| Qdrant dashboard | http://localhost:6333/dashboard |

Stop everything with `docker compose down` (add `-v` to wipe the stats, the vector store and any locked plans).

## 10. Deploying to Google Cloud

Merges to `main` deploy to Cloud Run automatically (Section 5). To set up a project from scratch or to run the Kubernetes deployment by hand, run these from `cfb-predictor/`, signed in to gcloud as a project owner:

| Step | Command | Guide |
|---|---|---|
| Service accounts, buckets, secrets, Artifact Registry | `bash scripts/setup_cloud_run.sh` | [cloud_run_deployment.md](cfb-predictor/docs/cloud_run_deployment.md) |
| Deploy to Cloud Run by hand | `bash scripts/deploy_cloud_run.sh` | [cloud_run_deployment.md](cfb-predictor/docs/cloud_run_deployment.md) |
| Monitoring dashboard, log-based metrics and alerts | `bash scripts/setup_monitoring.sh` | [monitoring.md](cfb-predictor/docs/monitoring.md) |
| Pulumi state bucket and KMS key (once) | `bash scripts/setup_gke.sh` | [gke_deployment.md](cfb-predictor/docs/gke_deployment.md) |
| Create or update the GKE cluster (about 15 minutes the first time) | `bash scripts/deploy_gke.sh` | [gke_deployment.md](cfb-predictor/docs/gke_deployment.md) |
| A shell with kubectl pointed at the cluster | `bash scripts/gke_shell.sh` | [gke_deployment.md](cfb-predictor/docs/gke_deployment.md) |
| Delete the cluster (stops its billing) | `bash scripts/deploy_gke.sh destroy` | [gke_deployment.md](cfb-predictor/docs/gke_deployment.md) |
| GitHub deployment identity (once) | `bash scripts/setup_github_deploy.sh` | [continuous_deployment.md](cfb-predictor/docs/continuous_deployment.md) |
| Training service account and secrets (once) | `bash src/model_training/scripts/setup_gcp.sh` | [model_training/README.md](cfb-predictor/src/model_training/README.md) |

`deploy_gke.sh` prints the cluster's address when it finishes. A new cluster's vector store starts empty, so open the app, enter the access code and click **Refresh data** once.

## 11. Using the App

1. **Gameintel** opens on the upcoming week. Scan the cards; *Value* games have a bet with enough expected value, *Caution* games disagree with the market by a touchdown or more (often a sign of news the model can't see).
2. Click **Details** on a game to open its **Matchup** page. The coach's analysis types out as it's written; ask it follow-ups, or use a suggested question.
3. **Add to slip** the bets you want, open the **Bet slip**, set your bankroll and limits, and click **Suggest stakes**. The summary shows the chance of a losing week and the range of outcomes.
4. **Lock plan** before kickoff. A locked plan can't be changed, so the record stays honest.
5. After the games, open **Track record** and click **Update results** to grade every locked week.

Team names follow College Football Data's spelling (**Ohio State**, not *Ohio St*). This is educational analysis, not betting or financial advice.

## 12. Known Issues and Limitations

- **The model has no proven edge over the market.** Both the 2025 backtest and the 2026 retraining found that the closing line alone predicts winners better than any blend with our model, so picks are labelled paper picks. Retraining keeps checking each week.
- **The subscriber tabs need the market-intelligence service.** On the live app `SUBSCRIBER_API_URL` is not set, so **Gametime**, **Gameplan** and **Gamehut** show that subscriber sign-in is unavailable (Section 8).
- **The GKE cluster is not left running.** It costs about $5–6 a day, so the public app runs on Cloud Run and the cluster is created for demos with `deploy_gke.sh`. Merges update it only while `GKE_ENABLED` is set.
- **One orchestrator on Cloud Run.** On Cloud Run the vector store still lives inside the orchestrator, so that service runs a single instance; scaling out is what the Kubernetes deployment, with Qdrant as its own service, is for.
- **Health checks share the orchestrator's process.** A busy orchestrator answers `/health` slowly while it runs simulations; the 5-second probe timeout covers the load we tested, and running more worker processes per pod would remove the issue.
- **Retraining runs on the CFBD season calendar.** It is scheduled for September through January only, since there are no new games to learn from in the off-season.
