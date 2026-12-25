#!/usr/bin/env bash
set -euo pipefail

# Strip credentials before even the directory and configuration helpers run.
export -n ASSISTANT_INVOKER_TOKEN SMOKE_ID_TOKEN STAGING_SMOKE_ID_TOKEN STAGING_ASSISTANT_INVOKER_TOKEN
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=setup/common.sh
source "${SCRIPT_DIR}/common.sh"

ACTION="${1:-}"
# Reject mistakes before any lookup or release side effect.
case "${ACTION}" in
  rollback|privacy-erase) [[ $# == 2 && -n "$2" ]] || exit 2 ;;
  runtime-promote) [[ $# == 4 && -d "$2" && "$3" =~ ^[1-9][0-9]*$ && "$4" =~ ^(5|25|100)$ ]] || exit 2 ;;
  suspend) [[ $# == 1 || ( $# == 2 && "$2" == first-install ) ]] || exit 2 ;;
  preflight|provision|build|resume|cost-status|toolbox|migrate|analytics|analytics-connection|assistant|bootstrap-assistant|lifecycle|privacy|deploy|verify|promote|full)
    [[ $# == 1 ]] || { echo "Unexpected deployment arguments." >&2; exit 2; }
    ;;
  *) echo "Specify a supported deployment action." >&2; exit 2 ;;
esac
# The end-user credential is only needed by the smoke subprocess. Do not
# propagate it to build helpers, registry clients, or deployment commands.
export -n SMOKE_ID_TOKEN ASSISTANT_INVOKER_TOKEN STAGING_SMOKE_ID_TOKEN STAGING_ASSISTANT_INVOKER_TOKEN
case "${ACTION}" in
  suspend) export CLOUD_OPERATION_TARGET="${2:-}" ;;
  rollback|privacy-erase) export CLOUD_OPERATION_TARGET="$2" ;;
  runtime-promote) export CLOUD_OPERATION_TARGET="$3/$4" ;;
  *) unset CLOUD_OPERATION_TARGET ;;
esac
if [[ "${ACTION}" != "suspend" && "${ACTION}" != "cost-status" ]]; then
  require_cloud_approval "${ACTION}"
else
  verify_operation "${ACTION}" || exit 1
fi
# A partial private deployment configuration must never fall through to the demo path.
is_private_release_profile() {
  [[ "${ENVIRONMENT,,}" =~ ^(production|staging)$ || "${COST_PROFILE,,}" =~ ^(production|staging)$ ]]
}

if [[ "${ACTION}" == "promote" ]] && is_private_release_profile; then
  if [[ "${ENVIRONMENT,,}" == staging || "${COST_PROFILE,,}" == staging ]]; then
    echo "Error: staging does not allow traffic promotion." >&2
  elif [[ "${APP_MODE}" == analytics_only ]]; then
    echo "Error: production promotion requires APP_MODE=full." >&2
  else
    echo "Error: use runtime-promote with an approved stage bundle in production." >&2
  fi
  exit 1
fi
if [[ "${ACTION}" =~ ^(full|verify|promote|runtime-promote)$ && "${AUTH_MODE}" == "identity_platform" &&
      -z "${SMOKE_ID_TOKEN:-}" ]]; then
  echo "Error: authenticated verification requires a fresh SMOKE_ID_TOKEN." >&2
  exit 1
fi
if [[ "${ACTION}" =~ ^(deploy|full)$ ]]; then
  [[ "${ANALYTICS_OPERATION:-}" == promote ]] || {
    echo "Deployment requires an approved analytics promotion." >&2
    exit 1
  }
  "${PYTHON_BIN}" "${SCRIPT_DIR}/bigquery_setup.py" --preflight-promotion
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

if [[ "${ACTION}" =~ ^(build|full|toolbox|migrate|assistant|bootstrap-assistant|lifecycle|privacy|deploy|verify|promote|runtime-promote)$ ]]; then
  BUILD_TAG="$(release_commit)"
else
  BUILD_TAG="not-required"
fi
image_names="$("${PYTHON_BIN}" -I -B -S "${REPO_ROOT}/pacetrellis/resource_names.py")"
read -r assistant_name toolbox_name migration_name dispatch_toolbox_name <<<"${image_names}"
[[ -n "${dispatch_toolbox_name}" ]] || exit 1
IMAGE_ROOT="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}"
ASSISTANT_IMAGE="${IMAGE_ROOT}/${assistant_name}:${BUILD_TAG}"
TOOLBOX_IMAGE="${IMAGE_ROOT}/${toolbox_name}:${BUILD_TAG}"
MIGRATION_IMAGE="${IMAGE_ROOT}/${migration_name}:${BUILD_TAG}"
DISPATCH_TOOLBOX_IMAGE="${IMAGE_ROOT}/${dispatch_toolbox_name}:${BUILD_TAG}"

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
  [[ -f "${RELEASE_FILE}" && ! -L "${RELEASE_FILE}" && -s "${RELEASE_FILE}" ]] || {
    echo "Error: release-manifest.txt from a successful build is required." >&2
    exit 1
  }
  # Treat the artifact as data. Resolve all four digests independently to
  # reject a different checkout, registry, or retagged image.
  pin_images
  release_manifest | cmp -s - "${RELEASE_FILE}" || {
    echo "Error: build manifest does not match HEAD and the registry digests." >&2
    exit 1
  }
}

build_images() {
  local repository_format
  if ! repository_format="$(gcloud artifacts repositories describe "${AR_REPO}" \
      --project="${PROJECT_ID}" --location="${REGION}" --format='value(format)')" ||
      [[ "${repository_format}" != DOCKER ]]; then
    echo "Cannot verify the Docker repository. Complete approved provisioning before the build." >&2
    return 1
  fi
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
  [[ ! -L "${RELEASE_FILE}" && ( ! -e "${RELEASE_FILE}" || -f "${RELEASE_FILE}" ) ]] || {
    echo "Error: unsafe release manifest destination." >&2
    return 1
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
    --concurrency="${TOOLBOX_CONCURRENCY}" --timeout="${TOOLBOX_TIMEOUT_SECONDS}s" \
    --cpu-throttling --labels="${RESOURCE_LABELS}" \
    --network="${VPC_NETWORK}" --subnet="${VPC_SUBNET}" \
    --vpc-egress=private-ranges-only \
    --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},ALLOYDB_REGION=${ALLOYDB_REGION},ALLOYDB_CLUSTER=${ALLOYDB_CLUSTER},ALLOYDB_INSTANCE=${ALLOYDB_INSTANCE},ALLOYDB_IP_TYPE=${ALLOYDB_IP_TYPE},ALLOYDB_DATABASE=${ALLOYDB_DATABASE},ALLOYDB_USER=${APP_DB_USER},EMBEDDING_MODEL=${EMBEDDING_MODEL},DEFAULT_PAGE_SIZE=${DEFAULT_PAGE_SIZE},DEFAULT_TIMEZONE=${DEFAULT_TIMEZONE}" \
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
    --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},APPROVED_JOB_SCOPE=${PROJECT_ID}/${MIGRATION_JOB_NAME}/migrate,ALLOYDB_INSTANCE_URI=${instance_uri},ALLOYDB_DATABASE=${ALLOYDB_DATABASE},ADMIN_DB_USER=${ADMIN_DB_USER},APP_DB_USER=${APP_DB_USER},ANALYTICS_DB_USER=${ANALYTICS_DB_USER},PRIVACY_DB_USER=${PRIVACY_DB_USER},CDC_DB_USER=${CDC_DB_USER},EMBEDDING_MODEL=${EMBEDDING_MODEL},EMBEDDING_DIMENSIONS=${EMBEDDING_DIMENSIONS},SEED_DEMO=${SEED_DEMO},TAXONOMY_VERSION=${TAXONOMY_VERSION},AUTH_MODE=${AUTH_MODE},IDENTITY_PLATFORM_PROJECT_ID=${IDENTITY_PLATFORM_PROJECT_ID},DEFAULT_TENANT_ID=${DEFAULT_TENANT_ID},DEMO_SUBJECT_ID=${DEMO_SUBJECT_ID},BOOTSTRAP_IDP_SUBJECT=${BOOTSTRAP_IDP_SUBJECT},ANALYTICS_QUERY_TIMEOUT_SECONDS=${ANALYTICS_QUERY_TIMEOUT_SECONDS},DATASTREAM_PUBLICATION=${DATASTREAM_PUBLICATION},DATASTREAM_REPLICATION_SLOT=${DATASTREAM_REPLICATION_SLOT},DATASTREAM_SOURCE_SCHEMA=${DATASTREAM_SOURCE_SCHEMA},DATASTREAM_SOURCE_TABLE=${DATASTREAM_SOURCE_TABLE}" \
    --set-secrets="ADMIN_DB_PASSWORD=${ADMIN_DB_SECRET}:${admin_version},APP_DB_PASSWORD=${APP_DB_SECRET}:${app_version},ANALYTICS_DB_PASSWORD=${ANALYTICS_DB_SECRET}:${analytics_version},PRIVACY_DB_PASSWORD=${PRIVACY_DB_SECRET}:${privacy_version},CDC_DB_PASSWORD=${CDC_DB_SECRET}:${cdc_version}" \
    --max-retries=0 --task-timeout="${MIGRATION_TIMEOUT_SECONDS}s"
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

remove_owned_jobs() {
  local scope="$1" job schedulers jobs=""
  export PROJECT_ID SCHEDULER_SA LIFECYCLE_SA
  local -a guard=("${PYTHON_BIN}" -I -B -S "${SCRIPT_DIR}/job_ownership.py")
  schedulers="$(gcloud scheduler jobs list --location="${REGION}" --project="${PROJECT_ID}" \
    --format=json | "${guard[@]}" scheduler "${scope}")" || return 1
  if [[ "${scope}" == lifecycle ]]; then
    jobs="$(gcloud run jobs list --region="${REGION}" --project="${PROJECT_ID}" \
      --format=json | "${guard[@]}" run lifecycle)" || return 1
  fi
  while IFS= read -r job; do
    [[ -n "${job}" ]] || continue
    gcloud scheduler jobs delete "${job}" --location="${REGION}" \
      --project="${PROJECT_ID}" --quiet || return 1
  done <<<"${schedulers}"
  while IFS= read -r job; do
    [[ -n "${job}" ]] || continue
    gcloud run jobs delete "${job}" --region="${REGION}" \
      --project="${PROJECT_ID}" --quiet || return 1
  done <<<"${jobs}"
}

deploy_lifecycle_automation() {
  local action job_name additional_instances=""
  if [[ "${ENABLE_SCHEDULED_LIFECYCLE}" != "true" ]]; then
    remove_owned_jobs lifecycle || return 1
    echo "[SKIP] Scheduled lifecycle automation is disabled in .env."
    return
  fi

  if [[ "${ENABLE_ALLOYDB_READ_POOL}" == "true" ]]; then
    additional_instances="${ALLOYDB_READ_POOL}"
  fi

  for action in resume suspend; do
    job_name="${LIFECYCLE_JOB_PREFIX}-${action}"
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
  ensure_scheduler_job "${LIFECYCLE_JOB_PREFIX}-resume" \
    "${LIFECYCLE_JOB_PREFIX}-resume" "${LIFECYCLE_RESUME_CRON}"
  ensure_scheduler_job "${LIFECYCLE_JOB_PREFIX}-suspend" \
    "${LIFECYCLE_JOB_PREFIX}-suspend" "${LIFECYCLE_SUSPEND_CRON}"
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
    remove_owned_jobs privacy || return 1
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

ensure_bigquery_connection() (
  # Create-only. A conflict must never update the old connection in place.
  local payload response password_file token resource connection_url
  [[ "${ANALYTICS_OPERATION:-}" == shadow &&
     "${ANALYTICS_CONNECTION_USER:-}" =~ ^reporting_[a-z0-9_]{1,53}$ &&
     "${ANALYTICS_CONNECTION_USER}" != "${ADMIN_DB_USER}" &&
     "${ANALYTICS_CONNECTION_USER}" != "${APP_DB_USER}" &&
     "${ANALYTICS_CONNECTION_USER}" != "${ANALYTICS_DB_USER}" &&
     "${ANALYTICS_CONNECTION_USER}" != "${PRIVACY_DB_USER}" &&
     "${ANALYTICS_CONNECTION_USER}" != "${CDC_DB_USER}" &&
     "${ANALYTICS_CONNECTION_USER}" != "${DISPATCH_DB_USER:-}" &&
     "${ANALYTICS_CONNECTION_SECRET:-}" =~ ^reporting-[A-Za-z0-9_-]{1,245}$ &&
     "${ANALYTICS_CONNECTION_SECRET}" != "${ADMIN_DB_SECRET}" &&
     "${ANALYTICS_CONNECTION_SECRET}" != "${APP_DB_SECRET}" &&
     "${ANALYTICS_CONNECTION_SECRET}" != "${ANALYTICS_DB_SECRET}" &&
     "${ANALYTICS_CONNECTION_SECRET}" != "${PRIVACY_DB_SECRET}" &&
     "${ANALYTICS_CONNECTION_SECRET}" != "${CDC_DB_SECRET}" &&
     "${ANALYTICS_CONNECTION_SECRET}" != "${DISPATCH_DB_SECRET:-}" &&
     "${ANALYTICS_CONNECTION_SECRET}" != "${PSEUDONYMIZATION_SECRET}" &&
     "${ANALYTICS_CONNECTION_SECRET}" != "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET:-}" &&
     "${ANALYTICS_CONNECTION_SECRET_VERSION:-}" =~ ^[1-9][0-9]*$ &&
     "${BIGQUERY_CONNECTION_ID}" =~ ^[A-Za-z0-9_]{1,100}$ ]] || exit 1
  umask 077
  payload="" response="" password_file=""
  trap 'rm -f -- "${payload}" "${response}" "${password_file}"' EXIT
  payload="$(mktemp)"
  response="$(mktemp)"
  password_file="$(mktemp)"
  chmod 600 "${payload}" "${response}" "${password_file}"
  gcloud secrets versions access \
    "${ANALYTICS_CONNECTION_SECRET_VERSION}" --secret="${ANALYTICS_CONNECTION_SECRET}" \
    --project="${PROJECT_ID}" --out-file="${password_file}" >/dev/null
  resource="//alloydb.googleapis.com/projects/${PROJECT_ID}/locations/${REGION}/clusters/${ALLOYDB_CLUSTER}/instances/${ANALYTICS_ALLOYDB_INSTANCE}"
  "${PYTHON_BIN}" - "${payload}" "${resource}" "${ALLOYDB_DATABASE}" \
      "${ANALYTICS_CONNECTION_USER}" "${password_file}" <<'PY'
import json, sys
path, resource, database, username, password_path = sys.argv[1:]
with open(password_path, encoding="utf-8") as secret_stream:
    password = secret_stream.read()
with open(path, "w", encoding="utf-8") as stream:
    json.dump({
        "friendlyName": "PaceTrellis AlloyDB live analytics",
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
  printf 'Authorization: Bearer %s\n' "${token}" | curl -fsS -X POST \
    "${connection_url}?connectionId=${BIGQUERY_CONNECTION_ID}" \
    -H @- -H 'Content-Type: application/json' --data-binary "@${payload}" >"${response}"
  unset token

  local connection_sa
  connection_sa="$("${PYTHON_BIN}" - "${response}" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
print(data.get("configuration", {}).get("authentication", {}).get("serviceAccount", ""))
PY
)"
  [[ "${connection_sa}" =~ ^[a-z0-9-]+@[a-z0-9.-]+\.gserviceaccount\.com$ ]] || {
    echo "Error: BigQuery connection response did not contain a service account." >&2
    exit 1
  }
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${connection_sa}" --role=roles/alloydb.client \
    --condition=None --quiet >/dev/null
)

assistant_revision() {
  gcloud run services describe "${ASSISTANT_SERVICE_NAME}" --region="${REGION}" \
    --project="${PROJECT_ID}" --format=json | \
    "${PYTHON_BIN}" -I -S "${SCRIPT_DIR}/shutdown.py" "$1" "${ASSISTANT_SERVICE_NAME}"
}

require_assistant_baseline() {
  # A first Cloud Run deployment receives traffic immediately. For private profiles
  # require an independently approved serving baseline before staging upgrades.
  local revision public
  revision="$(assistant_revision baseline)" || return 1
  public="$(gcloud run services get-iam-policy "${ASSISTANT_SERVICE_NAME}" \
    --project="${PROJECT_ID}" --region="${REGION}" --format=json | \
    "${PYTHON_BIN}" -I -S "${SCRIPT_DIR}/shutdown.py" iam)" || return 1
  if [[ -n "${public}" || "${ASSISTANT_BASELINE:-${revision}}" != "${revision}" ]]; then
    echo "Error: private assistant baseline is public or changed during deployment." >&2
    return 1
  fi
  ASSISTANT_BASELINE="${revision}"
}

bootstrap_assistant() {
  # A denied describe is ambiguous. Only a successful scoped inventory can prove absence.
  is_private_release_profile && [[ "${AUTH_MODE}" == identity_platform &&
      "${APP_MODE}" == full && "${ASSISTANT_MIN_INSTANCES}" == 0 ]] || return 1
  local -a scope=("--project=${PROJECT_ID}" "--region=${REGION}" --format=json)
  gcloud run services list "${scope[@]}" |
    "${PYTHON_BIN}" -I -B -S "${SCRIPT_DIR}/shutdown.py" bootstrap || return 1
  echo "[PENDING] Private bootstrap requires independent readback before use." >&2
  deploy_assistant
  local public revision candidate
  public="$(gcloud run services get-iam-policy "${ASSISTANT_SERVICE_NAME}" "${scope[@]}" |
    "${PYTHON_BIN}" "${SCRIPT_DIR}/shutdown.py" iam)" || return 1
  [[ -z "${public}" ]] || return 1
  gcloud run services describe "${ASSISTANT_SERVICE_NAME}" "${scope[@]}" |
    "${PYTHON_BIN}" "${SCRIPT_DIR}/shutdown.py" revisions "${ASSISTANT_SERVICE_NAME}" >/dev/null || return 1
  revision="$(assistant_revision baseline)" || return 1
  candidate="$(candidate_target)" || return 1
  [[ "${candidate%% *}" == "${revision}" ]] || return 1
  echo "[PRIVATE] Reconcile the initial revision, smoke and baseline before upgrades."
}

deploy_assistant() {
  local toolbox_url pseudonymization_version
  local web_key_version web_key_secret=""
  local -a traffic_args=(--tag=candidate)
  local budget_env="" key value
  case "${ENABLE_CONTEXT_EMBEDDINGS-false}" in
    true|false) budget_env=",ENABLE_CONTEXT_EMBEDDINGS=${ENABLE_CONTEXT_EMBEDDINGS-false}" ;;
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
    --region="${REGION}" --project="${PROJECT_ID}" --format='value(status.url)')" || return 1
  [[ "${toolbox_url}" == https://* ]] || {
    echo "Error: deployed Toolbox URL is invalid." >&2
    exit 1
  }
  pseudonymization_version="$(secret_version "${PSEUDONYMIZATION_SECRET}")"
  [[ "${pseudonymization_version}" =~ ^[0-9]+$ ]] || {
    echo "Error: no numeric pseudonymization secret version is available." >&2
    exit 1
  }
  if is_private_release_profile && [[ "${AUTH_MODE}" == "identity_platform" && "${APP_MODE}" == "full" &&
        -z "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET:-}" ]]; then
    echo "Error: staging and production full mode require IDENTITY_PLATFORM_WEB_API_KEY_SECRET." >&2
    return 1
  fi
  if [[ -n "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET:-}" ]]; then
    [[ "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET}" =~ ^[A-Za-z0-9_-]{1,255}$ ]] || return 1
    web_key_version="$(secret_version "${IDENTITY_PLATFORM_WEB_API_KEY_SECRET}")"
    [[ "${web_key_version}" =~ ^[0-9]+$ ]] || return 1
    web_key_secret=",IDENTITY_PLATFORM_WEB_API_KEY=${IDENTITY_PLATFORM_WEB_API_KEY_SECRET}:${web_key_version}"
  fi

  if [[ "${ACTION:-}" == bootstrap-assistant ]]; then
    traffic_args+=(--no-allow-unauthenticated --invoker-iam-check --quiet)
  elif is_private_release_profile; then
    # Repeat after any migration and shared-service changes, before staging the assistant.
    require_assistant_baseline || return 1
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
    --concurrency="${ASSISTANT_CONCURRENCY}" --timeout="${ASSISTANT_TIMEOUT_SECONDS}s" \
    --cpu-throttling --labels="${RESOURCE_LABELS}" \
    "${traffic_args[@]}" \
    --set-env-vars="APP_MODE=${APP_MODE},GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${VERTEX_LOCATION},REGION=${REGION},GOOGLE_GENAI_USE_VERTEXAI=${GOOGLE_GENAI_USE_VERTEXAI},MODEL=${MODEL},EMBEDDING_MODEL=${EMBEDDING_MODEL},TOOLBOX_URL=${toolbox_url},TOOLBOX_AUDIENCE=${toolbox_url},ENVIRONMENT=${ENVIRONMENT},COST_PROFILE=${COST_PROFILE},BIGQUERY_DATASET=${BIGQUERY_DATASET},BIGQUERY_ANALYTICS_PROCEDURE=${BIGQUERY_ANALYTICS_PROCEDURE},ANALYTICS_BACKEND=${ANALYTICS_BACKEND},BIGQUERY_NATIVE_TVF=${BIGQUERY_NATIVE_TVF},ANALYTICS_RETRY_ATTEMPTS=${ANALYTICS_RETRY_ATTEMPTS},ANALYTICS_RETRY_BASE_SECONDS=${ANALYTICS_RETRY_BASE_SECONDS},ANALYTICS_RETRY_MAX_SECONDS=${ANALYTICS_RETRY_MAX_SECONDS},PRIVACY_RETENTION_DAYS=${PRIVACY_RETENTION_DAYS},ROUTER_MAX_OUTPUT_TOKENS=${ROUTER_MAX_OUTPUT_TOKENS},ROUTER_THINKING_BUDGET=${ROUTER_THINKING_BUDGET},SPECIALIST_MAX_OUTPUT_TOKENS=${SPECIALIST_MAX_OUTPUT_TOKENS},SPECIALIST_THINKING_BUDGET=${SPECIALIST_THINKING_BUDGET},ANALYTICS_MAX_OUTPUT_TOKENS=${ANALYTICS_MAX_OUTPUT_TOKENS},ANALYTICS_THINKING_BUDGET=${ANALYTICS_THINKING_BUDGET},ANALYTICS_MAX_RANGE_DAYS=${ANALYTICS_MAX_RANGE_DAYS},ANALYTICS_QUERY_TIMEOUT_SECONDS=${ANALYTICS_QUERY_TIMEOUT_SECONDS},ANALYTICS_MAX_BYTES_BILLED=${ANALYTICS_MAX_BYTES_BILLED},AGENT_CONTEXT_MAX_EVENTS=${AGENT_CONTEXT_MAX_EVENTS}${budget_env},MODEL_TEMPERATURE=${MODEL_TEMPERATURE},DEFAULT_TIMEZONE=${DEFAULT_TIMEZONE},DEFAULT_PAGE_SIZE=${DEFAULT_PAGE_SIZE},LOG_LEVEL=${LOG_LEVEL},ENABLE_STRUCTURED_LOGGING=${ENABLE_STRUCTURED_LOGGING},ENABLE_REQUEST_LOGGING=${ENABLE_REQUEST_LOGGING},REQUEST_ID_HEADER=${REQUEST_ID_HEADER},AUTH_MODE=${AUTH_MODE},IDENTITY_PLATFORM_PROJECT_ID=${IDENTITY_PLATFORM_PROJECT_ID},IDENTITY_PLATFORM_TENANT_ID=${IDENTITY_PLATFORM_TENANT_ID:-},IDENTITY_TENANT_CLAIM=${IDENTITY_TENANT_CLAIM},IDENTITY_ROLE_CLAIM=${IDENTITY_ROLE_CLAIM},DEFAULT_TENANT_ID=${DEFAULT_TENANT_ID},DEMO_SUBJECT_ID=${DEMO_SUBJECT_ID},AUTH_CLOCK_SKEW_SECONDS=${AUTH_CLOCK_SKEW_SECONDS}" \
    --set-secrets="PSEUDONYMIZATION_KEY=${PSEUDONYMIZATION_SECRET}:${pseudonymization_version}${web_key_secret}" || return 1
  if is_private_release_profile && [[ "${ACTION:-}" != bootstrap-assistant ]]; then
    require_assistant_baseline || return 1
  fi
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
      --format='value(state)')"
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

shutdown_filter() {
  "${PYTHON_BIN}" -I -S "${SCRIPT_DIR}/shutdown.py" "$@"
}

shutdown_instances() {
  gcloud alloydb instances list --cluster="${ALLOYDB_CLUSTER}" --region="${REGION}" \
    --project="${PROJECT_ID}" --format=json | shutdown_filter instances "$@"
}

suspend_alloydb() {
  local actions instance operation
  actions="$(shutdown_instances)"
  while read -r instance operation; do
    if [[ "${operation}" == update ]]; then
      gcloud alloydb instances update "${instance}" \
        --cluster="${ALLOYDB_CLUSTER}" --region="${REGION}" \
        --project="${PROJECT_ID}" --activation-policy=NEVER --quiet
    fi
    if [[ "${operation}" != ok ]]; then
      wait_for_alloydb_state "${instance}" STOPPED
    fi
  done <<<"${actions}"
  shutdown_instances verify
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

shutdown_public_members() {
  gcloud run services get-iam-policy "$1" --region="${REGION}" \
    --project="${PROJECT_ID}" --format=json | shutdown_filter iam
}

remove_assistant_public_access() {
  local service member members
  for service in "${ASSISTANT_SERVICE_NAME}" "$@"; do
    members="$(shutdown_public_members "${service}")"
    while read -r member; do
      [[ -n "${member}" ]] || continue
      gcloud run services remove-iam-policy-binding "${service}" \
        --region="${REGION}" --project="${PROJECT_ID}" --member="${member}" \
        --role=roles/run.invoker --quiet >/dev/null
    done <<<"${members}"
  done
}

shutdown_service() {
  local service="$1" desired="$2" flags
  local -a updates=()
  [[ "${desired}" == 0 ]] || return 1
  flags="$(gcloud run services describe "${service}" --region="${REGION}" \
    --project="${PROJECT_ID}" --format=json | shutdown_filter service "${service}")"
  if [[ -n "${flags}" ]]; then
    mapfile -t updates <<<"${flags}"
    gcloud run services update "${service}" --region="${REGION}" \
      --project="${PROJECT_ID}" "${updates[@]}" --quiet >/dev/null
  fi
}

verify_shutdown_services() {
  local service members revisions revision
  local -a worker_revisions=()
  for service in "$@"; do
    members="$(shutdown_public_members "${service}")"
    [[ -z "${members}" ]] || { echo "Public invocation remains on ${service}." >&2; exit 1; }
    revisions="$(gcloud run services describe "${service}" --region="${REGION}" \
      --project="${PROJECT_ID}" --format=json | shutdown_filter revisions "${service}")"
    while read -r revision; do
      gcloud run revisions describe "${revision}" --region="${REGION}" \
        --project="${PROJECT_ID}" --format=json | shutdown_filter revision "${service}" "${revision}"
      if [[ "${service}" == "${WORKER_SERVICE_NAME:-}" ]]; then
        worker_revisions+=("${revision}")
      fi
    done <<<"${revisions}"
  done
  if [[ -n "${WORKER_SERVICE_NAME:-}" ]]; then
    if [[ "${dispatch_paused_now}" == true ]]; then
      echo "Dispatch just paused. Drain work and supply fresh evidence before retrying." >&2
      exit 1
    fi
    shutdown_filter drain "${worker_revisions[@]}"
  fi
}

restore_assistant_public_access() {
  gcloud run services add-iam-policy-binding "${ASSISTANT_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" --member=allUsers \
    --role=roles/run.invoker --quiet >/dev/null
}

active_schedulers() {
  gcloud scheduler jobs list --location="${REGION}" --project="${PROJECT_ID}" \
    --format=json | shutdown_filter scheduler "$@"
}

set_schedulers_state() {
  local action="$1" scheduler_job active
  shift
  if [[ "${action}" == pause ]]; then
    active="$(active_schedulers "$@")"
    while read -r scheduler_job; do
      [[ -n "${scheduler_job}" ]] || continue
      gcloud scheduler jobs pause "${scheduler_job}" --location="${REGION}" \
        --project="${PROJECT_ID}" --quiet >/dev/null
      if [[ "${scheduler_job}" == "${DISPATCH_SCHEDULER_NAME:-}" ]]; then
        dispatch_paused_now=true
      fi
    done <<<"${active}"
    return 0
  fi
  for scheduler_job in "$@"; do
    if gcloud scheduler jobs describe "${scheduler_job}" --location="${REGION}" \
        --project="${PROJECT_ID}" >/dev/null 2>&1; then
      gcloud scheduler jobs "${action}" "${scheduler_job}" --location="${REGION}" \
        --project="${PROJECT_ID}" --quiet >/dev/null
    fi
  done
}

active_dispatch_queue() {
  gcloud tasks queues list --location="${REGION}" --project="${PROJECT_ID}" \
    --format=json | shutdown_filter queue "${DISPATCH_QUEUE}"
}

hosted_uptime_checks() {
  gcloud monitoring uptime list-configs --project="${PROJECT_ID}" \
    --format=json | shutdown_filter uptime "$1"
}

remove_hosted_uptime_check() {
  local host="$1" uptime
  uptime="$(hosted_uptime_checks "${host}")"
  if [[ -n "${uptime}" ]]; then
    gcloud monitoring uptime delete "${uptime}" --project="${PROJECT_ID}" --quiet >/dev/null
  fi
}

# An interrupted first installation may have only a database and a private
# Toolbox. Offer no general exception to the normal service and drain checks.
first_install_inventory() {
  # Command substitution normally clears errexit in Bash.
  set -eo pipefail
  local toolbox
  toolbox="$(gcloud run services list --region="${REGION}" --project="${PROJECT_ID}" \
    --format=json | shutdown_filter inventory)" || return 1
  if [[ -n "${toolbox}" ]]; then
    verify_shutdown_services "${toolbox}" >&2
  fi
  gcloud scheduler jobs list --location="${REGION}" --project="${PROJECT_ID}" \
    --format=json | shutdown_filter scheduler
  gcloud run jobs executions list --region="${REGION}" --project="${PROJECT_ID}" \
    --format=json | shutdown_filter executions
  gcloud monitoring uptime list-configs --project="${PROJECT_ID}" \
    --format=json | shutdown_filter no-uptime
  gcloud alloydb clusters list --project="${PROJECT_ID}" --region="${ALLOYDB_REGION}" \
    --format=json | shutdown_filter clusters
  printf '%s' "${toolbox}"
}

suspend_application() {
  local confirmation active assistant_host dispatch_paused_now=false
  local -a schedulers=("${LIFECYCLE_JOB_PREFIX}-resume" "${LIFECYCLE_JOB_PREFIX}-suspend"
    "${PRIVACY_JOB_NAME}-retention")
  local -a dispatch_services=()
  if is_private_release_profile && [[ "${ACTION:-}" == full && "${AUTO_SUSPEND_AFTER_DEPLOY:-}" == true ]]; then
    require_cloud_approval full
  elif is_private_release_profile; then
    read -r -p "Type ${PROJECT_ID} to suspend the ${ENVIRONMENT} application: " confirmation
    [[ "${confirmation}" == "${PROJECT_ID}" ]] || { echo "Suspension cancelled." >&2; exit 1; }
  fi
  if [[ "${ACTION:-}" == suspend && "${CLOUD_OPERATION_TARGET:-}" == first-install ]]; then
    local before after
    before="$(first_install_inventory)"
    suspend_alloydb
    after="$(first_install_inventory)"
    [[ "${before}" == "${after}" ]] || { echo "First installation inventory changed." >&2; exit 1; }
    echo "[OK] First installation database STOPPED/NEVER. Full suspension remains unverified."
    echo "[INFO] Review retained resources, billing and residual charges separately."
    return
  fi
  assistant_host="$(gcloud run services list --region="${REGION}" --project="${PROJECT_ID}" \
    --format=json | shutdown_filter inventory)"
  # Refuse ambiguous ownership before writes, then recheck immediately before deletion.
  hosted_uptime_checks "${assistant_host}" >/dev/null
  if [[ -n "${WORKER_SERVICE_NAME:-}" ]]; then
    schedulers+=("${DISPATCH_SCHEDULER_NAME}")
    dispatch_services=("${WORKER_SERVICE_NAME}" "${TOOLBOX_SERVICE_NAME}-dispatch")
  fi
  set_schedulers_state pause "${schedulers[@]}"
  if [[ -n "${WORKER_SERVICE_NAME:-}" ]]; then
    active="$(active_dispatch_queue)"
    if [[ -n "${active}" ]]; then
      gcloud tasks queues pause "${DISPATCH_QUEUE}" --location="${REGION}" \
        --project="${PROJECT_ID}" --quiet >/dev/null
      dispatch_paused_now=true
    fi
  fi
  remove_assistant_public_access "${TOOLBOX_SERVICE_NAME}" "${dispatch_services[@]}"
  remove_hosted_uptime_check "${assistant_host}"
  shutdown_service "${ASSISTANT_SERVICE_NAME}" 0
  shutdown_service "${TOOLBOX_SERVICE_NAME}" 0
  if [[ -n "${WORKER_SERVICE_NAME:-}" ]]; then
    shutdown_service "${WORKER_SERVICE_NAME}" 0
    shutdown_service "${TOOLBOX_SERVICE_NAME}-dispatch" 0
  fi
  # Read every postcondition back. A successful update is not proof of quiescence.
  active="$(hosted_uptime_checks "${assistant_host}")"
  [[ -z "${active}" ]] || { echo "Hosted uptime check remains." >&2; exit 1; }
  verify_shutdown_services "${ASSISTANT_SERVICE_NAME}" "${TOOLBOX_SERVICE_NAME}" "${dispatch_services[@]}"
  gcloud run jobs executions list --region="${REGION}" --project="${PROJECT_ID}" \
    --format=json | shutdown_filter executions
  active="$(active_schedulers "${schedulers[@]}")"
  [[ -z "${active}" ]] || { echo "Scheduler pause not verified." >&2; exit 1; }
  if [[ -n "${WORKER_SERVICE_NAME:-}" ]]; then
    active="$(active_dispatch_queue)"
    [[ -z "${active}" ]] || { echo "Queue pause not verified." >&2; exit 1; }
  fi
  gcloud alloydb clusters list --project="${PROJECT_ID}" --region="${ALLOYDB_REGION}" \
    --format=json | shutdown_filter clusters
  suspend_alloydb
  echo "[OK] Checked service IAM, zero minima, paused triggers and STOPPED/NEVER database instances."
  echo "[INFO] Retained databases, backups, images, logs, and secrets may still incur storage charges."
}

resume_application() {
  resume_alloydb
  set_service_min_instances \
    "${TOOLBOX_SERVICE_NAME}" "${TOOLBOX_MIN_INSTANCES}" "${TOOLBOX_MAX_INSTANCES}"
  set_service_min_instances \
    "${ASSISTANT_SERVICE_NAME}" "${ASSISTANT_MIN_INSTANCES}" "${ASSISTANT_MAX_INSTANCES}"
  if ! is_private_release_profile; then
    restore_assistant_public_access
  fi
  if [[ "${ENABLE_SCHEDULED_LIFECYCLE}" == "true" ]]; then
    set_schedulers_state resume "${LIFECYCLE_JOB_PREFIX}-resume" \
      "${LIFECYCLE_JOB_PREFIX}-suspend"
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

  local health_status readiness_file assistant_invoker_token=""
  if is_private_release_profile; then
    local canonical
    unauth_status="$(curl -sS -o /dev/null -w '%{http_code}' "${assistant_url}/health" || true)"
    [[ "${unauth_status}" == "401" || "${unauth_status}" == "403" ]] || {
      echo "Error: private candidate did not deny anonymous access." >&2
      return 1
    }
    canonical="$(gcloud run services describe "${ASSISTANT_SERVICE_NAME}" \
      --region="${REGION}" --project="${PROJECT_ID}" --format='value(status.url)')"
    [[ "${canonical}" =~ ^https://[a-z0-9.-]+\.run\.app$ &&
       "${canonical}" != *---* && "${assistant_url}" == https://candidate---* &&
       "${canonical}" != "${assistant_url}" ]] || {
      echo "Error: expected a canonical service audience and a separate candidate URL." >&2
      return 1
    }
    assistant_invoker_token="$(gcloud auth print-identity-token \
      --audiences="${canonical}")"
    [[ -n "${assistant_invoker_token}" && ! "${assistant_invoker_token}" =~ [[:space:]] ]] || {
      unset assistant_invoker_token
      echo "Error: failed to acquire private candidate invoker token." >&2
      exit 1
    }
    health_status="$(printf 'X-Serverless-Authorization: Bearer %s\n' "${assistant_invoker_token}" | \
      curl -sS -o /dev/null -w '%{http_code}' -H @- "${assistant_url}/healthz")"
    if [[ "${health_status}" == "404" ]]; then
      # Google Front End reserves exact /healthz on run.app services.
      printf 'X-Serverless-Authorization: Bearer %s\n' "${assistant_invoker_token}" | \
        curl -fsS -H @- "${assistant_url}/health" >/dev/null
    elif [[ "${health_status}" != "200" ]]; then
      unset assistant_invoker_token
      echo "Error: candidate liveness failed with HTTP ${health_status}." >&2
      exit 1
    fi
    readiness_file="$(mktemp)"
    trap 'rm -f "${readiness_file}"' RETURN
    printf 'X-Serverless-Authorization: Bearer %s\n' "${assistant_invoker_token}" | \
      curl -fsS -H @- "${assistant_url}/readyz" >"${readiness_file}"
  else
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
  fi
  "${PYTHON_BIN}" - "${readiness_file}" "${APP_MODE}" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
expected = (
    ["analytics_agent"]
    if sys.argv[2] == "analytics_only"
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
  SMOKE_ID_TOKEN="${SMOKE_ID_TOKEN:-}" ASSISTANT_INVOKER_TOKEN="${assistant_invoker_token}" \
    "${PYTHON_BIN}" "${SCRIPT_DIR}/smoke_test.py" \
    --project="${PROJECT_ID}" --region="${REGION}" \
    --toolbox-url="${toolbox_url}" --service-account="${ASSISTANT_SA}" \
    "${assistant_smoke_arg[@]}" --dataset="${BIGQUERY_DATASET}" \
    --connection="${BIGQUERY_CONNECTION_ID}" \
    --timezone="${DEFAULT_TIMEZONE}" --auth-mode="${AUTH_MODE}" \
    --identity-project="${IDENTITY_PLATFORM_PROJECT_ID}" \
    --bootstrap-subject="${BOOTSTRAP_IDP_SUBJECT}" \
    --tenant-id="${DEFAULT_TENANT_ID}" \
    --demo-subject-id="${DEMO_SUBJECT_ID}"
  unset assistant_invoker_token
  [[ "$(candidate_target)" == "${target}" ]] || {
    echo "Error: candidate changed during verification." >&2
    exit 1
  }
  VERIFIED_REVISION="${revision}"
  echo "[OK] Candidate verified: ${revision}"
}

promote() {
  local target
  if is_private_release_profile; then
    echo "Error: Direct promotion is disabled in staging. Production requires evidence for an approved stage." >&2
    return 1
  fi
  target="$(candidate_target)" || return 1
  [[ -n "${VERIFIED_REVISION}" && "${target%% *}" == "${VERIFIED_REVISION}" ]] || {
    echo "Error: candidate does not match the verified revision." >&2
    return 1
  }
  gcloud run services update-traffic "${ASSISTANT_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" --to-revisions="${VERIFIED_REVISION}=100"
  gcloud run services describe "${ASSISTANT_SERVICE_NAME}" --region="${REGION}" \
    --project="${PROJECT_ID}" --format='value(status.url)'
}

stage_baseline() {
  PYTHONPATH="${REPO_ROOT}" "${PYTHON_BIN}" -P -m setup.rollout_stage_gate "$@"
}

runtime_promote() {
  local target revision baseline checked traffic
  [[ "${AUTH_MODE}" == "identity_platform" && "${APP_MODE}" == "full" &&
     "${ENVIRONMENT}" == "production" && "${COST_PROFILE}" == "production" &&
     -n "${SMOKE_ID_TOKEN:-}" && $# == 3 && -d "$1" &&
     "$2" =~ ^[1-9][0-9]*$ && "$3" =~ ^(5|25|100)$ ]] || {
    echo "Error: authenticated production stage, evidence bundle and build run required." >&2
    return 1
  }
  target="$(candidate_target)" || return 1
  revision="${target%% *}"
  local -a gate=(--bundle "$1" --run-id "$2" --percent "$3"
    --commit "${BUILD_TAG}" --revision "${revision}")
  baseline="$(stage_baseline "${gate[@]}")" || return 1
  [[ "${baseline}" == "${ASSISTANT_SERVICE_NAME}-"* &&
     "${baseline}" =~ ^[a-z][a-z0-9-]{0,61}[a-z0-9]$ &&
     "${baseline}" != "${revision}" ]] || return 1
  verify_candidate
  [[ "${VERIFIED_REVISION}" == "${revision}" ]] || return 1
  checked="$(stage_baseline "${gate[@]}")" || return 1
  [[ "${checked}" == "${baseline}" ]] || return 1
  traffic="${revision}=$3"
  if [[ "$3" != 100 ]]; then traffic+=",${baseline}=$((100 - $3))"; fi
  gcloud run services update-traffic "${ASSISTANT_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" --update-tags="rollback=${baseline}" \
    --to-revisions="${traffic}" || return 1
  checked="$(stage_baseline "${gate[@]}" --post)" || {
    echo "Stage outcome uncertain. Inspect traffic before any retry or rollback." >&2
    return 1
  }
  [[ "${checked}" == "${baseline}" ]] || return 1
  echo "[OK] Verified assistant stage $3%."
}

rollback() {
  local revision="${1:-}"
  [[ "${revision}" == "${ASSISTANT_SERVICE_NAME}-"* &&
     "${revision}" =~ ^[a-z][a-z0-9-]{0,61}[a-z0-9]$ ]] || {
    echo "Usage: $0 rollback REVISION" >&2
    exit 1
  }
  if is_private_release_profile && [[ "$(assistant_revision rollback)" != "${revision}" ]]; then
    echo "Error: private rollback must match the prior tagged baseline." >&2
    return 1
  fi
  gcloud run services update-traffic "${ASSISTANT_SERVICE_NAME}" \
    --region="${REGION}" --project="${PROJECT_ID}" \
    --to-revisions="${revision}=100" || return 1
  if is_private_release_profile && [[ "$(assistant_revision rolled-back)" != "${revision}" ]]; then
    echo "Rollback outcome uncertain. Reconcile the serving revision and traffic." >&2
    return 1
  fi
}

if [[ "${ACTION}" == "suspend" || "${ACTION}" == "cost-status" ]]; then
  preflight_project_access
else
  preflight
fi
if [[ "${ACTION}" =~ ^(toolbox|migrate|assistant|bootstrap-assistant|lifecycle|privacy|deploy|verify|promote|runtime-promote)$ ]]; then
  verify_release
fi
if [[ "${ACTION}" =~ ^(assistant|deploy|full)$ ]] && is_private_release_profile; then
  require_assistant_baseline
fi
deploy_application() {
  resume_alloydb
  run_migration
  deploy_toolbox
  setup_analytics
  deploy_assistant
  deploy_lifecycle_automation
  deploy_privacy_job
}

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
  bootstrap-assistant) bootstrap_assistant ;;
  analytics-connection) ensure_bigquery_connection ;;
  analytics) setup_analytics ;;
  deploy)
    deploy_application
    ;;
  verify) verify_candidate ;;
  promote) verify_candidate; promote ;;
  runtime-promote) runtime_promote "${@:2}" ;;
  rollback) rollback "${2:-}" ;;
  full)
    if requires_existing_uptime "${ACTION}"; then
      (cd "${REPO_ROOT}" && "${PYTHON_BIN}" -m setup.monitoring_apply --check-auto-suspend)
    fi
    bash "${SCRIPT_DIR}/provision.sh"
    if [[ "${AUTH_MODE}" == "identity_platform" ]]; then
      "${PYTHON_BIN}" "${SCRIPT_DIR}/identity_setup.py" --apply
    fi
    build_images
    deploy_application
    verify_candidate
    if [[ "${ENABLE_MONITORING}" == "true" ]]; then
      bash "${SCRIPT_DIR}/monitoring.sh" apply
    fi
    if is_private_release_profile; then
      if [[ "${ENVIRONMENT}" == staging ]]; then
        echo "[PENDING] Use staging-probe for approved reads. Staging cannot promote."
      elif [[ "${APP_MODE}" == analytics_only ]]; then
        echo "[PENDING] Production promotion requires APP_MODE=full. The active release is unchanged."
      else
        echo "[PENDING] Use runtime-probe and runtime-promote to release this candidate."
      fi
    else
      promote
    fi
    if [[ "${AUTO_SUSPEND_AFTER_DEPLOY}" == "true" ]]; then
      suspend_application
    fi
    ;;
  *)
    echo "Usage: $0 [preflight|provision|build|resume|suspend|cost-status|toolbox|migrate|analytics|analytics-connection|assistant|bootstrap-assistant|lifecycle|privacy|privacy-erase|deploy|verify|promote|runtime-promote|rollback|full]" >&2
    exit 1
    ;;
esac
