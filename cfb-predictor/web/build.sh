#!/usr/bin/env bash
# Vercel build (vercel.json): the orchestrator's own page, pointed at the Cloud Run API.
# The browser calls the API directly (Vercel's proxy times out after 120 s, too short for
# "Load this week" with a refresh), so the orchestrator must allow this origin (CORS_ORIGINS).
# Usage: BETTOR_API_URL=https://bettor-orchestrator-....run.app bash web/build.sh   (from cfb-predictor/)
set -euo pipefail
cd "$(dirname "$0")/.."

API_URL="${BETTOR_API_URL:-}"
API_URL="${API_URL%/}"
if [[ ! "$API_URL" =~ ^https://[A-Za-z0-9.-]+$ ]]; then
  echo "Set BETTOR_API_URL to the orchestrator's https URL (no path), e.g. https://bettor-orchestrator-....run.app" >&2
  exit 1
fi

rm -rf web/dist && mkdir -p web/dist
MARKER='<!-- bettor-api-base: web/build.sh puts the API'"'"'s URL here for the Vercel build -->'
grep -qF "$MARKER" src/orchestrator/app/static/index.html || { echo "index.html is missing the API marker" >&2; exit 1; }
sed "s|${MARKER}|<script>window.BETTOR_API_BASE = \"${API_URL}\";</script>|" \
  src/orchestrator/app/static/index.html > web/dist/index.html
echo "Built web/dist/index.html for ${API_URL}"
