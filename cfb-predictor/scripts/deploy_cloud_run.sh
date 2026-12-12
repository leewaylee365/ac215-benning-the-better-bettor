#!/usr/bin/env bash
# Build the app's four images, push them to Artifact Registry and deploy them to Cloud Run.
# The same script does the first deploy and every redeploy; each deploy creates a new revision.
# Usage: bash scripts/deploy_cloud_run.sh                     (run from cfb-predictor/, as yourself)
#        bash scripts/deploy_cloud_run.sh bettor-orchestrator  (redeploy one service)
# etl-worker and regression-service are private: only the orchestrator's account may call them.
# bettor-web (the React app) and bettor-orchestrator (the API) are public.
set -euo pipefail
# Git Bash on Windows rewrites arguments that look like Unix paths (mount-path=/app/data) into
# Windows paths, which Cloud Run rejects. Leave the two options that carry container paths alone,
# but not everything: gcloud's own launcher needs its path converted. No effect on macOS, Linux or the VM.
export MSYS2_ARG_CONV_EXCL="--add-volume-mount;--set-env-vars"
cd "$(dirname "$0")/.."

PROJECT_ID="${PROJECT_ID:-bettor-project}"
REGION="${REGION:-us-central1}"
AR_REPO="${AR_REPO:-better-bettor}"
DATA_BUCKET="${DATA_BUCKET:-bettor-project-app-data}"
ML_BUCKET="${ML_BUCKET:-bettor-project-ml}"
PLANS_BUCKET="${PLANS_BUCKET:-bettor-project-weekly-plans}"
ANTHROPIC_MODEL="${ANTHROPIC_MODEL:-claude-sonnet-5-5}"
# Sites allowed to call the API from the browser (the Vercel-hosted page, docs/vercel_deployment.md).
# The default regex matches the Vercel project "the-better-bettor" and its preview URLs.
CORS_ORIGINS="${CORS_ORIGINS:-}"           # space-separated exact origins
CORS_ORIGIN_REGEX="${CORS_ORIGIN_REGEX:-https://the-better-bettor(-[a-z0-9-]+)?\.vercel\.app}"
SUBSCRIBER_API_URL="${SUBSCRIBER_API_URL:-}"
PLAYERINTEL_API_URL="${PLAYERINTEL_API_URL:-}"
SUBSCRIBER_SERVICE_AUTH="${SUBSCRIBER_SERVICE_AUTH:-}"
TAG="${TAG:-$(git rev-parse --short HEAD)}"
ONLY="${1:-all}"
RUNTIME_SA="${RUNTIME_SA:-}"
CFBD_SECRET="${CFBD_SECRET:-cfbd-api-key}"
ANTHROPIC_SECRET="${ANTHROPIC_SECRET:-anthropic-api-key}"
LEGACY_PAPER_MODE="${LEGACY_PAPER_MODE:-false}"
BUILD_METHOD="${BUILD_METHOD:-docker}"
if [[ "$BUILD_METHOD" != docker && "$BUILD_METHOD" != cloud ]]; then
  echo "BUILD_METHOD must be docker or cloud." >&2
  exit 1
fi

if [[ ( -n "$SUBSCRIBER_API_URL" || -n "$PLAYERINTEL_API_URL" ) && "$SUBSCRIBER_SERVICE_AUTH" != "true" ]]; then
  echo "Set SUBSCRIBER_SERVICE_AUTH=true when configuring a private subscriber or PlayerIntel service." >&2
  exit 1
fi

if ! git diff --quiet HEAD -- src frontend; then
  echo "Warning: uncommitted changes in src or frontend; images tagged ${TAG} won't match that commit exactly." >&2
fi

image() { echo "${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/$1:${TAG}"; }
wanted() { [ "$ONLY" = all ] || [ "$ONLY" = "$1" ]; }
account() { echo "${RUNTIME_SA:-$1@${PROJECT_ID}.iam.gserviceaccount.com}"; }
url() { gcloud run services describe "$1" --project="$PROJECT_ID" --region="$REGION" --format='value(status.url)'; }

build() {      # service name, source folder
  build_directory "$1" "src/$2"
}

build_directory() {
  if [[ "$BUILD_METHOD" == cloud ]]; then
    gcloud builds submit "$2" --project="$PROJECT_ID" --tag="$(image "$1")" --quiet
  else
    docker build --platform=linux/amd64 -t "$(image "$1")" "$2"
    docker push "$(image "$1")"
  fi
}

# LOG_FORMAT=json makes each service log structured entries (src/*/cloud_logging.py, docs/monitoring.md).
# The options every service shares. Cloud Storage volumes need the second-generation environment.
COMMON=(--project="$PROJECT_ID" --region="$REGION" --execution-environment=gen2 --cpu-boost
        --timeout=900 --quiet)
DATA_VOLUME="name=data,type=cloud-storage,bucket=${DATA_BUCKET}"
PRODUCTION_VOLUME="name=production,type=cloud-storage,bucket=${ML_BUCKET},readonly=true,mount-options=only-dir=production"

if wanted bettor-etl; then
  build bettor-etl etl_worker
  gcloud run deploy bettor-etl "${COMMON[@]}" --image="$(image bettor-etl)" --port=8001 \
    --no-allow-unauthenticated --service-account="$(account bettor-etl)" \
    --memory=1Gi --cpu=1 --max-instances=2 \
    --set-env-vars=LOG_FORMAT=json --set-secrets="CFBD_API_KEY=${CFBD_SECRET}:latest" \
    --add-volume="$DATA_VOLUME" --add-volume-mount=volume=data,mount-path=/app/data
fi

if wanted bettor-regression; then
  build bettor-regression regression_service
  gcloud run deploy bettor-regression "${COMMON[@]}" --image="$(image bettor-regression)" --port=8002 \
    --no-allow-unauthenticated --service-account="$(account bettor-regression)" \
    --memory=2Gi --cpu=2 --max-instances=2 \
    --set-env-vars=LOG_FORMAT=json,DATA_PATH=/app/data/complete_df.csv,MODEL_DIR=/app/production,MODEL_FILE=model.joblib \
    --add-volume="${DATA_VOLUME},readonly=true" --add-volume-mount=volume=data,mount-path=/app/data \
    --add-volume="$PRODUCTION_VOLUME" --add-volume-mount=volume=production,mount-path=/app/production
fi

if wanted bettor-orchestrator; then
  build bettor-orchestrator orchestrator
  ETL_URL="$(url bettor-etl)"
  REGRESSION_URL="$(url bettor-regression)"
  for service in bettor-etl bettor-regression; do
    gcloud run services add-iam-policy-binding "$service" --project="$PROJECT_ID" --region="$REGION" \
      --member="serviceAccount:$(account bettor-orchestrator)" --role=roles/run.invoker > /dev/null
  done
  SECRETS="ANTHROPIC_API_KEY=${ANTHROPIC_SECRET}:latest,ACCESS_CODE=app-access-code:latest"
  # Optional: recent team news in the matchup analysis (app/news.py), if setup stored an Exa key
  if gcloud secrets describe exa-api-key --project="$PROJECT_ID" > /dev/null 2>&1; then
    SECRETS+=",EXA_API_KEY=exa-api-key:latest"
  fi
  # --max-instances=1: the vector store lives in this one process (see app/vectorstore.py).
  # An empty QDRANT_URL selects that embedded store.
  CALIBRATION_FILE=/app/production/calibration.json
  if [[ "$LEGACY_PAPER_MODE" == true ]]; then
    CALIBRATION_FILE=""
  fi
  ORCH_ENV="^|^LOG_FORMAT=json|QDRANT_URL=|SERVICE_AUTH=true|ETL_URL=${ETL_URL}|REGRESSION_URL=${REGRESSION_URL}|GCS_BUCKET=${PLANS_BUCKET}|ANTHROPIC_MODEL=${ANTHROPIC_MODEL}|DATA_DIR=/app/data|CALIBRATION_PATH=${CALIBRATION_FILE}|CORS_ORIGINS=${CORS_ORIGINS}|CORS_ORIGIN_REGEX=${CORS_ORIGIN_REGEX}|LEGACY_PAPER_MODE=${LEGACY_PAPER_MODE}"
  if [[ -n "$SUBSCRIBER_API_URL" ]]; then
    ORCH_ENV+="|SUBSCRIBER_API_URL=${SUBSCRIBER_API_URL}"
  fi
  if [[ -n "$PLAYERINTEL_API_URL" ]]; then
    ORCH_ENV+="|PLAYERINTEL_API_URL=${PLAYERINTEL_API_URL}"
  fi
  if [[ -n "$SUBSCRIBER_API_URL" || -n "$PLAYERINTEL_API_URL" ]]; then
    ORCH_ENV+="|SUBSCRIBER_SERVICE_AUTH=true"
  fi
  gcloud run deploy bettor-orchestrator "${COMMON[@]}" --image="$(image bettor-orchestrator)" --port=8000 \
    --allow-unauthenticated --service-account="$(account bettor-orchestrator)" \
    --memory=2Gi --cpu=2 --max-instances=1 \
    --update-env-vars="$ORCH_ENV" \
    --set-secrets="$SECRETS" \
    --add-volume="${DATA_VOLUME},readonly=true" --add-volume-mount=volume=data,mount-path=/app/data \
    --add-volume="$PRODUCTION_VOLUME" --add-volume-mount=volume=production,mount-path=/app/production
fi

if wanted bettor-web; then
  # The React app in nginx (frontend/). nginx forwards /api/* to the orchestrator's public URL, so
  # the browser talks to one origin and the orchestrator's access code still guards the costly calls.
  # Its own service account has no roles: it reads nothing and calls only a public URL.
  build_directory bettor-web frontend
  gcloud run deploy bettor-web "${COMMON[@]}" --image="$(image bettor-web)" --port=80 \
    --allow-unauthenticated --service-account="$(account bettor-web)" \
    --memory=512Mi --cpu=1 --max-instances=3 \
    --set-env-vars="API_UPSTREAM=$(url bettor-orchestrator)"
fi

APP_URL="$(url bettor-orchestrator)"
echo "Deployed. Checking ${APP_URL} ..."
curl -fsS --max-time 60 "${APP_URL}/health" && echo
curl -fsS --max-time 60 "${APP_URL}/status" && echo
WEB_URL="$(url bettor-web 2>/dev/null || true)"
if [ -n "$WEB_URL" ]; then
  curl -fsS --max-time 60 "${WEB_URL}/api/status" > /dev/null && echo "The app at ${WEB_URL} reaches the API."
  echo "Open ${WEB_URL}/ for the app, or ${APP_URL}/docs for the API (a first request after a quiet spell can take about 20 seconds)."
else
  echo "Open ${APP_URL}/ (a first request after a quiet spell can take about 20 seconds)."
fi
