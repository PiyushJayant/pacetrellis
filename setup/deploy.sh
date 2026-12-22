#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=setup/common.sh
source "${SCRIPT_DIR}/common.sh"

ACTION="${1:-}"
# Reject mistakes before any lookup or release side effect.
case "${ACTION}" in
  rollback|privacy-erase) [[ $# == 2 && -n "$2" ]] || exit 2 ;;
  runtime-promote) [[ $# == 3 && -f "$2" && -f "$3" ]] || exit 2 ;;
  preflight|provision|build|resume|suspend|cost-status|toolbox|migrate|analytics|assistant|lifecycle|privacy|deploy|verify|promote|full)
    [[ $# == 1 ]] || { echo "Unexpected deployment arguments." >&2; exit 2; }
    ;;
  *) echo "Specify a supported deployment action." >&2; exit 2 ;;
esac
# The end-user credential is only needed by the smoke subprocess. Do not
# propagate it to build helpers, registry clients, or deployment commands.
export -n SMOKE_ID_TOKEN
if [[ "${ACTION}" != "suspend" && "${ACTION}" != "cost-status" ]]; then
  require_phase5 "${ACTION}"
fi

# A partial production configuration must never fall through to the demo path.
production_release() {
  [[ "${ENVIRONMENT,,}" == "production" || "${COST_PROFILE,,}" == "production" ]]
}

if [[ "${ACTION}" == "promote" ]] && production_release; then
  echo "Error: use runtime-promote with candidate and restore evidence in production." >&2
  exit 1
fi
if [[ "${ACTION}" =~ ^(full|verify|promote|runtime-promote)$ && "${AUTH_MODE}" == "identity_platform" &&
      -z "${SMOKE_ID_TOKEN:-}" ]]; then
  echo "Error: authenticated verification requires a fresh SMOKE_ID_TOKEN." >&2
  exit 1
fi
RELEASE_FILE="${REPO_ROOT}/release-manifest.txt"

release_commit() {
  local commit changes prefix
  prefix="$(git -C "${REPO_ROOT}" rev-parse --show-prefix)" || return 1
  commit="$(git -C "${REPO_ROOT}" rev-parse HEAD)" || return 1
  if [[ -n "${prefix}" || ! "${commit}" =~ ^[0-9a-f]{40}$ ||
        "${commit}" == "0000000000000000000000000000000000000000" ||
        ( -n "${GITHUB_SHA:-}" && "${GITHUB_SHA}" != "${commit}" ) ]]; then
    echo "Error: release requires the exact approved checkout at its repository root." >&2
    return 1
  fi
  changes="$(git --no-optional-locks -C "${REPO_ROOT}" status --porcelain=v1 \
    --untracked-files=all --ignore-submodules=none)" || return 1
  if [[ -n "${changes}" ]]; then
    echo "Error: release requires a clean checkout, including untracked files." >&2
    return 1
  fi
  printf '%s\n' "${commit}"
}

if [[ "${ACTION}" =~ ^(build|full|toolbox|migrate|assistant|lifecycle|privacy|deploy|verify|promote|runtime-promote)$ ]]; then
  BUILD_TAG="$(release_commit)"
else
  BUILD_TAG="not-required"
fi
IMAGE_ROOT="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}"
ASSISTANT_IMAGE="${IMAGE_ROOT}/${ASSISTANT_SERVICE_NAME}:${BUILD_TAG}"
TOOLBOX_IMAGE="${IMAGE_ROOT}/${TOOLBOX_SERVICE_NAME}:${BUILD_TAG}"
MIGRATION_IMAGE="${IMAGE_ROOT}/${MIGRATION_JOB_NAME}:${BUILD_TAG}"
DISPATCH_TOOLBOX_IMAGE="${IMAGE_ROOT}/${TOOLBOX_SERVICE_NAME}-dispatch:${BUILD_TAG}"

image_exists() {
  gcloud artifacts docker images describe "$1" --project="${PROJECT_ID}" \
    >/dev/null 2>&1
}

build_image() {
  local image="$1" source_dir="$2" config="$3"
  if [[ "${SKIP_EXISTING_IMAGES}" == "true" ]] && image_exists "${image}"; then
    echo "[SKIP] Existing immutable image: ${image}"
    return
  fi
  gcloud builds submit "${source_dir}" --project="${PROJECT_ID}" \
    --config="${source_dir}/${config}" --substitutions="_IMAGE_URI=${image}"
}

image_by_digest() {
  local tagged="$1" digest
  digest="$(gcloud artifacts docker images describe "${tagged}" --project="${PROJECT_ID}" \
    --format='value(image_summary.digest)')" || return 1
  [[ "${digest}" =~ ^sha256:[a-f0-9]{64}$ ]] || {
    echo "Error: missing or invalid digest for ${tagged}." >&2
    return 1
  }
  printf '%s@%s\n' "${tagged%:*}" "${digest}"
}

pin_images() {
  ASSISTANT_IMAGE="$(image_by_digest "${ASSISTANT_IMAGE}")"
  TOOLBOX_IMAGE="$(image_by_digest "${TOOLBOX_IMAGE}")"
  MIGRATION_IMAGE="$(image_by_digest "${MIGRATION_IMAGE}")"
  DISPATCH_TOOLBOX_IMAGE="$(image_by_digest "${DISPATCH_TOOLBOX_IMAGE}")"
}

release_manifest() {
  printf '%s\n' "${BUILD_TAG}" "${ASSISTANT_IMAGE}" "${TOOLBOX_IMAGE}" "${MIGRATION_IMAGE}" \
    "${DISPATCH_TOOLBOX_IMAGE}"
}

verify_release() {
  [[ -s "${RELEASE_FILE}" ]] || {
    echo "Error: release-manifest.txt from a successful build is required." >&2
    exit 1
  }
  # Treat the artifact as data. Resolve all four digests independently to
  # reject a different checkout, registry, or retagged image.
  pin_images
  [[ "$(<"${RELEASE_FILE}")" == "$(release_manifest)" ]] || {
    echo "Error: build manifest does not match HEAD and the registry digests." >&2
    exit 1
  }
}

build_images() {
  # Submit one immutable source snapshot for all images. Ignored local files
  # and edits made during a build must never be included under a commit tag.
  (
    local snapshot
    snapshot="$(mktemp -d)"
    trap 'rm -rf -- "${snapshot}"' EXIT
    git -C "${REPO_ROOT}" archive --format=tar "${BUILD_TAG}" | tar -xf - -C "${snapshot}"
    build_image "${TOOLBOX_IMAGE}" "${snapshot}" cloudbuild.toolbox.yaml
    build_image "${ASSISTANT_IMAGE}" "${snapshot}" cloudbuild.assistant.yaml
    build_image "${MIGRATION_IMAGE}" "${snapshot}" cloudbuild.migrate.yaml
    build_image "${DISPATCH_TOOLBOX_IMAGE}" "${snapshot}" cloudbuild.dispatch-toolbox.yaml
  )
  pin_images
  [[ "$(release_commit)" == "${BUILD_TAG}" ]] || {
    echo "Error: release checkout changed while building." >&2
    exit 1
  }
  release_manifest >"${RELEASE_FILE}"
}

deploy_toolbox() {
  local app_secret_version
  app_secret_version="$(secret_version "${APP_DB_SECRET}")"
  [[ -n "${app_secret_version}" ]] || {
    echo "Error: ${APP_DB_SECRET} has no enabled version." >&2
    exit 1
  }

  gcloud run deploy "${TOOLBOX_SERVICE_NAME}" --image="${TOOLBOX_IMAGE}" \
    --region="${REGION}" --project="${PROJECT_ID}" --platform=managed \
    --service-account="${TOOLBOX_SA}" --no-allow-unauthenticated --port=5000 \
    --cpu="${TOOLBOX_CPU}" --memory="${TOOLBOX_MEMORY}" \
    --min="${TOOLBOX_MIN_INSTANCES}" --max="${TOOLBOX_MAX_INSTANCES}" \
    --concurrency="${TOOLBOX_CONCURRENCY}" --timeout="${TOOLBOX_TIMEOUT}" \
    --cpu-throttling --labels="${RESOURCE_LABELS}" \
    --network="${VPC_NETWORK}" --subnet="${VPC_SUBNET}" \
    --vpc-egress=private-ranges-only \
    --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},ALLOYDB_REGION=${ALLOYDB_REGION},ALLOYDB_CLUSTER=${ALLOYDB_CLUSTER},ALLOYDB_INSTANCE=${ALLOYDB_INSTANCE},ALLOYDB_IP_TYPE=${ALLOYDB_IP_TYPE},ALLOYDB_DATABASE=${ALLOYDB_DATABASE},ALLOYDB_USER=${ALLOYDB_USER},EMBEDDING_MODEL=${EMBEDDING_MODEL},DEFAULT_PAGE_SIZE=${DEFAULT_PAGE_SIZE},DEFAULT_TIMEZONE=${DEFAULT_TIMEZONE}" \
    --set-secrets="ALLOYDB_PASSWORD=${APP_DB_SECRET}:${app_secret_version}"

  gcloud run services add-iam-policy-binding "${TOOLBOX_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" \
    --member="serviceAccount:${ASSISTANT_SA}" --role=roles/run.invoker --quiet
}

run_migration() {
  local admin_version app_version analytics_version privacy_version cdc_version instance_uri
  admin_version="$(secret_version "${ADMIN_DB_SECRET}")"
  app_version="$(secret_version "${APP_DB_SECRET}")"
  analytics_version="$(secret_version "${ANALYTICS_DB_SECRET}")"
  privacy_version="$(secret_version "${PRIVACY_DB_SECRET}")"
  cdc_version="$(secret_version "${CDC_DB_SECRET}")"
  instance_uri="projects/${PROJECT_ID}/locations/${REGION}/clusters/${ALLOYDB_CLUSTER}/instances/${ALLOYDB_INSTANCE}"

  gcloud run jobs deploy "${MIGRATION_JOB_NAME}" --image="${MIGRATION_IMAGE}" \
    --region="${REGION}" --project="${PROJECT_ID}" \
    --service-account="${MIGRATION_SA}" --network="${VPC_NETWORK}" \
    --subnet="${VPC_SUBNET}" --vpc-egress=private-ranges-only \
    --cpu="${MIGRATION_CPU}" --memory="${MIGRATION_MEMORY}" \
    --labels="${RESOURCE_LABELS}" \
    --command=python --args=-m,setup.migrate \
    --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},APPROVED_JOB_SCOPE=${PROJECT_ID}/${MIGRATION_JOB_NAME}/migrate,ALLOYDB_INSTANCE_URI=${instance_uri},ALLOYDB_DATABASE=${ALLOYDB_DATABASE},ADMIN_DB_USER=${ADMIN_DB_USER},ALLOYDB_USER=${ALLOYDB_USER},ANALYTICS_DB_USER=${ANALYTICS_DB_USER},PRIVACY_DB_USER=${PRIVACY_DB_USER},CDC_DB_USER=${CDC_DB_USER},EMBEDDING_MODEL=${EMBEDDING_MODEL},EMBEDDING_DIMENSIONS=${EMBEDDING_DIMENSIONS},SEED_DEMO=${SEED_DEMO},TAXONOMY_VERSION=${TAXONOMY_VERSION},AUTH_MODE=${AUTH_MODE},IDENTITY_PLATFORM_PROJECT_ID=${IDENTITY_PLATFORM_PROJECT_ID},DEFAULT_TENANT_ID=${DEFAULT_TENANT_ID},DEMO_SUBJECT_ID=${DEMO_SUBJECT_ID},BOOTSTRAP_IDP_SUBJECT=${BOOTSTRAP_IDP_SUBJECT},ANALYTICS_QUERY_TIMEOUT_SECONDS=${ANALYTICS_QUERY_TIMEOUT_SECONDS},DATASTREAM_PUBLICATION=${DATASTREAM_PUBLICATION},DATASTREAM_REPLICATION_SLOT=${DATASTREAM_REPLICATION_SLOT},DATASTREAM_SOURCE_SCHEMA=${DATASTREAM_SOURCE_SCHEMA},DATASTREAM_SOURCE_TABLE=${DATASTREAM_SOURCE_TABLE}" \
    --set-secrets="ADMIN_DB_PASSWORD=${ADMIN_DB_SECRET}:${admin_version},APP_DB_PASSWORD=${APP_DB_SECRET}:${app_version},ANALYTICS_DB_PASSWORD=${ANALYTICS_DB_SECRET}:${analytics_version},PRIVACY_DB_PASSWORD=${PRIVACY_DB_SECRET}:${privacy_version},CDC_DB_PASSWORD=${CDC_DB_SECRET}:${cdc_version}" \
    --max-retries=0 --task-timeout="${MIGRATION_TIMEOUT}s"
  gcloud run jobs execute "${MIGRATION_JOB_NAME}" --region="${REGION}" \
    --project="${PROJECT_ID}" --wait
}

ensure_scheduler_job() {
  local scheduler_job="$1" run_job="$2" schedule="$3" timezone="${4:-${LIFECYCLE_TIMEZONE}}"
  local run_uri="https://run.googleapis.com/v2/projects/${PROJECT_ID}/locations/${REGION}/jobs/${run_job}:run"
  local -a shared_args=(
    "--location=${REGION}"
    "--project=${PROJECT_ID}"
    "--schedule=${schedule}"
    "--time-zone=${timezone}"
    "--uri=${run_uri}"
    "--http-method=POST"
    "--message-body={}"
    "--oauth-service-account-email=${SCHEDULER_SA}"
    "--oauth-token-scope=https://www.googleapis.com/auth/cloud-platform"
    "--max-retry-attempts=2"
    "--attempt-deadline=60s"
  )
  if gcloud scheduler jobs describe "${scheduler_job}" --location="${REGION}" \
      --project="${PROJECT_ID}" >/dev/null 2>&1; then
    gcloud scheduler jobs update http "${scheduler_job}" "${shared_args[@]}" \
      --update-headers=Content-Type=application/json
  else
    gcloud scheduler jobs create http "${scheduler_job}" "${shared_args[@]}" \
      --headers=Content-Type=application/json
  fi
}

deploy_lifecycle_automation() {
  local action job_name scheduler_job additional_instances=""
  if [[ "${ENABLE_SCHEDULED_LIFECYCLE}" != "true" ]]; then
    for action in resume suspend; do
      scheduler_job="${LIFECYCLE_JOB_NAME}-${action}"
      gcloud scheduler jobs delete "${scheduler_job}" --location="${REGION}" \
        --project="${PROJECT_ID}" --quiet >/dev/null 2>&1 || true
      gcloud run jobs delete "${scheduler_job}" --region="${REGION}" \
        --project="${PROJECT_ID}" --quiet >/dev/null 2>&1 || true
    done
    echo "[SKIP] Scheduled lifecycle automation is disabled in .env."
    return
  fi

  if [[ "${ENABLE_ALLOYDB_READ_POOL}" == "true" ]]; then
    additional_instances="${ALLOYDB_READ_POOL}"
  fi

  for action in resume suspend; do
    job_name="${LIFECYCLE_JOB_NAME}-${action}"
    gcloud run jobs deploy "${job_name}" --image="${MIGRATION_IMAGE}" \
      --region="${REGION}" --project="${PROJECT_ID}" \
      --service-account="${LIFECYCLE_SA}" --command=python \
      --args="-m,setup.lifecycle,--action=${action}" \
      --cpu=1 --memory=512Mi --max-retries=1 --task-timeout=300s \
      --labels="${RESOURCE_LABELS}" \
      --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},APPROVED_JOB_SCOPE=${PROJECT_ID}/${job_name}/${action},ALLOYDB_REGION=${ALLOYDB_REGION},ALLOYDB_CLUSTER=${ALLOYDB_CLUSTER},ALLOYDB_INSTANCE=${ALLOYDB_INSTANCE},ALLOYDB_ADDITIONAL_INSTANCES=${additional_instances}"
    gcloud run jobs add-iam-policy-binding "${job_name}" --region="${REGION}" \
      --project="${PROJECT_ID}" --member="serviceAccount:${SCHEDULER_SA}" \
      --role=roles/run.invoker --quiet >/dev/null
  done
  ensure_scheduler_job "${LIFECYCLE_JOB_NAME}-resume" \
    "${LIFECYCLE_JOB_NAME}-resume" "${LIFECYCLE_RESUME_CRON}"
  ensure_scheduler_job "${LIFECYCLE_JOB_NAME}-suspend" \
    "${LIFECYCLE_JOB_NAME}-suspend" "${LIFECYCLE_SUSPEND_CRON}"
  echo "[OK] Scheduled AlloyDB lifecycle automation configured."
}

deploy_privacy_job() {
  local privacy_version pseudonymization_version instance_uri scheduler_job
  privacy_version="$(secret_version "${PRIVACY_DB_SECRET}")"
  pseudonymization_version="$(secret_version "${PSEUDONYMIZATION_SECRET}")"
  instance_uri="projects/${PROJECT_ID}/locations/${REGION}/clusters/${ALLOYDB_CLUSTER}/instances/${ALLOYDB_INSTANCE}"
  scheduler_job="${PRIVACY_JOB_NAME}-retention"
  [[ -n "${privacy_version}" && -n "${pseudonymization_version}" ]] || {
    echo "Error: privacy job secrets have no enabled numeric version." >&2
    exit 1
  }
  gcloud run jobs deploy "${PRIVACY_JOB_NAME}" --image="${MIGRATION_IMAGE}" \
    --region="${REGION}" --project="${PROJECT_ID}" \
    --service-account="${PRIVACY_SA}" --network="${VPC_NETWORK}" \
    --subnet="${VPC_SUBNET}" --vpc-egress=private-ranges-only \
    --command=python --args="-m,setup.privacy_job,retention" \
    --cpu=1 --memory=512Mi --max-retries=1 --task-timeout=900s \
    --labels="${RESOURCE_LABELS}" \
    --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},APPROVED_JOB_SCOPE=${PROJECT_ID}/${PRIVACY_JOB_NAME}/retention,ALLOYDB_INSTANCE_URI=${instance_uri},ALLOYDB_DATABASE=${ALLOYDB_DATABASE},PRIVACY_DB_USER=${PRIVACY_DB_USER},PRIVACY_RETENTION_DAYS=${PRIVACY_RETENTION_DAYS},PRIVACY_BATCH_SIZE=${PRIVACY_BATCH_SIZE},PRIVACY_MAX_BATCHES=${PRIVACY_MAX_BATCHES}" \
    --set-secrets="PRIVACY_DB_PASSWORD=${PRIVACY_DB_SECRET}:${privacy_version},PSEUDONYMIZATION_KEY=${PSEUDONYMIZATION_SECRET}:${pseudonymization_version}"
  gcloud run jobs add-iam-policy-binding "${PRIVACY_JOB_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" \
    --member="serviceAccount:${SCHEDULER_SA}" --role=roles/run.invoker \
    --quiet >/dev/null
  if [[ "${ENABLE_SCHEDULED_PRIVACY}" == "true" ]]; then
    ensure_scheduler_job "${scheduler_job}" "${PRIVACY_JOB_NAME}" \
      "${PRIVACY_RETENTION_CRON}" "${PRIVACY_TIMEZONE}"
  else
    gcloud scheduler jobs delete "${scheduler_job}" --location="${REGION}" \
      --project="${PROJECT_ID}" --quiet >/dev/null 2>&1 || true
    echo "[SKIP] Scheduled privacy retention is disabled in .env."
  fi
}

execute_privacy_erasure() {
  local request_id="${1:-}" confirmation
  [[ "${request_id}" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89aAbB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$ ]] || {
    echo "Error: privacy-erase requires a canonical request UUID." >&2
    exit 2
  }
  read -r -p "Type ERASE_REQUEST_${request_id} to execute the irreversible erasure: " confirmation
  [[ "${confirmation}" == "ERASE_REQUEST_${request_id}" ]] || {
    echo "Privacy erasure cancelled." >&2
    exit 1
  }
  gcloud run jobs execute "${PRIVACY_JOB_NAME}" --region="${REGION}" \
    --project="${PROJECT_ID}" \
    --update-env-vars="APPROVED_JOB_SCOPE=${PROJECT_ID}/${PRIVACY_JOB_NAME}/erase/${request_id}" \
    --args="-m,setup.privacy_job,erase,--request-id=${request_id}" --wait
}

ensure_bigquery_connection() {
  local payload response password_file token resource connection_url
  local connection_exists="false"
  if "${BQ_BIN}" show --connection --location="${REGION}" \
      --project_id="${PROJECT_ID}" "${BIGQUERY_CONNECTION_ID}" >/dev/null 2>&1; then
    connection_exists="true"
  fi
  payload="$(mktemp)"
  response="$(mktemp)"
  password_file="$(mktemp)"
  trap 'rm -f "${payload}" "${response}" "${password_file}"' RETURN
  chmod 600 "${payload}" "${response}" "${password_file}"
  gcloud secrets versions access \
    "$(secret_version "${ANALYTICS_DB_SECRET}")" --secret="${ANALYTICS_DB_SECRET}" \
    --project="${PROJECT_ID}" --out-file="${password_file}" >/dev/null
  resource="//alloydb.googleapis.com/projects/${PROJECT_ID}/locations/${REGION}/clusters/${ALLOYDB_CLUSTER}/instances/${ANALYTICS_ALLOYDB_INSTANCE}"
  "${PYTHON_BIN}" - "${payload}" "${resource}" "${ALLOYDB_DATABASE}" \
      "${ANALYTICS_DB_USER}" "${password_file}" <<'PY'
import json, sys
path, resource, database, username, password_path = sys.argv[1:]
with open(password_path, encoding="utf-8") as secret_stream:
    password = secret_stream.read()
with open(path, "w", encoding="utf-8") as stream:
    json.dump({
        "friendlyName": "Productivity AlloyDB live analytics",
        "configuration": {
            "connectorId": "google-alloydb",
            "asset": {"database": database, "googleCloudResource": resource},
            "authentication": {"usernamePassword": {
                "username": username, "password": {"plaintext": password}
            }},
        },
    }, stream)
PY
  token="$(gcloud auth print-access-token)"
  connection_url="https://bigqueryconnection.googleapis.com/v1/projects/${PROJECT_ID}/locations/${REGION}/connections"
  if [[ "${connection_exists}" == "true" ]]; then
    curl -fsS -X PATCH \
      "${connection_url}/${BIGQUERY_CONNECTION_ID}?updateMask=friendlyName,configuration" \
      -H "Authorization: Bearer ${token}" -H 'Content-Type: application/json' \
      --data-binary "@${payload}" >"${response}"
  else
    curl -fsS -X POST \
      "${connection_url}?connectionId=${BIGQUERY_CONNECTION_ID}" \
      -H "Authorization: Bearer ${token}" -H 'Content-Type: application/json' \
      --data-binary "@${payload}" >"${response}"
  fi
  unset token

  local connection_sa
  connection_sa="$("${PYTHON_BIN}" - "${response}" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
print(data.get("configuration", {}).get("authentication", {}).get("serviceAccount", ""))
PY
)"
  [[ -n "${connection_sa}" ]] || {
    echo "Error: BigQuery connection response did not contain a service account." >&2
    exit 1
  }
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${connection_sa}" --role=roles/alloydb.client \
    --condition=None --quiet >/dev/null
}

assistant_revision() {
  # A split rollout has no single rollback target. Fail closed on ambiguous
  # traffic, missing tags, or a requested rollback to an unapproved candidate.
  local revision
  revision="$(gcloud run services describe "${ASSISTANT_SERVICE_NAME}" --region="${REGION}" \
    --project="${PROJECT_ID}" --format=json | "${PYTHON_BIN}" -c '
import json, sys
traffic = json.load(sys.stdin)["status"]["traffic"]
if sys.argv[1] == "baseline":
    current, = (t for t in traffic if t.get("percent", 0) > 0)
    if current["percent"] != 100:
        raise SystemExit(1)
else:
    current, = (t for t in traffic if t.get("tag") == "rollback")
    if any(t.get("tag") == "candidate" and t["revisionName"] == current["revisionName"]
           for t in traffic):
        raise SystemExit(1)
print(current["revisionName"])
' "$1")" || return 1
  [[ "${revision}" == "${ASSISTANT_SERVICE_NAME}-"* &&
     "${revision}" =~ ^[a-z][a-z0-9-]{0,61}[a-z0-9]$ ]] || return 1
  printf '%s\n' "${revision}"
}

require_assistant_baseline() {
  # A first Cloud Run deployment receives traffic immediately. In production
  # require an independently approved serving baseline before staging upgrades.
  if ! assistant_revision baseline >/dev/null; then
    echo "Error: production requires a ready assistant baseline before candidate deployment." >&2
    return 1
  fi
}

deploy_assistant() {
  local toolbox_url pseudonymization_version
  local web_key_version web_key_secret=""
  local -a traffic_args=(--tag=candidate)
  local budget_env="" key value
  case "${ENABLE_CONTEXT_EMBEDDINGS:-false}" in
    true|false) budget_env=",ENABLE_CONTEXT_EMBEDDINGS=${ENABLE_CONTEXT_EMBEDDINGS:-false}" ;;
    *) echo "Invalid ENABLE_CONTEXT_EMBEDDINGS" >&2; return 1 ;;
  esac
  if [[ -n "${ANALYTICS_SCAN_BYTES_PER_DAY:-}" ]]; then
    budget_env+=",ANALYTICS_SCAN_BYTES_PER_DAY=${ANALYTICS_SCAN_BYTES_PER_DAY}"
  fi
  for key in AGENT_MAX_MODEL_CALLS AGENT_MAX_ELAPSED_SECONDS AGENT_MAX_TOTAL_TOKENS \
      MODEL_INPUT_USD_PER_MILLION MODEL_OUTPUT_USD_PER_MILLION AGENT_MAX_COST_USD; do
    value="${!key:-}"
    [[ -n "${value}" ]] || continue
    if [[ "${key}" == *USD* ]]; then
      [[ "${value}" =~ ^[0-9]{1,9}([.][0-9]{1,9})?$ && "${value}" =~ [1-9] ]] || {
        echo "Error: ${key} must be a positive decimal." >&2
        exit 1
      }
    elif [[ ! "${value}" =~ ^[1-9][0-9]{0,8}$ ]]; then
      echo "Error: ${key} must be a positive integer." >&2
      exit 1
    fi
    budget_env+=",${key}=${value}"
  done
  if [[ "${budget_env}" == *USD* && ( -z "${MODEL_INPUT_USD_PER_MILLION:-}" || \
      -z "${MODEL_OUTPUT_USD_PER_MILLION:-}" ) ]]; then
    echo "Error: configure both model token rates before enabling cost estimates." >&2
    exit 1
  fi
  toolbox_url="$(gcloud run services describe "${TOOLBOX_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" --format='value(status.url)')"
  [[ "${toolbox_url}" == https://* ]] || {
    echo "Error: deployed Toolbox URL is invalid." >&2
    exit 1
  }
  pseudonymization_version="$(secret_version "${PSEUDONYMIZATION_SECRET}")"
  [[ "${pseudonymization_version}" =~ ^[0-9]+$ ]] || {
    echo "Error: no numeric pseudonymization secret version is available." >&2
    exit 1
  }
  if [[ -n "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET:-}" ]]; then
    [[ "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET}" =~ ^[A-Za-z0-9_-]{1,255}$ ]] || return 1
    web_key_version="$(secret_version "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET}")"
    [[ "${web_key_version}" =~ ^[0-9]+$ ]] || return 1
    web_key_secret=",IDENTITY_PLATFORM_WEB_API_KEY=${IDENTITY_PLATFORM_WEB_API_KEY_SECRET}:${web_key_version}"
  fi

  if production_release; then
    # Preserve the baseline IAM policy. Never add a public invoker here.
    traffic_args+=(--no-traffic --quiet)
  else
    traffic_args+=(--allow-unauthenticated)
    if gcloud run services describe "${ASSISTANT_SERVICE_NAME}" \
        --region="${REGION}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
      traffic_args+=(--no-traffic)
    fi
  fi

  gcloud run deploy "${ASSISTANT_SERVICE_NAME}" --image="${ASSISTANT_IMAGE}" \
    --region="${REGION}" --project="${PROJECT_ID}" --platform=managed \
    --service-account="${ASSISTANT_SA}" \
    --cpu="${ASSISTANT_CPU}" --memory="${ASSISTANT_MEMORY}" \
    --min="${ASSISTANT_MIN_INSTANCES}" --max="${ASSISTANT_MAX_INSTANCES}" \
    --concurrency="${ASSISTANT_CONCURRENCY}" --timeout="${ASSISTANT_TIMEOUT}" \
    --cpu-throttling --labels="${RESOURCE_LABELS}" \
    "${traffic_args[@]}" \
    --set-env-vars="APP_MODE=${APP_MODE},GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${VERTEX_LOCATION},REGION=${REGION},GOOGLE_GENAI_USE_VERTEXAI=${GOOGLE_GENAI_USE_VERTEXAI},MODEL=${MODEL},EMBEDDING_MODEL=${EMBEDDING_MODEL},TOOLBOX_URL=${toolbox_url},TOOLBOX_AUDIENCE=${toolbox_url},ENVIRONMENT=${ENVIRONMENT},COST_PROFILE=${COST_PROFILE},BIGQUERY_DATASET=${BIGQUERY_DATASET},BIGQUERY_CONNECTION_ID=${BIGQUERY_CONNECTION_ID},BIGQUERY_ANALYTICS_PROCEDURE=${BIGQUERY_ANALYTICS_PROCEDURE},ANALYTICS_BACKEND=${ANALYTICS_BACKEND},BIGQUERY_NATIVE_TVF=${BIGQUERY_NATIVE_TVF},ANALYTICS_RETRY_ATTEMPTS=${ANALYTICS_RETRY_ATTEMPTS},ANALYTICS_RETRY_BASE_SECONDS=${ANALYTICS_RETRY_BASE_SECONDS},ANALYTICS_RETRY_MAX_SECONDS=${ANALYTICS_RETRY_MAX_SECONDS},PRIVACY_RETENTION_DAYS=${PRIVACY_RETENTION_DAYS},TAXONOMY_VERSION=${TAXONOMY_VERSION},ROUTER_MAX_OUTPUT_TOKENS=${ROUTER_MAX_OUTPUT_TOKENS},ROUTER_THINKING_BUDGET=${ROUTER_THINKING_BUDGET},SPECIALIST_MAX_OUTPUT_TOKENS=${SPECIALIST_MAX_OUTPUT_TOKENS},SPECIALIST_THINKING_BUDGET=${SPECIALIST_THINKING_BUDGET},ANALYTICS_MAX_OUTPUT_TOKENS=${ANALYTICS_MAX_OUTPUT_TOKENS},ANALYTICS_THINKING_BUDGET=${ANALYTICS_THINKING_BUDGET},ANALYTICS_MAX_RANGE_DAYS=${ANALYTICS_MAX_RANGE_DAYS},ANALYTICS_QUERY_TIMEOUT_SECONDS=${ANALYTICS_QUERY_TIMEOUT_SECONDS},ANALYTICS_MAX_BYTES_BILLED=${ANALYTICS_MAX_BYTES_BILLED},AGENT_CONTEXT_MAX_EVENTS=${AGENT_CONTEXT_MAX_EVENTS}${budget_env},MODEL_TEMPERATURE=${MODEL_TEMPERATURE},DEFAULT_TIMEZONE=${DEFAULT_TIMEZONE},DEFAULT_PAGE_SIZE=${DEFAULT_PAGE_SIZE},LOG_LEVEL=${LOG_LEVEL},STRUCTURED_LOGGING=${STRUCTURED_LOGGING},ENABLE_REQUEST_LOGGING=${ENABLE_REQUEST_LOGGING},REQUEST_ID_HEADER=${REQUEST_ID_HEADER},AUTH_MODE=${AUTH_MODE},IDENTITY_PLATFORM_PROJECT_ID=${IDENTITY_PLATFORM_PROJECT_ID},IDENTITY_PLATFORM_TENANT_ID=${IDENTITY_PLATFORM_TENANT_ID:-},IDENTITY_TENANT_CLAIM=${IDENTITY_TENANT_CLAIM},IDENTITY_ROLE_CLAIM=${IDENTITY_ROLE_CLAIM},DEFAULT_TENANT_ID=${DEFAULT_TENANT_ID},DEMO_SUBJECT_ID=${DEMO_SUBJECT_ID},AUTH_CLOCK_SKEW_SECONDS=${AUTH_CLOCK_SKEW_SECONDS}" \
    --set-secrets="PSEUDONYMIZATION_KEY=${PSEUDONYMIZATION_SECRET}:${pseudonymization_version}${web_key_secret}"
}

setup_analytics() {
  GOOGLE_CLOUD_PROJECT="${PROJECT_ID}" REGION="${REGION}" \
    BIGQUERY_DATASET="${BIGQUERY_DATASET}" \
    BIGQUERY_CONNECTION_ID="${BIGQUERY_CONNECTION_ID}" \
    BIGQUERY_ANALYTICS_PROCEDURE="${BIGQUERY_ANALYTICS_PROCEDURE}" \
    ANALYTICS_MAX_RANGE_DAYS="${ANALYTICS_MAX_RANGE_DAYS}" \
    DEFAULT_TIMEZONE="${DEFAULT_TIMEZONE}" \
    "${PYTHON_BIN}" "${SCRIPT_DIR}/bigquery_setup.py"
}

alloydb_details() {
  local instance="${1:-${ALLOYDB_INSTANCE}}"
  gcloud alloydb instances describe "${instance}" \
    --cluster="${ALLOYDB_CLUSTER}" --region="${REGION}" --project="${PROJECT_ID}" \
    --format='value(state,activationPolicy,machineConfig.machineType,availabilityType)'
}

wait_for_alloydb_state() {
  local instance="$1" expected="$2" elapsed=0 state=""
  while (( elapsed < ALLOYDB_STATE_TIMEOUT_SECONDS )); do
    state="$(gcloud alloydb instances describe "${instance}" \
      --cluster="${ALLOYDB_CLUSTER}" --region="${REGION}" --project="${PROJECT_ID}" \
      --format='value(state)' 2>/dev/null || true)"
    [[ "${state}" == "${expected}" ]] && return
    sleep 10
    elapsed=$((elapsed + 10))
  done
  echo "Error: AlloyDB ${instance} did not reach ${expected} within ${ALLOYDB_STATE_TIMEOUT_SECONDS}s." >&2
  exit 1
}

resume_alloydb() {
  local instance state activation _machine _availability
  local -a instances=("${ALLOYDB_INSTANCE}")
  [[ "${ENABLE_ALLOYDB_READ_POOL}" == "true" ]] && instances+=("${ALLOYDB_READ_POOL}")
  for instance in "${instances[@]}"; do
    read -r state activation _machine _availability < <(alloydb_details "${instance}")
    if [[ "${state}" == "READY" && "${activation}" == "ALWAYS" ]]; then
      echo "[OK] AlloyDB ${instance} is already running."
      continue
    fi
    gcloud alloydb instances update "${instance}" \
      --cluster="${ALLOYDB_CLUSTER}" --region="${REGION}" \
      --project="${PROJECT_ID}" --activation-policy=ALWAYS --quiet
    wait_for_alloydb_state "${instance}" READY
    echo "[OK] AlloyDB ${instance} resumed."
  done
}

suspend_alloydb() {
  local instance state activation _machine _availability confirmation
  local -a instances=("${ALLOYDB_INSTANCE}")
  if [[ "${COST_PROFILE}" == "production" ]]; then
    read -r -p "Type ${PROJECT_ID} to suspend the production database: " confirmation
    [[ "${confirmation}" == "${PROJECT_ID}" ]] || {
      echo "Suspension cancelled."
      exit 1
    }
  fi
  if [[ "${ALLOYDB_READ_POOL}" != "${ALLOYDB_INSTANCE}" ]] &&
      gcloud alloydb instances describe "${ALLOYDB_READ_POOL}" \
        --cluster="${ALLOYDB_CLUSTER}" --region="${REGION}" \
        --project="${PROJECT_ID}" >/dev/null 2>&1; then
    instances+=("${ALLOYDB_READ_POOL}")
  fi
  for instance in "${instances[@]}"; do
    read -r state activation _machine _availability < <(alloydb_details "${instance}")
    if [[ "${state}" == "STOPPED" || "${activation}" == "NEVER" ]]; then
      echo "[OK] AlloyDB ${instance} is already suspended."
      continue
    fi
    gcloud alloydb instances update "${instance}" \
      --cluster="${ALLOYDB_CLUSTER}" --region="${REGION}" \
      --project="${PROJECT_ID}" --activation-policy=NEVER --quiet
    wait_for_alloydb_state "${instance}" STOPPED
    echo "[OK] AlloyDB ${instance} suspended; instance compute billing is stopped."
  done
}

set_service_min_instances() {
  local service="$1" desired="$2" maximum="$3" current
  current="$(gcloud run services describe "${service}" --region="${REGION}" \
    --project="${PROJECT_ID}" --format=json | "${PYTHON_BIN}" -c \
    "import json,sys; d=json.load(sys.stdin); root=d.get('metadata',{}).get('annotations',{}); rev=d.get('spec',{}).get('template',{}).get('metadata',{}).get('annotations',{}); print(root.get('run.googleapis.com/minScale',rev.get('autoscaling.knative.dev/minScale','0')))")"
  [[ "${current}" == "${desired}" ]] && return
  gcloud run services update "${service}" --region="${REGION}" \
    --project="${PROJECT_ID}" --min="${desired}" --max="${maximum}" --quiet
}

remove_assistant_public_access() {
  gcloud run services remove-iam-policy-binding "${ASSISTANT_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" --member=allUsers \
    --role=roles/run.invoker --quiet >/dev/null 2>&1 || true
}

restore_assistant_public_access() {
  gcloud run services add-iam-policy-binding "${ASSISTANT_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" --member=allUsers \
    --role=roles/run.invoker --quiet >/dev/null
}

set_schedulers_state() {
  local action="$1" scheduler_job
  shift
  for scheduler_job in "$@"; do
    if gcloud scheduler jobs describe "${scheduler_job}" --location="${REGION}" \
        --project="${PROJECT_ID}" >/dev/null 2>&1; then
      gcloud scheduler jobs "${action}" "${scheduler_job}" --location="${REGION}" \
        --project="${PROJECT_ID}" --quiet >/dev/null
    fi
  done
}

remove_hosted_uptime_check() {
  local uptime
  while IFS= read -r uptime; do
    [[ -z "${uptime}" ]] || gcloud monitoring uptime delete "${uptime}" \
      --project="${PROJECT_ID}" --quiet >/dev/null
  done < <(gcloud monitoring uptime list-configs --project="${PROJECT_ID}" \
    --format=json | "${PYTHON_BIN}" -c \
    "import json,sys; [print(x['name']) for x in json.load(sys.stdin) if x.get('displayName') == 'Productivity Intelligence hosted liveness']")
}

suspend_application() {
  remove_assistant_public_access
  set_schedulers_state pause "${LIFECYCLE_JOB_NAME}-resume" \
    "${LIFECYCLE_JOB_NAME}-suspend" "${PRIVACY_JOB_NAME}-retention"
  remove_hosted_uptime_check
  set_service_min_instances \
    "${ASSISTANT_SERVICE_NAME}" 0 "${ASSISTANT_MAX_INSTANCES}"
  set_service_min_instances \
    "${TOOLBOX_SERVICE_NAME}" 0 "${TOOLBOX_MAX_INSTANCES}"
  suspend_alloydb
  echo "[OK] Application quiesced: public invocation disabled and compute scaled to zero."
  echo "[INFO] Retained databases, backups, images, logs, and secrets may still incur storage charges."
}

resume_application() {
  resume_alloydb
  set_service_min_instances \
    "${TOOLBOX_SERVICE_NAME}" "${TOOLBOX_MIN_INSTANCES}" "${TOOLBOX_MAX_INSTANCES}"
  set_service_min_instances \
    "${ASSISTANT_SERVICE_NAME}" "${ASSISTANT_MIN_INSTANCES}" "${ASSISTANT_MAX_INSTANCES}"
  if ! production_release; then
    restore_assistant_public_access
  fi
  if [[ "${ENABLE_SCHEDULED_LIFECYCLE}" == "true" ]]; then
    set_schedulers_state resume "${LIFECYCLE_JOB_NAME}-resume" \
      "${LIFECYCLE_JOB_NAME}-suspend"
  fi
  if [[ "${ENABLE_SCHEDULED_PRIVACY}" == "true" ]]; then
    set_schedulers_state resume "${PRIVACY_JOB_NAME}-retention"
  fi
  if [[ "${ENABLE_MONITORING}" == "true" ]]; then
    bash "${SCRIPT_DIR}/monitoring.sh" apply
  fi
  echo "[OK] Application resumed. Production ingress requires separate IAM review."
}

cost_status() {
  local state activation machine availability monthly
  read -r state activation machine availability < <(alloydb_details)
  monthly="$("${PYTHON_BIN}" -c \
    "print(f'{float(\"${ALLOYDB_ESTIMATED_HOURLY_USD}\") * 730:.2f}')")"
  cat <<EOF
Cost profile: ${COST_PROFILE}
Project: ${PROJECT_ID}
AlloyDB: state=${state}, activation=${activation}, machine=${machine}, availability=${availability}
Configured running estimate: USD ${ALLOYDB_ESTIMATED_HOURLY_USD}/hour (USD ${monthly}/730-hour month)
Cloud Run bounds: assistant ${ASSISTANT_MIN_INSTANCES}-${ASSISTANT_MAX_INSTANCES}, toolbox ${TOOLBOX_MIN_INSTANCES}-${TOOLBOX_MAX_INSTANCES}
EOF
}

# Keep verification evidence in this process. A separate promotion must repeat
# the checks against its own approved manifest, even after a successful verify.
VERIFIED_REVISION=""

candidate_target() {
  local target revision url image
  target="$(gcloud run services describe "${ASSISTANT_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" --format=json | \
    "${PYTHON_BIN}" -c '
import json, sys
candidate, = (t for t in json.load(sys.stdin)["status"]["traffic"] if t.get("tag") == "candidate")
print(candidate["revisionName"], candidate["url"])
')" || return 1
  read -r revision url <<<"${target}"
  [[ "${revision}" == "${ASSISTANT_SERVICE_NAME}-"* &&
     "${revision}" =~ ^[a-z][a-z0-9-]{0,61}[a-z0-9]$ &&
     "${url}" =~ ^https://[a-z0-9.-]+\.run\.app$ ]] || {
    echo "Error: invalid candidate target." >&2
    return 1
  }
  image="$(gcloud run revisions describe "${revision}" --region="${REGION}" \
    --project="${PROJECT_ID}" --format='value(status.imageDigest)')" || return 1
  [[ "${ASSISTANT_IMAGE}" =~ @sha256:[a-f0-9]{64}$ &&
     ( "${image}" == "${ASSISTANT_IMAGE}" || "${image}" == "${ASSISTANT_IMAGE##*@}" ) ]] || {
    echo "Error: candidate image differs from the approved release." >&2
    return 1
  }
  printf '%s %s\n' "${revision}" "${url}"
}

verify_candidate() {
  local toolbox_url assistant_url unauth_status identity_token target revision
  VERIFIED_REVISION=""
  target="$(candidate_target)"
  read -r revision assistant_url <<<"${target}"
  local -a assistant_smoke_arg=("--assistant-url=${assistant_url}")
  if [[ "${AUTH_MODE}" == "disabled" ]]; then
    unset SMOKE_ID_TOKEN
  elif [[ "${AUTH_MODE}" != "identity_platform" || -z "${SMOKE_ID_TOKEN:-}" ]]; then
    echo "Error: authenticated verification requires a fresh SMOKE_ID_TOKEN." >&2
    exit 1
  fi
  toolbox_url="$(gcloud run services describe "${TOOLBOX_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" --format='value(status.url)')"
  unauth_status="$(curl -sS -o /dev/null -w '%{http_code}' "${toolbox_url}" || true)"
  [[ "${unauth_status}" == "401" || "${unauth_status}" == "403" ]] || {
    echo "Error: Toolbox accepted unauthenticated traffic (HTTP ${unauth_status})." >&2
    exit 1
  }
  identity_token="$(gcloud auth print-identity-token \
    --impersonate-service-account="${ASSISTANT_SA}" --audiences="${toolbox_url}")"
  printf 'Authorization: Bearer %s\n' "${identity_token}" | \
    curl -fsS -H @- "${toolbox_url}" >/dev/null
  unset identity_token

  local health_status readiness_file
  health_status="$(curl -sS -o /dev/null -w '%{http_code}' "${assistant_url}/healthz")"
  if [[ "${health_status}" == "404" ]]; then
    # Google Front End reserves exact /healthz on run.app services.
    curl -fsS "${assistant_url}/health" >/dev/null
  elif [[ "${health_status}" != "200" ]]; then
    echo "Error: candidate liveness failed with HTTP ${health_status}." >&2
    exit 1
  fi
  readiness_file="$(mktemp)"
  trap 'rm -f "${readiness_file}"' RETURN
  curl -fsS "${assistant_url}/readyz" >"${readiness_file}"
  "${PYTHON_BIN}" - "${readiness_file}" "${APP_MODE}" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
expected = (
    ["analytics_agent"]
    if sys.argv[2] == "prototype"
    else ["analytics_agent", "calendar_agent", "notes_agent", "task_agent"]
)
if not data.get("ready") or sorted(data.get("loaded_agents", [])) != expected:
    raise SystemExit("candidate readiness mismatch")
PY
  if [[ "${APP_MODE}" == "full" ]]; then
    echo "[CHECK] Synthetic CRUD and conversational smoke"
  else
    assistant_smoke_arg+=(--analytics-only)
  fi
  SMOKE_ID_TOKEN="${SMOKE_ID_TOKEN:-}" "${PYTHON_BIN}" "${SCRIPT_DIR}/smoke_test.py" \
    --project="${PROJECT_ID}" --region="${REGION}" \
    --toolbox-url="${toolbox_url}" --service-account="${ASSISTANT_SA}" \
    "${assistant_smoke_arg[@]}" --dataset="${BIGQUERY_DATASET}" \
    --connection="${BIGQUERY_CONNECTION_ID}" \
    --timezone="${DEFAULT_TIMEZONE}" --auth-mode="${AUTH_MODE}" \
    --identity-project="${IDENTITY_PLATFORM_PROJECT_ID}" \
    --bootstrap-subject="${BOOTSTRAP_IDP_SUBJECT}" \
    --tenant-id="${DEFAULT_TENANT_ID}" \
    --demo-subject-id="${DEMO_SUBJECT_ID}"
  [[ "$(candidate_target)" == "${target}" ]] || {
    echo "Error: candidate changed during verification." >&2
    exit 1
  }
  VERIFIED_REVISION="${revision}"
  echo "[OK] Candidate verified: ${revision}"
}

promote() {
  local target baseline
  local -a rollback_args=()
  if production_release && [[ -z "${1:-}" || "$1" != "${VERIFIED_REVISION}" ]]; then
    echo "Error: production requires evidence for the verified revision." >&2
    return 1
  fi
  target="$(candidate_target)"
  [[ -n "${VERIFIED_REVISION}" && "${target%% *}" == "${VERIFIED_REVISION}" ]] || {
    echo "Error: candidate does not match the verified revision." >&2
    exit 1
  }
  if production_release; then
    baseline="$(assistant_revision baseline)"
    [[ "${baseline}" != "${VERIFIED_REVISION}" ]] || {
      echo "Error: candidate is already serving production traffic." >&2
      return 1
    }
    rollback_args+=("--update-tags=rollback=${baseline}")
  fi
  gcloud run services update-traffic "${ASSISTANT_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" "${rollback_args[@]}" \
    --to-revisions="${VERIFIED_REVISION}=100"
  gcloud run services describe "${ASSISTANT_SERVICE_NAME}" --region="${REGION}" \
    --project="${PROJECT_ID}" --format='value(status.url)'
}

runtime_promote() {
  local target
  [[ "${AUTH_MODE}" == "identity_platform" && "${APP_MODE}" == "full" &&
     "${ENVIRONMENT}" == "production" && "${COST_PROFILE}" == "production" &&
     -n "${SMOKE_ID_TOKEN:-}" &&
     $# == 2 && -f "$1" && -f "$2" ]] || {
    echo "Error: runtime promotion requires authenticated full production mode and both evidence files." >&2
    return 1
  }
  target="$(candidate_target)"
  # Keep evidence paths relative to the caller and import the checked-out validator.
  PYTHONPATH="${REPO_ROOT}" "${PYTHON_BIN}" -P -m setup.runtime_release \
    --probe "$1" --restore "$2" --commit "${BUILD_TAG}" --revision "${target%% *}"
  verify_candidate
  [[ "${VERIFIED_REVISION}" == "${target%% *}" ]] || {
    echo "Error: smoke test revision differs from the runtime evidence." >&2
    return 1
  }
  promote "${target%% *}"
}

rollback() {
  local revision="${1:-}"
  [[ "${revision}" == "${ASSISTANT_SERVICE_NAME}-"* &&
     "${revision}" =~ ^[a-z][a-z0-9-]{0,61}[a-z0-9]$ ]] || {
    echo "Usage: $0 rollback REVISION" >&2
    exit 1
  }
  if production_release && [[ "$(assistant_revision rollback)" != "${revision}" ]]; then
    echo "Error: production rollback must match the prior tagged baseline." >&2
    return 1
  fi
  gcloud run services update-traffic "${ASSISTANT_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" \
    --to-revisions="${revision}=100"
}

if [[ "${ACTION}" == "suspend" || "${ACTION}" == "cost-status" ]]; then
  preflight_project_access
else
  preflight
fi
if [[ "${ACTION}" =~ ^(toolbox|migrate|assistant|lifecycle|privacy|deploy|verify|promote|runtime-promote)$ ]]; then
  verify_release
fi
if [[ "${ACTION}" =~ ^(assistant|deploy|full)$ ]] && production_release; then
  require_assistant_baseline
fi
case "${ACTION}" in
  preflight) ;;
  provision) bash "${SCRIPT_DIR}/provision.sh" ;;
  build) build_images ;;
  resume) resume_application ;;
  suspend) suspend_application ;;
  cost-status) cost_status ;;
  migrate) resume_alloydb; run_migration ;;
  lifecycle) deploy_lifecycle_automation ;;
  privacy) deploy_privacy_job ;;
  privacy-erase) execute_privacy_erasure "${2:-}" ;;
  toolbox) deploy_toolbox ;;
  assistant) deploy_assistant ;;
  analytics) ensure_bigquery_connection; setup_analytics ;;
  deploy)
    resume_alloydb
    run_migration
    deploy_toolbox
    ensure_bigquery_connection
    setup_analytics
    deploy_assistant
    deploy_lifecycle_automation
    deploy_privacy_job
    ;;
  verify) verify_candidate ;;
  promote) verify_candidate; promote ;;
  runtime-promote) runtime_promote "${@:2}" ;;
  rollback) rollback "${2:-}" ;;
  full)
    bash "${SCRIPT_DIR}/provision.sh"
    if [[ "${AUTH_MODE}" == "identity_platform" ]]; then
      "${PYTHON_BIN}" "${SCRIPT_DIR}/identity_setup.py" --apply
    fi
    build_images
    resume_alloydb
    run_migration
    deploy_toolbox
    ensure_bigquery_connection
    setup_analytics
    deploy_assistant
    deploy_lifecycle_automation
    deploy_privacy_job
    verify_candidate
    if [[ "${ENABLE_MONITORING}" == "true" ]]; then
      bash "${SCRIPT_DIR}/monitoring.sh" apply
    fi
    if production_release; then
      echo "[PENDING] Use runtime-probe and runtime-promote to release this candidate."
    else
      promote
    fi
    if [[ "${AUTO_SUSPEND_AFTER_DEPLOY}" == "true" ]]; then
      suspend_application
    fi
    ;;
  *)
    echo "Usage: $0 [preflight|provision|build|resume|suspend|cost-status|toolbox|migrate|analytics|assistant|lifecycle|privacy|privacy-erase|deploy|verify|promote|runtime-promote|rollback|full]" >&2
    exit 1
    ;;
esac
