#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=setup/common.sh
source "${SCRIPT_DIR}/../setup/common.sh"
[[ $# == 0 ]] || { echo "Unexpected cleanup arguments." >&2; exit 2; }
require_phase5 cleanup
preflight

ERR_FILE="$(mktemp)"
LIST_FILE="$(mktemp)"
cleanup_temp() {
  rm -f "${ERR_FILE}" "${LIST_FILE}"
}
trap cleanup_temp EXIT

FAILURES=()

record_failure() {
  FAILURES+=("$1")
  echo "[FAIL] $1" >&2
}

is_not_found() {
  grep -Eiq \
    'NOT_FOUND|was not found|could not be found|does not exist|Not found:|HttpError 404|error 404|code: 404|status: 404|Policy binding.*not found|not currently present' \
    "${ERR_FILE}"
}

run_delete() {
  local label="$1"
  shift
  : >"${ERR_FILE}"
  if "$@" >/dev/null 2>"${ERR_FILE}"; then
    return 0
  fi
  if is_not_found; then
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
  if "$@" >"${LIST_FILE}" 2>"${ERR_FILE}"; then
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
  if "$@" >/dev/null 2>"${ERR_FILE}"; then
    record_failure "${label}:still_present"
    return 0
  fi
  if is_not_found; then
    echo "[VERIFIED_ABSENT] ${label}"
    return 0
  fi
  record_failure "${label}:readback_failed"
  return 0
}

WORKER_SERVICE="${WORKER_SERVICE_NAME:-}"
DISPATCH_SCHEDULER="${DISPATCH_SCHEDULER_NAME:-}"
DISPATCH_QUEUE_NAME="${DISPATCH_QUEUE:-}"
DISPATCH_TOOLBOX=""
if [[ -n "${WORKER_SERVICE}" ]]; then
  DISPATCH_TOOLBOX="${TOOLBOX_SERVICE_NAME}-dispatch"
fi

cat <<EOF
WARNING: Full project teardown only. Never use cleanup_all.sh for temporary-resource cleanup.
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

if run_list "monitoring-policies" \
  gcloud monitoring policies list --project="${PROJECT_ID}" \
  --filter='displayName:"Productivity Intelligence"' \
  --format='value(name)'; then
  while IFS= read -r policy; do
    [[ -z "${policy}" ]] || run_delete "monitoring-policy:${policy}" \
      gcloud monitoring policies delete "${policy}" --project="${PROJECT_ID}" --quiet
  done < "${LIST_FILE}"
fi

if run_list "monitoring-uptime" \
  gcloud monitoring uptime list-configs --project="${PROJECT_ID}" \
  --filter='displayName="Productivity Intelligence hosted liveness"' \
  --format='value(name)'; then
  while IFS= read -r uptime; do
    [[ -z "${uptime}" ]] || run_delete "monitoring-uptime:${uptime}" \
      gcloud monitoring uptime delete "${uptime}" --project="${PROJECT_ID}" --quiet
  done < "${LIST_FILE}"
fi

for metric in startup_failures toolbox_authorization_failures mcp_failures bigquery_errors; do
  run_delete "log-metric:productivity_${metric}" \
    gcloud logging metrics delete "productivity_${metric}" --project="${PROJECT_ID}" --quiet
done
run_delete "log-exclusion:productivity-health-success" \
  gcloud logging sinks update _Default --project="${PROJECT_ID}" \
  --remove-exclusions=productivity-health-success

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
    if run_list "kms-versions:${key}" \
      gcloud kms keys versions list --key="${key}" \
      --keyring="${KMS_KEYRING}" --location="${REGION}" \
      --project="${PROJECT_ID}" --filter='state=ENABLED' \
      --format='value(name.basename())'; then
      while IFS= read -r version; do
        [[ -z "${version}" ]] || run_delete "kms-version:${key}:${version}" \
          gcloud kms keys versions destroy "${version}" \
          --key="${key}" --keyring="${KMS_KEYRING}" --location="${REGION}" \
          --project="${PROJECT_ID}" --quiet
      done < "${LIST_FILE}"
    fi
  done
  echo "[INFO] Empty Cloud KMS key/key-ring metadata is retained because Google Cloud does not permit deleting it."
fi

for role in roles/aiplatform.user roles/mcp.toolUser roles/bigquery.jobUser \
    roles/bigquery.dataViewer roles/bigquery.connectionUser roles/logging.logWriter \
    roles/serviceusage.serviceUsageConsumer; do
  run_delete "iam-binding:${ASSISTANT_SA}:${role}" \
    gcloud projects remove-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${ASSISTANT_SA}" --role="${role}" --condition=None --quiet
done
for account in "${TOOLBOX_SA}" "${MIGRATION_SA}" "${PRIVACY_SA}"; do
  for role in roles/alloydb.client roles/logging.logWriter; do
    run_delete "iam-binding:${account}:${role}" \
      gcloud projects remove-iam-policy-binding "${PROJECT_ID}" \
      --member="serviceAccount:${account}" --role="${role}" --condition=None --quiet
  done
done
for role in "projects/${PROJECT_ID}/roles/${LIFECYCLE_ROLE_ID}" roles/logging.logWriter; do
  run_delete "iam-binding:${LIFECYCLE_SA}:${role}" \
    gcloud projects remove-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${LIFECYCLE_SA}" --role="${role}" --condition=None --quiet
done
run_delete "iam-role:${LIFECYCLE_ROLE_ID}" \
  gcloud iam roles delete "${LIFECYCLE_ROLE_ID}" --project="${PROJECT_ID}" --quiet
for service_account in "${ASSISTANT_SA}" "${TOOLBOX_SA}" "${MIGRATION_SA}" \
    "${LIFECYCLE_SA}" "${PRIVACY_SA}" "${SCHEDULER_SA}"; do
  run_delete "service-account:${service_account}" \
    gcloud iam service-accounts delete "${service_account}" --project="${PROJECT_ID}" --quiet
done

if run_list "project-number" \
  gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)'; then
  project_number="$(tr -d '[:space:]' < "${LIST_FILE}")"
  if [[ -n "${project_number}" ]]; then
    run_delete "iam-binding:alloydb-agent" \
      gcloud projects remove-iam-policy-binding "${PROJECT_ID}" \
      --member="serviceAccount:service-${project_number}@gcp-sa-alloydb.iam.gserviceaccount.com" \
      --role=roles/aiplatform.user --condition=None --quiet
    run_delete "iam-binding:bq-connection-agent" \
      gcloud projects remove-iam-policy-binding "${PROJECT_ID}" \
      --member="serviceAccount:service-${project_number}@gcp-sa-bigqueryconnection.iam.gserviceaccount.com" \
      --role=roles/alloydb.client --condition=None --quiet
  else
    record_failure "project-number:empty"
  fi
fi

if run_list "billing-account" \
  gcloud billing projects describe "${PROJECT_ID}" --format='value(billingAccountName.basename())'; then
  billing_account="$(tr -d '[:space:]' < "${LIST_FILE}")"
  if [[ -n "${billing_account}" ]]; then
    if run_list "billing-budgets" \
      gcloud billing budgets list --billing-account="${billing_account}" --format=json; then
      if "${PYTHON_BIN}" -c \
        'import json,sys; target=sys.argv[1]; print("\n".join(item["name"] for item in json.load(sys.stdin) if item.get("displayName") == target))' \
        "${BUDGET_NAME}" < "${LIST_FILE}" > "${ERR_FILE}.budgets" 2>"${ERR_FILE}"; then
        while IFS= read -r budget; do
          [[ -z "${budget}" ]] || run_delete "billing-budget:${budget}" \
            gcloud billing budgets delete "${budget}" \
            --billing-account="${billing_account}" --quiet
        done < "${ERR_FILE}.budgets"
        rm -f "${ERR_FILE}.budgets"
      else
        rm -f "${ERR_FILE}.budgets"
        record_failure "billing-budgets:parse_failed"
      fi
    fi
  fi
fi

run_delete "vpc-peering:servicenetworking" \
  gcloud services vpc-peerings delete --service=servicenetworking.googleapis.com \
  --network="${VPC_NETWORK}" --project="${PROJECT_ID}" --quiet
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
if run_list "monitoring-policies-readback" \
  gcloud monitoring policies list --project="${PROJECT_ID}" \
  --filter='displayName:"Productivity Intelligence"' --format='value(name)'; then
  if [[ -s "${LIST_FILE}" ]]; then
    record_failure "monitoring-policies:still_present"
  fi
fi
if run_list "monitoring-uptime-readback" \
  gcloud monitoring uptime list-configs --project="${PROJECT_ID}" \
  --filter='displayName="Productivity Intelligence hosted liveness"' --format='value(name)'; then
  if [[ -s "${LIST_FILE}" ]]; then
    record_failure "monitoring-uptime:still_present"
  fi
fi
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
verify_absent "subnet:${VPC_SUBNET}" \
  gcloud compute networks subnets describe "${VPC_SUBNET}" --region="${REGION}" --project="${PROJECT_ID}"
verify_absent "vpc-network:${VPC_NETWORK}" \
  gcloud compute networks describe "${VPC_NETWORK}" --project="${PROJECT_ID}"

if [[ ${#FAILURES[@]} -gt 0 ]]; then
  echo "[FAIL] Cleanup incomplete or uncertain (${#FAILURES[@]} issues): ${FAILURES[*]}" >&2
  exit 1
fi
echo "[OK] Productivity Intelligence Platform resources removed and absence verified. Cloud deletion is not recoverable."
