## The Better Bettor
# Milestone 4: App Design, Frontend, Continuous Integration and Testing

Course: AC215/E115  |  Fall 2026

Team: Liwei Li   |  Dilzafer Singh  |  Michael Benning

The "Better Bettor" predicts college football scores using the most recently published statistical data, compares them with online sportsbook lines, and offers an LLM-driven "betting coach" to explain what the numbers mean in terms of a betting opportunity. Users see every scheduled game of the week - prioritized by potential value, research a matchup with the coach, size a weekly betting plan, lock it before kickoff, and grade it against real outcomes. It is an educational project: the model has not been shown to beat the market, and the app says so.

**Try it live:** [bettor-web-541963950064.us-central1.run.app](https://bettor-web-541963950064.us-central1.run.app). The app asks for an access code (shared with the teaching staff) the first time it loads the week's games, since that and the coach's analysis run the model and the LLM; the code is remembered until the browser tab is closed. A first visit after a quiet spell can take about 20 seconds while Cloud Run starts the services.

Previous milestone documentations: [Milestone 3](cfb-predictor/docs/milestone3/README.md) (training, pipeline, Cloud Run, monitoring) and [Milestone 2](cfb-predictor/docs/milestone2/README.md) (the app's services and data).

## Contents

- [1. Milestone 4 at a Glance](#1-milestone-4-at-a-glance)
- [2. The App](#2-the-app)
- [3. Application Design](#3-application-design)
- [4. APIs and Frontend](#4-apis-and-frontend)
- [5. Continuous Integration](#5-continuous-integration)
- [6. Automated Testing](#6-automated-testing)
- [7. Setup and Running Locally](#7-setup-and-running-locally)
- [8. Using the App](#8-using-the-app)
- [9. Limitations and Next Steps](#9-limitations-and-next-steps)

## 1. Milestone 4 at a Glance

| Objective | What was built | Details |
|---|---|---|
| App design and code organization | An application design document: mockups and user flows, solution and technical architecture, data-flow and sequence diagrams, the API contract, and a codebase that separates frontend, backend and data science | [Section 3](#3-application-design), [design.md](cfb-predictor/docs/milestone4/design.md) |
| APIs and frontend | A React frontend with four screens, in its own container, connected end to end to the API. The API gained streaming endpoints for an LLM coach that types out its analysis and answers follow-up questions | [Section 4](#4-apis-and-frontend) |
| Continuous integration | GitHub Actions on every push and pull request: Python linting (ruff), frontend linting and type checks, the production build, every test suite, and coverage reports with a 70% floor | [Section 5](#5-continuous-integration) |
| Automated testing | 174 tests: unit, integration and contract tests for every service, component tests for every screen, and a Playwright end-to-end test of the weekly flow in a real browser | [Section 6](#6-automated-testing), [testing.md](cfb-predictor/docs/testing.md) |

## 2. The App

Feedback suggested making the user interface as clean and inviting as possible, taking cues from sites including Kalshi, DraftKings and FanDuel. The result is four screens in Harvard crimson and cream, with a dark theme (the header toggle, or the system setting) for higher contrast:

| Screen | What it does |
|---|---|
| **This Week** | Every FBS game as a card: the predicted score, the line, the model's and the market's win chance side by side, and the best bet with its expected value, tagged *Value*, *Caution* or *No value bet*. Team helmets in each team's colors. Filters, search, a week picker and **Refresh data**. |
| **Matchup** | The scoreboard, our side of each bet, a chart of how the final margin could land (with the line marked) and recent news, and the **Betting coach**: its analysis streams in as the LLM writes it, then **Ask the coach** takes follow-up questions. |
| **Bet slip** | The chosen bets, sizing settings, **Suggest stakes** (fractional Kelly with caps) with a simulated summary of the week, and **Lock plan**. |
| **Track record** | Return on stakes, record, beat-the-close rate and margin error, a season profit chart, and a table by week, with **Update results** to grade locked weeks. |

This week:
![This Week](cfb-predictor/docs/milestone4/images/app_this_week.png)

Matchup with *Betting coach:*
![Matchup with the betting coach](cfb-predictor/docs/milestone4/images/app_matchup.png)

The *Bet slip:*
![Bet slip](cfb-predictor/docs/milestone4/images/app_bet_slip.png)

The *Track record:*
![Track record](cfb-predictor/docs/milestone4/images/app_track_record.png)

## 3. Application Design

The full design document is [cfb-predictor/docs/milestone4/design.md](cfb-predictor/docs/milestone4/design.md). It covers:

- **User interface:** the Milestone 2 starting point, the design direction and principles, the mockups made before building, the four screens, and the three primary user flows (the weekly plan, researching a game, grading after the games).
- **Solution architecture:** the components and how they interact: the frontend, the orchestrator (the only public API), the ETL worker, the regression service, the vector store, the plans store, the outside services and the training pipeline.
- **Technical architecture:** the technologies at each layer, and the design patterns behind them, such as one public API in front of private services, deterministic betting math with the LLM only explaining it, streaming with server-sent events, and stateless follow-up questions so the API can scale out.
- **Data flow:** from College Football Data through preprocessing, the model and retrieval, and the betting math, to the screens.
- **Sequence diagrams:** researching a game with the streamed coach, and building and locking the weekly plan.
- **API contract summary** and **code organization**.

The solution architecture at a glance:

```mermaid
flowchart LR
    U(("Browser")) --> FE["Frontend<br/>React on nginx"]
    FE -->|"/api/*"| OR["Orchestrator<br/>public API"]
    OR --> ETL["ETL worker"] --> CFBD["College Football Data"]
    OR --> REG["Regression service"]
    OR <--> VDB[("Qdrant")]
    OR <--> PL[("Plans store")]
    OR --> LLM["Anthropic API"]
    PIPE["Vertex AI Pipeline"] --> MLB[("ML bucket<br/>production model")] --> REG
```

## 4. APIs and Frontend

**The frontend** (`cfb-predictor/frontend/`) is React 19 with TypeScript, React Router and Tailwind CSS, built with Vite. In its container, nginx serves the built app and forwards every `/api/...` request to the orchestrator, so the browser only talks to one address; the same container works locally, on Cloud Run or in Kubernetes. Every screen has loading, empty and error states, and asks for the access code in place when the server needs one. [frontend/README.md](cfb-predictor/frontend/README.md) describes its structure.

**The API** builds on Milestone 3's. New or changed endpoints:

| Endpoint | What it does |
|---|---|
| `POST /predict/stream` | The matchup prediction as server-sent events: all the numbers first, then the coach's analysis piece by piece as the LLM writes it |
| `POST /ask` | Ask the coach: a follow-up question about the same game, answered the same way. The page sends back the game's context and the conversation, so the server keeps no state between questions |
| `POST /week` (ETL `/slate`) | Each game now carries both teams' colors from College Football Data, for the helmets; the default week moves on once every game of the current week has kicked off; and `refresh` now also reloads every team's stats into the vector store, from the same scrape (ETL `/refresh` with `documents`) |

The full list, with request and response shapes, is in the design document's [API contract summary](cfb-predictor/docs/milestone4/design.md#6-api-contract-summary), and the interactive documentation is served at `/docs` on each service ([api.md](cfb-predictor/docs/api.md)).

**Deployed URLs** on Cloud Run (the ETL worker and regression service are private):

| What | URL |
|---|---|
| **The app** | https://bettor-web-541963950064.us-central1.run.app |
| Orchestrator API docs | https://bettor-orchestrator-541963950064.us-central1.run.app/docs |

**Local URLs** after `docker compose up`:

| What | URL |
|---|---|
| **The app** | http://localhost:3000 |
| Orchestrator API and its docs | http://localhost:8003, http://localhost:8003/docs |
| ETL worker docs | http://localhost:8001/docs |
| Regression service docs | http://localhost:8002/docs |
| Qdrant dashboard | http://localhost:6333/dashboard |


The LLM generating feedback:

![LLM working: LLM providing feedback](cfb-predictor/docs/milestone4/images/LLM_working_1.gif)


## 5. Continuous Integration

[.github/workflows/cfb-predictor-tests.yml](.github/workflows/cfb-predictor-tests.yml) runs on every push and pull request that touches the app. Seven jobs run in parallel:

| Job | What it checks |
|---|---|
| `lint (ruff)` | Python linting for all services, with the rules in [ruff.toml](cfb-predictor/ruff.toml); findings appear on the lines of a pull request |
| `orchestrator`, `etl_worker`, `regression_service`, `model_training` | Each service's tests, its coverage report (also added to the run's summary page), and a 70% coverage floor |
| `frontend` | ESLint, the TypeScript type check, the tests with coverage and a 70% floor, and the production build |
| `end-to-end (Playwright)` | A real browser runs the weekly flow against the real frontend and orchestrator; on a failure it uploads a trace that replays every step |

External services (College Football Data, Anthropic, Google Cloud, W&B) are replaced with fakes, so CI needs no secrets.

GitHub Actions:
![GitHub Actions: all seven jobs passing](cfb-predictor/docs/milestone4/images/ci_run_m4.png)

## 6. Automated Testing

| Level | What it checks | Tests |
|---|---|---|
| Unit | Single functions and components: the betting math, Kelly stakes, grading, CFBD retries, formatting, the stream reader | in every suite |
| Integration | Each service's endpoints through their real request models with only the services behind them faked; and whole screens rendered with the real router and components against a fake API | in every suite |
| System | A real browser through the full weekly flow: access code, This Week, Add to slip, Suggest stakes, Lock plan, Track record | 1 (Playwright) |
| Contract | Every endpoint documented, guarded endpoints declaring the access code and their errors | in the orchestrator suite |

| Suite | Tests | Line coverage |
|---|---|---|
| orchestrator | 59 | 79% |
| etl_worker | 29 | 83% |
| regression_service | 8 | 78% |
| model_training | 36 | 90% |
| frontend | 41 | 97.6% |
| end-to-end | 1 | |

[testing.md](cfb-predictor/docs/testing.md) describes the tools, what each suite covers, which modules lack tests and why, and how to run every check by hand.

## 7. Setup and Running Locally

**Prerequisites:** Docker with Compose, a [collegefootballdata.com](https://collegefootballdata.com) API key, and an Anthropic API key. Optional: an [Exa](https://exa.ai) key for recent team news. To run the tests outside Docker: [uv](https://docs.astral.sh/uv/) with Python 3.12, and Node 22 or newer.

```bash
git clone https://github.com/leewaylee365/ac215-benning-the-better-bettor.git
cd ac215-benning-the-better-bettor/cfb-predictor
cp .env.example .env            # then add ANTHROPIC_API_KEY and CFBD_API_KEY (EXA_API_KEY is optional)
docker compose up --build -d
```

Open **http://localhost:3000**. Locally no access code is needed.

**First run.** The stats volume and the vector store start empty, so click **Refresh data** on This Week once. It downloads the season's stats from College Football Data for the model and loads every team's stats into the vector store for the coach, which takes a few minutes. Do it again whenever you want the latest week's stats.

Stop everything with `docker compose down` (add `-v` to wipe the stats, the vector store and any locked plans).

Deployment to Google Cloud is described in [cloud_run_deployment.md](cfb-predictor/docs/cloud_run_deployment.md), and the training pipeline in [model_training/README.md](cfb-predictor/src/model_training/README.md).

## 8. Using the App

1. **This Week** opens on the upcoming week. Scan the cards; *Value* games have a bet with enough expected value, *Caution* games disagree with the market by a touchdown or more (often a sign of news the model can't see).
2. Click **Details** on a game to open its **Matchup** page. The coach's analysis types out as it's written; ask it follow-ups, or use a suggested question.
3. **Add to slip** the bets you want, open the **Bet slip**, set your bankroll and limits, and click **Suggest stakes**. The summary shows the chance of a losing week and the range of outcomes.
4. **Lock plan** before kickoff. A locked plan can't be changed, so the record stays honest.
5. After the games, open **Track record** and click **Update results** to grade every locked week.

Team names follow College Football Data's spelling (**Ohio State**, not *Ohio St*). This is educational analysis, not betting or financial advice.

## 9. Limitations and Next Steps

Market intelligence: see [market-intelligence/MILESTONE4.md](market-intelligence/MILESTONE4.md); integration planned for Milestone 5.

- **The model has no proven edge over the market.** The 2025 backtest found it trails the closing line, so picks are labelled paper picks.
- **Cloud Run, not yet Kubernetes.** The new frontend runs on Cloud Run as its own service (`bettor-web`), but the orchestrator still holds the vector store in memory, so it runs as a single instance.
- **Milestone 5:** deployment to Kubernetes with Qdrant as its own service so the API can scale out, continuous deployment on merge to `main`, automated retraining, and the distilled injury-availability signals from the market-intelligence service in the matchup page's "What the model doesn't know" card.
