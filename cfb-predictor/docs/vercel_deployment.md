# Hosting the web page on Vercel

The API stays on Cloud Run ([cloud_run_deployment.md](cloud_run_deployment.md)). Vercel only hosts
the web page, which is the orchestrator's own `src/orchestrator/app/static/index.html`, so there is
one copy of the UI and Cloud Run keeps serving it too.

```
browser ──(page)──▶ Vercel: the-better-bettor.vercel.app
   └──(API calls, X-Access-Code)──▶ Cloud Run: bettor-orchestrator ──▶ bettor-etl, bettor-regression
```

Why not the whole app on Vercel: the API needs scikit-learn, fastembed and an in-memory vector store
in one long-lived process, which doesn't fit Vercel's serverless functions. Why the page calls Cloud
Run directly instead of through a Vercel rewrite: Vercel stops waiting for a proxied request after
120 seconds, and **Load this week** with a refresh takes several minutes.

## How it fits together

| Piece | What it does |
|---|---|
| `vercel.json` | Static site, no framework: runs `web/build.sh`, serves `web/dist/` |
| `web/build.sh` | Copies `index.html` and writes the API's URL (`BETTOR_API_URL`) into it |
| `.vercelignore` | Uploads only what the build needs |
| `CORS_ORIGINS`, `CORS_ORIGIN_REGEX` | Orchestrator settings that let the Vercel page call the API from the browser |

`deploy_cloud_run.sh` sets `CORS_ORIGIN_REGEX` to `https://the-better-bettor(-[a-z0-9-]+)?\.vercel\.app`
by default, which matches a Vercel project named **the-better-bettor** and its preview URLs. If you name
the project something else, set `CORS_ORIGIN_REGEX` (or `CORS_ORIGINS`, space-separated) when you deploy.

## First deploy

1. **Let the API accept the page.** Redeploy the orchestrator so it picks up the CORS setting:
   ```bash
   bash scripts/deploy_cloud_run.sh bettor-orchestrator      # from cfb-predictor/
   ```
2. **Create the Vercel project**, either way:
   - **Dashboard (recommended; deploys on every push and builds a preview for each PR).** In Vercel,
     *Add New → Project*, import the GitHub repository, then set
     **Project Name** `the-better-bettor`, **Root Directory** `cfb-predictor`,
     **Framework Preset** *Other*, and the environment variable
     `BETTOR_API_URL` = `https://bettor-orchestrator-541963950064.us-central1.run.app`.
     Importing needs Vercel's GitHub app on the repository owner's account, so the owner may have to do this step.
   - **CLI (no GitHub access needed).** From `cfb-predictor/`:
     ```bash
     npx vercel@latest link --project the-better-bettor
     npx vercel@latest env add BETTOR_API_URL production    # paste the Cloud Run URL
     npx vercel@latest env add BETTOR_API_URL preview
     npx vercel@latest deploy --prod
     ```
3. **Check it.** Open the Vercel URL. The access-code box appears once the page has read `/status`
   from Cloud Run. If it doesn't, the browser console shows a CORS error: the page's origin doesn't
   match the orchestrator's `CORS_ORIGINS` / `CORS_ORIGIN_REGEX`.

## Notes

- The access code, not CORS, is what protects the costly endpoints: CORS only controls which web
  pages a browser lets call the API.
- A first request after a quiet spell can take about 20 seconds while Cloud Run starts the orchestrator.
- To try the build locally: `BETTOR_API_URL=https://bettor-orchestrator-....run.app bash web/build.sh`,
  then open `web/dist/index.html` through any static server.
