#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INVENTORY_TOOL="${SCRIPT_DIR}/../setup/teardown_inventory.py"
# shellcheck source=setup/common.sh
source "${SCRIPT_DIR}/../setup/common.sh"
[[ $# == 0 ]] || { echo "Unexpected cleanup arguments." >&2; exit 2; }
require_cloud_approval cleanup
preflight

umask 077
state="$(mktemp -d)"
ERR_FILE="${state}/result"
LIST_FILE="${state}/listing"
cleanup_temp() {
  rm -f -- "${state}"/*
  rmdir -- "${state}"
}
trap cleanup_temp EXIT

FAILURES=()

record_failure() {
  FAILURES+=("$1")
  echo "[FAIL] $1" >&2
}

is_not_found() {
  # A permission denial can end with "or it does not exist". Never treat
  # ambiguous prose, a warning alongside a 404, or another CLI's output as proof.
  local message target command token
  message="$(<"${ERR_FILE}")"
  message="${message%$'\r'}"
  [[ -n "${message}" && "${message}" != *$'\n'* && "${message}" != *$'\r'* ]] || return 1
  local uncertain='denied|forbidden|unauth|permission|access error|disabled|or it|timeout|unavailable|not authorized'
  if [[ "${message,,}" =~ ${uncertain} ]]; then
    return 1
  fi
  if [[ "$1" == "${BQ_BIN}" ]]; then
    target="Dataset ${PROJECT_ID}:${BIGQUERY_DATASET}"
    if [[ " $* " == *" --connection "* ]]; then
      target="Connection ${PROJECT_ID}.${REGION}.${BIGQUERY_CONNECTION_ID}"
    fi
    [[ "${message}" == "BigQuery error in $2 operation: Not found: ${target}" ]]
  elif [[ "$1" == gcloud ]]; then
    # If the diagnostic identifies a subcommand, it must be this one.
    command=gcloud
    for token in "${@:2}"; do
      command+=".${token}"
      case "${token}" in describe|delete|destroy|update|remove-iam-policy-binding) break ;; esac
    done
    message="${message#"ERROR: "}"
    message="${message#"(${command}) "}"
    [[ "${message}" == NOT_FOUND || "${message}" == "NOT_FOUND: "* ]]
  else
    return 1
  fi
}

run_delete() {
  local label="$1" message
  shift
  : >"${ERR_FILE}"
  if "$@" >"${ERR_FILE}" 2>&1; then
    message="$(<"${ERR_FILE}")"
    if [[ "${message,,}" =~ error:|permission_denied|permission\ denied|forbidden|unauthenticated ]]; then
      record_failure "${label}:delete_failed"
    fi
    return 0
  fi
  if is_not_found "$@"; then
    echo "[ABSENT] ${label}"
    return 0
  fi
  record_failure "${label}:delete_failed"
  return 0
}

run_list() {
  local label="$1"
  shift
  : >"${ERR_FILE}"
  : >"${LIST_FILE}"
  if "$@" >"${LIST_FILE}" 2>"${ERR_FILE}" && [[ ! -s "${ERR_FILE}" ]]; then
    return 0
  fi
  : >"${LIST_FILE}"
  record_failure "${label}:list_failed"
  return 1
}

verify_absent() {
  local label="$1"
  shift
  : >"${ERR_FILE}"
  if "$@" >"${ERR_FILE}" 2>&1; then
    record_failure "${label}:still_present"
    return 0
  fi
  if is_not_found "$@"; then
    echo "[VERIFIED_ABSENT] ${label}"
    return 0
  fi
  record_failure "${label}:readback_failed"
  return 0
}

inventory() {
  "${PYTHON_BIN}" -I -S -B "${INVENTORY_TOOL}" "$@" 2>"${ERR_FILE}"
}

inspect_managed() {
  local snapshot="$1" kind="$2" label="$3"
  shift 3
  run_list "${label}" "$@" --format=json || return 1
  if ! inventory "${kind}" <"${LIST_FILE}" >"${state}/${snapshot}-${label}"; then
    record_failure "${label}:invalid_inventory"
    return 1
  fi
  if [[ "${snapshot}" == after && -s "${state}/${snapshot}-${label}" ]]; then
    record_failure "${label}:still_present"
    return 1
  fi
  return 0
}

check_dynamic_inventory() {
  local snapshot="$1" key failed=0
  inspect_managed "${snapshot}" budget billing-budgets \
    gcloud billing budgets list --billing-account="${billing_account}" || failed=1
  inspect_managed "${snapshot}" policies monitoring-policies \
    gcloud monitoring policies list --project="${PROJECT_ID}" || failed=1
  inspect_managed "${snapshot}" uptime monitoring-uptime \
    gcloud monitoring uptime list-configs --project="${PROJECT_ID}" || failed=1
  inspect_managed "${snapshot}" iam iam \
    gcloud projects get-iam-policy "${PROJECT_ID}" || failed=1
  inspect_managed "${snapshot}" sink sink \
    gcloud logging sinks describe _Default --project="${PROJECT_ID}" || failed=1
  if [[ -n "${WORKER_SERVICE}" ]]; then
    inspect_managed "${snapshot}" dashboards monitoring-dashboards \
      gcloud monitoring dashboards list --project="${PROJECT_ID}" || failed=1
  fi
  if [[ "${ENABLE_CMEK}" == true ]]; then
    for key in "${KMS_ALLOYDB_KEY}" "${KMS_BIGQUERY_KEY}" "${KMS_SECRET_KEY}"; do
      inspect_managed "${snapshot}" "kms:${key}" "kms-${key}" \
        gcloud kms keys versions list --key="${key}" --keyring="${KMS_KEYRING}" \
        --location="${REGION}" --project="${PROJECT_ID}" || failed=1
    done
  fi
  return "${failed}"
}

verify_list() {
  local kind="$1"
  shift
  if run_list "${kind}" "$@" --format=json; then
    if ! inventory "${kind}" <"${LIST_FILE}"; then
      record_failure "${kind}:readback_failed"
    fi
  fi
}

WORKER_SERVICE="${WORKER_SERVICE_NAME:-}"
DISPATCH_SCHEDULER="${DISPATCH_SCHEDULER_NAME:-}"
DISPATCH_QUEUE_NAME="${DISPATCH_QUEUE:-}"
DISPATCH_TOOLBOX=""
if [[ -n "${WORKER_SERVICE}" ]]; then
  DISPATCH_TOOLBOX="${TOOLBOX_SERVICE_NAME}-dispatch"
fi

cat <<EOF
WARNING: Full project teardown only. Never use teardown_platform.sh for temporary-resource cleanup.
This will delete the Productivity Intelligence Platform resources from:
  Project: ${PROJECT_ID}
  Region:  ${REGION}
  Cloud Run services: ${ASSISTANT_SERVICE_NAME}, ${TOOLBOX_SERVICE_NAME}${WORKER_SERVICE:+, ${WORKER_SERVICE}, ${DISPATCH_TOOLBOX}}
  Cloud Run jobs: ${MIGRATION_JOB_NAME}, ${LIFECYCLE_JOB_NAME}-resume, ${LIFECYCLE_JOB_NAME}-suspend, ${PRIVACY_JOB_NAME}
  Scheduler/queue: ${LIFECYCLE_JOB_NAME}-resume, ${LIFECYCLE_JOB_NAME}-suspend, ${PRIVACY_JOB_NAME}-retention${DISPATCH_SCHEDULER:+, ${DISPATCH_SCHEDULER}}${DISPATCH_QUEUE_NAME:+, ${DISPATCH_QUEUE_NAME}}
  AlloyDB cluster: ${ALLOYDB_CLUSTER}
  BigQuery dataset/connection: ${BIGQUERY_DATASET}, ${BIGQUERY_CONNECTION_ID}
  Artifact Registry: ${AR_REPO}
  Secrets: ${ADMIN_DB_SECRET}, ${APP_DB_SECRET}, ${ANALYTICS_DB_SECRET}, ${PRIVACY_DB_SECRET}, ${CDC_DB_SECRET}, ${PSEUDONYMIZATION_SECRET}
  Optional CDC stream/profile/private connection: ${DATASTREAM_STREAM}, ${DATASTREAM_SOURCE_PROFILE}, ${DATASTREAM_DESTINATION_PROFILE}, ${DATASTREAM_PRIVATE_CONNECTION}
  Optional KMS key ring: ${KMS_KEYRING}
  Runtime service accounts: ${ASSISTANT_SA}, ${TOOLBOX_SA}, ${MIGRATION_SA}, ${LIFECYCLE_SA}, ${PRIVACY_SA}, ${SCHEDULER_SA}
  Monitoring: Productivity Intelligence policies, uptime check, and log metrics
  Billing budget: ${BUDGET_NAME}
  Network: ${VPC_NETWORK}/${VPC_SUBNET}
EOF
read -r -p "Type the project ID to confirm: " confirmation
[[ "${confirmation}" == "${PROJECT_ID}" ]] || {
  echo "Cleanup cancelled."
  exit 1
}

# Resolve every dynamic target against one independently reviewed inventory
# before the first deletion. Only remove provider IDs selected in this pass.
run_list project-number gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)'
project_number="$(<"${LIST_FILE}")"
run_list billing-account gcloud billing projects describe "${PROJECT_ID}" \
  --format='value(billingAccountName.basename())'
billing_account="$(<"${LIST_FILE}")"
export PROJECT_ID ASSISTANT_SA TOOLBOX_SA MIGRATION_SA LIFECYCLE_SA PRIVACY_SA SCHEDULER_SA
export CLEANUP_PROJECT_NUMBER="${project_number}" CLEANUP_BILLING_ACCOUNT="${billing_account}"
if ! inventory metrics >"${state}/metrics"; then
  echo "[FAIL] Missing or mismatched project, billing account or approved inventory." >&2
  exit 1
fi
check_dynamic_inventory before || exit 1

if [[ -n "${DISPATCH_SCHEDULER}" ]]; then
  run_delete "scheduler:${DISPATCH_SCHEDULER}" \
    gcloud scheduler jobs delete "${DISPATCH_SCHEDULER}" \
    --location="${REGION}" --project="${PROJECT_ID}" --quiet
fi
if [[ -n "${DISPATCH_QUEUE_NAME}" ]]; then
  run_delete "tasks-queue:${DISPATCH_QUEUE_NAME}" \
    gcloud tasks queues delete "${DISPATCH_QUEUE_NAME}" \
    --location="${REGION}" --project="${PROJECT_ID}" --quiet
fi
for service in "${ASSISTANT_SERVICE_NAME}" "${TOOLBOX_SERVICE_NAME}"; do
  run_delete "run-service:${service}" \
    gcloud run services delete "${service}" --region="${REGION}" \
    --project="${PROJECT_ID}" --quiet
done
if [[ -n "${WORKER_SERVICE}" ]]; then
  for service in "${WORKER_SERVICE}" "${DISPATCH_TOOLBOX}"; do
    run_delete "run-service:${service}" \
      gcloud run services delete "${service}" --region="${REGION}" \
      --project="${PROJECT_ID}" --quiet
  done
fi
run_delete "run-job:${MIGRATION_JOB_NAME}" \
  gcloud run jobs delete "${MIGRATION_JOB_NAME}" --region="${REGION}" \
  --project="${PROJECT_ID}" --quiet
for action in resume suspend; do
  run_delete "scheduler:${LIFECYCLE_JOB_NAME}-${action}" \
    gcloud scheduler jobs delete "${LIFECYCLE_JOB_NAME}-${action}" \
    --location="${REGION}" --project="${PROJECT_ID}" --quiet
  run_delete "run-job:${LIFECYCLE_JOB_NAME}-${action}" \
    gcloud run jobs delete "${LIFECYCLE_JOB_NAME}-${action}" --region="${REGION}" \
    --project="${PROJECT_ID}" --quiet
done
run_delete "scheduler:${PRIVACY_JOB_NAME}-retention" \
  gcloud scheduler jobs delete "${PRIVACY_JOB_NAME}-retention" \
  --location="${REGION}" --project="${PROJECT_ID}" --quiet
run_delete "run-job:${PRIVACY_JOB_NAME}" \
  gcloud run jobs delete "${PRIVACY_JOB_NAME}" --region="${REGION}" \
  --project="${PROJECT_ID}" --quiet

while IFS= read -r policy; do
  run_delete "monitoring-policy:${policy}" \
    gcloud monitoring policies delete "${policy}" --project="${PROJECT_ID}" --quiet
done <"${state}/before-monitoring-policies"

while IFS= read -r uptime; do
  run_delete "monitoring-uptime:${uptime}" \
    gcloud monitoring uptime delete "${uptime##*/}" --project="${PROJECT_ID}" --quiet
done <"${state}/before-monitoring-uptime"

if [[ -n "${WORKER_SERVICE}" ]]; then
  while IFS= read -r dashboard; do
    run_delete "monitoring-dashboard:${dashboard}" \
      gcloud monitoring dashboards delete "${dashboard}" --project="${PROJECT_ID}" --quiet
  done <"${state}/before-monitoring-dashboards"
fi

while IFS= read -r metric; do
  run_delete "log-metric:${metric}" \
    gcloud logging metrics delete "${metric}" --project="${PROJECT_ID}" --quiet
done <"${state}/metrics"
if [[ -s "${state}/before-sink" ]]; then
  run_delete "log-exclusion:productivity-health-success" \
    gcloud logging sinks update _Default --project="${PROJECT_ID}" \
    --remove-exclusions=productivity-health-success
fi

run_delete "bigquery-dataset:${BIGQUERY_DATASET}" \
  "${BQ_BIN}" rm -r -f -d "${PROJECT_ID}:${BIGQUERY_DATASET}"
run_delete "bigquery-connection:${BIGQUERY_CONNECTION_ID}" \
  "${BQ_BIN}" rm -f --connection --location="${REGION}" \
  "${PROJECT_ID}.${REGION}.${BIGQUERY_CONNECTION_ID}"
run_delete "datastream-stream:${DATASTREAM_STREAM}" \
  gcloud datastream streams delete "${DATASTREAM_STREAM}" \
  --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" --quiet
for profile in "${DATASTREAM_SOURCE_PROFILE}" "${DATASTREAM_DESTINATION_PROFILE}"; do
  run_delete "datastream-profile:${profile}" \
    gcloud datastream connection-profiles delete "${profile}" \
    --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" --quiet
done
run_delete "datastream-private-connection:${DATASTREAM_PRIVATE_CONNECTION}" \
  gcloud datastream private-connections delete "${DATASTREAM_PRIVATE_CONNECTION}" \
  --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" --quiet
run_delete "alloydb-cluster:${ALLOYDB_CLUSTER}" \
  gcloud alloydb clusters delete "${ALLOYDB_CLUSTER}" --region="${REGION}" \
  --project="${PROJECT_ID}" --force --quiet
run_delete "artifact-repo:${AR_REPO}" \
  gcloud artifacts repositories delete "${AR_REPO}" --location="${REGION}" \
  --project="${PROJECT_ID}" --quiet
for secret in "${ADMIN_DB_SECRET}" "${APP_DB_SECRET}" "${ANALYTICS_DB_SECRET}" \
    "${PRIVACY_DB_SECRET}" "${CDC_DB_SECRET}" "${PSEUDONYMIZATION_SECRET}"; do
  run_delete "secret:${secret}" \
    gcloud secrets delete "${secret}" --project="${PROJECT_ID}" --quiet
done
if [[ "${ENABLE_CMEK}" == "true" ]]; then
  for key in "${KMS_ALLOYDB_KEY}" "${KMS_BIGQUERY_KEY}" "${KMS_SECRET_KEY}"; do
    while IFS= read -r version; do
      run_delete "kms-version:${key}:${version}" \
        gcloud kms keys versions destroy "${version}" \
        --key="${key}" --keyring="${KMS_KEYRING}" --location="${REGION}" \
        --project="${PROJECT_ID}" --quiet
    done <"${state}/before-kms-${key}"
  done
  echo "[INFO] KMS metadata retained. A scheduled version destruction is not immediate erasure."
fi

while read -r member role; do
  run_delete "iam-binding:${member}:${role}" \
    gcloud projects remove-iam-policy-binding "${PROJECT_ID}" \
    --member="${member}" --role="${role}" --condition=None --quiet
done <"${state}/before-iam"
run_delete "iam-role:${LIFECYCLE_ROLE_ID}" \
  gcloud iam roles delete "${LIFECYCLE_ROLE_ID}" --project="${PROJECT_ID}" --quiet
for service_account in "${ASSISTANT_SA}" "${TOOLBOX_SA}" "${MIGRATION_SA}" \
    "${LIFECYCLE_SA}" "${PRIVACY_SA}" "${SCHEDULER_SA}"; do
  run_delete "service-account:${service_account}" \
    gcloud iam service-accounts delete "${service_account}" --project="${PROJECT_ID}" --quiet
done

while IFS= read -r budget; do
  run_delete "billing-budget:${budget}" \
    gcloud billing budgets delete "${budget##*/}" --billing-account="${billing_account}" --quiet
done <"${state}/before-billing-budgets"

run_delete "vpc-peering:servicenetworking" \
  gcloud services vpc-peerings delete --service=servicenetworking.googleapis.com \
  --network="${VPC_NETWORK}" --project="${PROJECT_ID}" --quiet
# Peering readback requires a network that has not yet been removed.
verify_list peering gcloud services vpc-peerings list --network="${VPC_NETWORK}" \
  --project="${PROJECT_ID}"
run_delete "global-address:${PSA_RANGE_NAME}" \
  gcloud compute addresses delete "${PSA_RANGE_NAME}" --global --project="${PROJECT_ID}" --quiet
run_delete "subnet:${VPC_SUBNET}" \
  gcloud compute networks subnets delete "${VPC_SUBNET}" --region="${REGION}" \
  --project="${PROJECT_ID}" --quiet
run_delete "vpc-network:${VPC_NETWORK}" \
  gcloud compute networks delete "${VPC_NETWORK}" --project="${PROJECT_ID}" --quiet

# Read back absence for every deleted resource class; never assume delete succeeded.
if [[ -n "${DISPATCH_SCHEDULER}" ]]; then
  verify_absent "scheduler:${DISPATCH_SCHEDULER}" \
    gcloud scheduler jobs describe "${DISPATCH_SCHEDULER}" \
    --location="${REGION}" --project="${PROJECT_ID}"
fi
if [[ -n "${DISPATCH_QUEUE_NAME}" ]]; then
  verify_absent "tasks-queue:${DISPATCH_QUEUE_NAME}" \
    gcloud tasks queues describe "${DISPATCH_QUEUE_NAME}" \
    --location="${REGION}" --project="${PROJECT_ID}"
fi
for service in "${ASSISTANT_SERVICE_NAME}" "${TOOLBOX_SERVICE_NAME}"; do
  verify_absent "run-service:${service}" \
    gcloud run services describe "${service}" --region="${REGION}" --project="${PROJECT_ID}"
done
if [[ -n "${WORKER_SERVICE}" ]]; then
  for service in "${WORKER_SERVICE}" "${DISPATCH_TOOLBOX}"; do
    verify_absent "run-service:${service}" \
      gcloud run services describe "${service}" --region="${REGION}" --project="${PROJECT_ID}"
  done
fi
for job in "${MIGRATION_JOB_NAME}" "${LIFECYCLE_JOB_NAME}-resume" \
    "${LIFECYCLE_JOB_NAME}-suspend" "${PRIVACY_JOB_NAME}"; do
  verify_absent "run-job:${job}" \
    gcloud run jobs describe "${job}" --region="${REGION}" --project="${PROJECT_ID}"
done
for job in "${LIFECYCLE_JOB_NAME}-resume" "${LIFECYCLE_JOB_NAME}-suspend" \
    "${PRIVACY_JOB_NAME}-retention"; do
  verify_absent "scheduler:${job}" \
    gcloud scheduler jobs describe "${job}" --location="${REGION}" --project="${PROJECT_ID}"
done
if ! check_dynamic_inventory after; then
  record_failure "dynamic-inventory:readback_failed"
fi
while IFS= read -r metric; do
  verify_absent "log-metric:${metric}" \
    gcloud logging metrics describe "${metric}" --project="${PROJECT_ID}"
done <"${state}/metrics"
for service_account in "${ASSISTANT_SA}" "${TOOLBOX_SA}" "${MIGRATION_SA}" \
    "${LIFECYCLE_SA}" "${PRIVACY_SA}" "${SCHEDULER_SA}"; do
  verify_absent "service-account:${service_account}" \
    gcloud iam service-accounts describe "${service_account}" --project="${PROJECT_ID}"
done
verify_absent "iam-role:${LIFECYCLE_ROLE_ID}" \
  gcloud iam roles describe "${LIFECYCLE_ROLE_ID}" --project="${PROJECT_ID}"
verify_absent "datastream-stream:${DATASTREAM_STREAM}" \
  gcloud datastream streams describe "${DATASTREAM_STREAM}" \
  --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}"
for profile in "${DATASTREAM_SOURCE_PROFILE}" "${DATASTREAM_DESTINATION_PROFILE}"; do
  verify_absent "datastream-profile:${profile}" \
    gcloud datastream connection-profiles describe "${profile}" \
    --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}"
done
verify_absent "datastream-private-connection:${DATASTREAM_PRIVATE_CONNECTION}" \
  gcloud datastream private-connections describe "${DATASTREAM_PRIVATE_CONNECTION}" \
  --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}"
verify_absent "bigquery-dataset:${BIGQUERY_DATASET}" \
  "${BQ_BIN}" show "${PROJECT_ID}:${BIGQUERY_DATASET}"
verify_absent "bigquery-connection:${BIGQUERY_CONNECTION_ID}" \
  "${BQ_BIN}" show --connection --location="${REGION}" \
  "${PROJECT_ID}.${REGION}.${BIGQUERY_CONNECTION_ID}"
verify_absent "alloydb-cluster:${ALLOYDB_CLUSTER}" \
  gcloud alloydb clusters describe "${ALLOYDB_CLUSTER}" --region="${REGION}" --project="${PROJECT_ID}"
verify_absent "artifact-repo:${AR_REPO}" \
  gcloud artifacts repositories describe "${AR_REPO}" --location="${REGION}" --project="${PROJECT_ID}"
for secret in "${ADMIN_DB_SECRET}" "${APP_DB_SECRET}" "${ANALYTICS_DB_SECRET}" \
    "${PRIVACY_DB_SECRET}" "${CDC_DB_SECRET}" "${PSEUDONYMIZATION_SECRET}"; do
  verify_absent "secret:${secret}" \
    gcloud secrets describe "${secret}" --project="${PROJECT_ID}"
done
verify_absent "global-address:${PSA_RANGE_NAME}" \
  gcloud compute addresses describe "${PSA_RANGE_NAME}" --global --project="${PROJECT_ID}"
verify_absent "subnet:${VPC_SUBNET}" \
  gcloud compute networks subnets describe "${VPC_SUBNET}" --region="${REGION}" --project="${PROJECT_ID}"
verify_absent "vpc-network:${VPC_NETWORK}" \
  gcloud compute networks describe "${VPC_NETWORK}" --project="${PROJECT_ID}"

if [[ ${#FAILURES[@]} -gt 0 ]]; then
  echo "[FAIL] Cleanup incomplete or uncertain (${#FAILURES[@]} issues): ${FAILURES[*]}" >&2
  exit 1
fi
echo "[OK] Approved targets checked and absence verified. Scheduled key destruction requires separate follow-up."
