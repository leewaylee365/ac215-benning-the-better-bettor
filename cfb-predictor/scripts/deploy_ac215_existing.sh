#!/usr/bin/env bash
# Release images to existing ac215 services without replacing their runtime configuration.
set -euo pipefail

[[ "${PROJECT_ID:-}" == ac215-l3d-labs && "${REGION:-}" == us-east1 ]] || {
  echo "This release only targets ac215-l3d-labs in us-east1." >&2; exit 1;
}
: "${AR_REPO:?Set AC215_AR_REPO to the existing Artifact Registry repository}"
: "${RELEASE_ID:?Set a unique release ID}"
: "${RELEASE_SHA:?Set the full release commit SHA}"
[[ "$RELEASE_ID" =~ ^[0-9]+-[0-9]+$ && "$RELEASE_SHA" =~ ^[0-9a-f]{40}$ ]] || {
  echo "Invalid release ID or commit SHA." >&2; exit 1;
}
[[ "$AR_REPO" =~ ^[a-z][a-z0-9-]*$ ]] || { echo "Invalid registry name." >&2; exit 1; }

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[[ "$(git -C "$ROOT" rev-parse HEAD)" == "$RELEASE_SHA" ]] || {
  echo "The checkout does not match the release SHA." >&2; exit 1;
}
if [[ -n "$(git -C "$ROOT" status --porcelain --untracked-files=all -- . ':(exclude)/gha-creds-*.json')" ]]; then
  echo "Refusing to release a dirty checkout." >&2; exit 1
fi

services=(market-intel market-intel-playerintel bettor-etl bettor-regression bettor-orchestrator bettor-web)
contexts=(market-intelligence market-intelligence cfb-predictor/src/etl_worker cfb-predictor/src/regression_service
          cfb-predictor/src/orchestrator cfb-predictor/frontend)
registry="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}"
stage_tag="ci-${RELEASE_ID}"
old_revision=()
service_url=()
image_digest=()
new_revision=()

describe() {
  gcloud run services describe "$1" --project="$PROJECT_ID" --region="$REGION" --format=json
}

for i in "${!services[@]}"; do
  service="${services[$i]}"
  spec="$(describe "$service")"
  service_url[$i]="$(jq -er '.status.url' <<< "$spec")"
  old_revision[$i]="$(jq -er '
    [.status.traffic[] | select((.percent // 0) > 0)] as $active |
    if ($active | length) == 1 and $active[0].percent == 100
    then ($active[0].revisionName // .status.latestReadyRevisionName)
    else error("Expected exactly one revision receiving 100% of traffic") end
  ' <<< "$spec")"
  echo "$service: current revision ${old_revision[$i]}"
done

player_url="${service_url[1]}"
player_spec="$(describe market-intel-playerintel)"
jq -e '
  .spec.template.spec.containers[0] |
  ((.command // []) | index("uvicorn")) != null and
  ((.args // []) | index("market_intelligence.services.playerintel.main:app")) != null
' <<< "$player_spec" > /dev/null || {
  echo "PlayerIntel must use its service-specific uvicorn entrypoint." >&2; exit 1;
}
orch_spec="$(describe bettor-orchestrator)"
jq -e --arg url "$player_url" '
  [.spec.template.spec.containers[0].env[]? | select(.name == "PLAYERINTEL_API_URL" and .value == $url)] | length == 1
' <<< "$orch_spec" > /dev/null || {
  echo "Orchestrator PLAYERINTEL_API_URL must match the PlayerIntel service URL." >&2; exit 1;
}
jq -e '
  [.spec.template.spec.containers[0].env[]? | select(.name == "SUBSCRIBER_SERVICE_AUTH" and .value == "true")] | length == 1
' <<< "$orch_spec" > /dev/null || {
  echo "Orchestrator requires SUBSCRIBER_SERVICE_AUTH=true." >&2; exit 1;
}

gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
for i in "${!services[@]}"; do
  service="${services[$i]}"
  if [[ "$service" == market-intel-playerintel ]]; then
    image_digest[$i]="${image_digest[0]}"
    continue
  fi
  image="${registry}/${service}:${RELEASE_SHA}-${RELEASE_ID}"
  docker build --platform=linux/amd64 -t "$image" "$ROOT/${contexts[$i]}"
  docker push "$image"
  image_digest[$i]="$(docker image inspect --format '{{index .RepoDigests 0}}' "$image")"
  [[ "${image_digest[$i]}" == "${registry}/${service}@sha256:"* ]] || {
    echo "Missing pushed digest for $service." >&2; exit 1;
  }
done

for i in "${!services[@]}"; do
  service="${services[$i]}"
  gcloud run deploy "$service" --project="$PROJECT_ID" --region="$REGION" \
    --image="${image_digest[$i]}" --no-traffic --tag="$stage_tag" --quiet
  spec="$(describe "$service")"
  new_revision[$i]="$(jq -er --arg tag "$stage_tag" \
    '.status.traffic[] | select(.tag == $tag) | .revisionName' <<< "$spec")"
  stage_url="$(jq -er --arg tag "$stage_tag" \
    '.status.traffic[] | select(.tag == $tag) | .url' <<< "$spec")"
  if [[ "$service" == bettor-web ]]; then
    curl -fsS --retry 3 --max-time 30 "${stage_url}/api/status" > /dev/null
  elif [[ "$service" == bettor-orchestrator ]]; then
    curl -fsS --retry 3 --max-time 30 "${stage_url}/health" > /dev/null
    curl -fsS --retry 3 --max-time 60 "${stage_url}/playerintel/injuries?limit=1" |
      jq -e '(.items | type == "array") and (.has_more | type == "boolean")' > /dev/null
    status="$(curl -sS --max-time 60 -o /dev/null -w '%{http_code}' \
      -H 'Content-Type: application/json' -d '{"game_id":"readiness","question":"status"}' \
      "${stage_url}/subscriber/askmike")"
    [[ "$status" == 401 ]] || { echo "Staged subscriber chat must reject unauthenticated requests (got $status)." >&2; exit 1; }
  else
    token="$(gcloud auth print-identity-token --audiences="${service_url[$i]}")"
    curl -fsS --retry 3 --max-time 30 -H "Authorization: Bearer $token" "${stage_url}/health" > /dev/null
    if [[ "$service" == market-intel-playerintel ]]; then
      for path in /ready /ready/askdilzafer; do
        curl -fsS --retry 3 --max-time 60 -H "Authorization: Bearer ${token}" "${stage_url}${path}" |
          jq -e '.status == "ready"' > /dev/null
      done
      curl -fsS --retry 3 --max-time 60 -H "Authorization: Bearer ${token}" \
        "${stage_url}/api/v1/playerintel/injuries?limit=1" |
        jq -e '(.items | type == "array") and (.has_more | type == "boolean")' > /dev/null
      status="$(curl -sS --max-time 60 -o /dev/null -w '%{http_code}' \
        -H "X-Serverless-Authorization: Bearer ${token}" -H 'Content-Type: application/json' \
        -d '{"game_id":"readiness","question":"status"}' "${stage_url}/api/v1/subscribers/askmike")"
      [[ "$status" == 401 ]] || { echo "Staged PlayerIntel chat must reject unauthenticated requests (got $status)." >&2; exit 1; }
    fi
    unset token
  fi
  echo "$service: staged and health-checked ${new_revision[$i]}"
done

for i in "${!services[@]}"; do
  service="${services[$i]}"
  spec="$(describe "$service")"
  current="$(jq -er '
    [.status.traffic[] | select((.percent // 0) > 0)] as $active |
    if ($active | length) == 1 and $active[0].percent == 100
    then ($active[0].revisionName // .status.latestReadyRevisionName)
    else error("Production traffic changed during staging") end
  ' <<< "$spec")"
  [[ "$current" == "${old_revision[$i]}" ]] || {
    echo "$service traffic changed during staging; stop and inspect before continuing." >&2; exit 1;
  }
  gcloud run services update-traffic "$service" --project="$PROJECT_ID" --region="$REGION" \
    --to-revisions="${new_revision[$i]}=100" --quiet
  echo "$service: promoted ${new_revision[$i]}; rollback: ${old_revision[$i]}"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    echo "- ${service}: \`${new_revision[$i]}\` (${image_digest[$i]}); rollback \`${old_revision[$i]}\`" >> "$GITHUB_STEP_SUMMARY"
  fi
  gcloud run services update-traffic "$service" --project="$PROJECT_ID" --region="$REGION" \
    --remove-tags="$stage_tag" --quiet
done
