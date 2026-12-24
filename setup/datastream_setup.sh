#!/usr/bin/env bash
# Explicitly gated Datastream lifecycle. Provision never creates or starts a stream.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=setup/common.sh
source "${SCRIPT_DIR}/common.sh"

[[ $# -le 1 ]] || { echo "Expected one CDC action." >&2; exit 2; }
ACTION="${1:-plan}"

require_cdc_host() {
  [[ "${DATASTREAM_DB_HOST}" != replace-* && "${DATASTREAM_DB_HOST}" != localhost ]] || {
    echo "DATASTREAM_DB_HOST must be the approved private AlloyDB endpoint" >&2
    exit 1
  }
}

describe_or_absent() {
  # Print "exists" on rc=0, "absent" only for an explicit NOT_FOUND error,
  # and fail closed on every other inspection failure (auth, network, API).
  local label="$1" stderr_file rc=0
  shift
  stderr_file="$(mktemp)"
  if "$@" >/dev/null 2>"${stderr_file}"; then
    rm -f -- "${stderr_file}"
    printf 'exists\n'
    return 0
  else
    rc=$?
  fi
  local detail
  detail="$(<"${stderr_file}")"
  rm -f -- "${stderr_file}"
  if [[ "${detail}" =~ ^(ERROR:\ \(gcloud\.datastream\.[a-z.-]+\.describe\)\ )?NOT_FOUND: &&
        "${detail}" != *$'\n'* &&
        ! "${detail}" =~ (DENIED|UNAUTHENTICATED|UNAVAILABLE|DEADLINE_EXCEEDED|INTERNAL) ]]; then
    printf 'absent\n'
    return 0
  fi
  echo "Failed to inspect ${label} (exit ${rc}). Refusing to assume absence." >&2
  return 1
}

verify_activation_evidence() {
  [[ "${CDC_TRIGGER_EVIDENCE_PATH}" != replace-* ]] || {
    echo "CDC trigger evidence path is not configured" >&2; exit 1;
  }
  [[ "${CDC_TRIGGER_EVIDENCE_SHA256}" =~ ^[0-9a-f]{64}$ ]] || {
    echo "CDC trigger evidence SHA-256 is invalid" >&2; exit 1;
  }
  "${PYTHON_BIN}" "${SCRIPT_DIR}/evaluate_cdc_trigger.py" verify \
    "${CDC_TRIGGER_EVIDENCE_PATH}" \
    --expected-source="${PROJECT_ID}/${REGION}/${ANALYTICS_ALLOYDB_INSTANCE}" \
    --expected-sha256="${CDC_TRIGGER_EVIDENCE_SHA256}"
}

provision() {
  [[ "${CDC_PROVISION_ACK}" == "I_ACKNOWLEDGE_CDC_PROVISIONING_COST" ]] || {
    echo "CDC provisioning requires its separate acknowledgment" >&2; exit 1;
  }
  require_cdc_host
  gcloud services enable datastream.googleapis.com --project="${PROJECT_ID}" >/dev/null
  ensure_secret_from_env "${CDC_DB_SECRET}" "${CDC_DB_PASSWORD}"
  local secret_version secret_resource project_number datastream_agent resource_status
  secret_version="$(secret_version "${CDC_DB_SECRET}")"
  [[ "${secret_version}" =~ ^[0-9]+$ ]] || { echo "CDC secret version must be numeric" >&2; exit 1; }
  secret_resource="projects/${PROJECT_ID}/secrets/${CDC_DB_SECRET}/versions/${secret_version}"
  project_number="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
  datastream_agent="service-${project_number}@gcp-sa-datastream.iam.gserviceaccount.com"
  gcloud secrets add-iam-policy-binding "${CDC_DB_SECRET}" --project="${PROJECT_ID}" \
    --member="serviceAccount:${datastream_agent}" --role=roles/secretmanager.secretAccessor >/dev/null

  resource_status="$(describe_or_absent "private connection ${DATASTREAM_PRIVATE_CONNECTION}" \
    gcloud datastream private-connections describe "${DATASTREAM_PRIVATE_CONNECTION}" \
    --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}")"
  if [[ "${resource_status}" == "absent" ]]; then
    gcloud datastream private-connections create "${DATASTREAM_PRIVATE_CONNECTION}" \
      --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" \
      --display-name="${DATASTREAM_PRIVATE_CONNECTION}" \
      --vpc="projects/${PROJECT_ID}/global/networks/${VPC_NETWORK}" \
      --subnet="${DATASTREAM_PEERING_CIDR}" --endpoint-mode=regional
  fi

  resource_status="$(describe_or_absent "source profile ${DATASTREAM_SOURCE_PROFILE}" \
    gcloud datastream connection-profiles describe "${DATASTREAM_SOURCE_PROFILE}" \
    --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}")"
  if [[ "${resource_status}" == "absent" ]]; then
    gcloud datastream connection-profiles create "${DATASTREAM_SOURCE_PROFILE}" \
      --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" \
      --display-name="${DATASTREAM_SOURCE_PROFILE}" --type=postgresql \
      --postgresql-hostname="${DATASTREAM_DB_HOST}" \
      --postgresql-port="${DATASTREAM_DB_PORT}" \
      --postgresql-username="${CDC_DB_USER}" \
      --postgresql-secret-manager-stored-password="${secret_resource}" \
      --postgresql-database="${ALLOYDB_DATABASE}" \
      --private-connection="${DATASTREAM_PRIVATE_CONNECTION}" \
      --endpoint-mode=regional --project="${PROJECT_ID}"
  fi

  resource_status="$(describe_or_absent "destination profile ${DATASTREAM_DESTINATION_PROFILE}" \
    gcloud datastream connection-profiles describe "${DATASTREAM_DESTINATION_PROFILE}" \
    --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}")"
  if [[ "${resource_status}" == "absent" ]]; then
    gcloud datastream connection-profiles create "${DATASTREAM_DESTINATION_PROFILE}" \
      --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" \
      --display-name="${DATASTREAM_DESTINATION_PROFILE}" --type=bigquery \
      --endpoint-mode=regional
  fi
  echo "[OK] CDC connectivity provisioned. No publication, slot, stream, or backfill was created."
}

start() {
  [[ "${ENABLE_DATASTREAM}" == "true" ]] || { echo "ENABLE_DATASTREAM must be true" >&2; exit 1; }
  [[ "${CDC_START_ACK}" == "I_ACKNOWLEDGE_CDC_ACTIVATION_COST" ]] || {
    echo "CDC activation requires its separate acknowledgment" >&2; exit 1;
  }
  verify_activation_evidence
  require_cdc_host
  local stream_status state prepare_mode resume_lsn
  temporary_directory="$(mktemp -d)"
  stream_owned=false
  preparation_attempted=false
  db_objects_owned=false
  activation_complete=false

  inspect_stream() {
    describe_or_absent "stream ${DATASTREAM_STREAM}" \
      gcloud datastream streams describe "${DATASTREAM_STREAM}" \
      --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}"
  }
  stream_field() {
    gcloud datastream streams describe "${DATASTREAM_STREAM}" \
      --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" --format="value($1)"
  }
  verify_profile() {
    gcloud datastream connection-profiles describe "$1" \
      --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" --format=json |
      "${PYTHON_BIN}" "${SCRIPT_DIR}/cdc_contract.py" --verify "$2"
  }
  verify_stream() {
    gcloud datastream streams describe "${DATASTREAM_STREAM}" \
      --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" --format=json |
      "${PYTHON_BIN}" "${SCRIPT_DIR}/cdc_contract.py" --verify "$1" --owner "${cdc_run_id}"
  }
  cleanup_prepared_objects() {
    gcloud run jobs execute "${MIGRATION_JOB_NAME}" --region="${REGION}" \
      --project="${PROJECT_ID}" --wait \
      --update-env-vars="APPROVED_JOB_SCOPE=${PROJECT_ID}/${MIGRATION_JOB_NAME}/cdc-cleanup,CDC_RUN_ID=${cdc_run_id},CDC_SCOPE_SHA256=${cdc_scope}" \
      --args="-m,setup.cdc_database,cleanup" >/dev/null
  }
  rollback_incomplete_activation() {
    local exit_code="$?" remaining=true
    if [[ "${activation_complete}" != "true" && "${preparation_attempted}" == "true" ]]; then
      # A timeout on update may have left a running stream. Never delete on ambiguity.
      if [[ "${stream_owned}" == "true" && "${db_objects_owned}" == "true" &&
            -n "${cdc_run_id}" ]] && verify_stream CREATED &&
        gcloud datastream streams delete "${DATASTREAM_STREAM}" --quiet \
          --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" &&
        [[ "$(inspect_stream)" == "absent" ]] && cleanup_prepared_objects; then
        remaining=false
        echo "[WARN] Verified removal of this run's stream, publication and slot." >&2
      fi
      if [[ "${remaining}" == "true" ]]; then
        echo "[WARN] CDC activation or cleanup uncertain. Retain run=${cdc_run_id} for reconciliation." >&2
        echo "[HOLD] Inspect stream=${DATASTREAM_STREAM} publication=${DATASTREAM_PUBLICATION} slot=${DATASTREAM_REPLICATION_SLOT} and retained WAL before retrying." >&2
      fi
    fi
    rm -rf -- "${temporary_directory}"
    return "${exit_code}"
  }
  trap rollback_incomplete_activation EXIT
  "${PYTHON_BIN}" "${SCRIPT_DIR}/cdc_contract.py" --output-dir="${temporary_directory}"
  cdc_scope="$("${PYTHON_BIN}" "${SCRIPT_DIR}/cdc_contract.py" --database-scope)"
  [[ "${cdc_scope}" =~ ^[0-9a-f]{64}$ ]] || exit 1
  stream_status="$(inspect_stream)"
  if [[ "${stream_status}" == "exists" ]]; then
    state="$(stream_field state)"
    [[ "${state}" == "CREATED" || "${state}" == "PAUSED" ]] || {
      echo "Refusing existing stream in an unexpected state." >&2; exit 1
    }
    cdc_run_id="${CDC_RESUME_RUN_ID:-}"
    resume_lsn="${CDC_RESUME_LSN:-}"
    [[ "${cdc_run_id}" =~ ^[0-9a-f]{32}$ && "${resume_lsn}" =~ ^[0-9A-F]{1,8}/[0-9A-F]{1,8}$ ]] || {
      echo "Existing streams require an approved owner and slot position." >&2; exit 1
    }
    verify_stream "${state}"
    prepare_mode=existing
  else
    [[ -z "${CDC_RESUME_RUN_ID:-}" && -z "${CDC_RESUME_LSN:-}" ]] || {
      echo "Cannot resume an absent stream." >&2; exit 1
    }
    prepare_mode=fresh
    state=CREATED
    resume_lsn=""
    cdc_run_id="$("${PYTHON_BIN}" -c 'import uuid; print(uuid.uuid4().hex)')"
    [[ "${cdc_run_id}" =~ ^[0-9a-f]{32}$ ]] || exit 1
  fi
  verify_profile "${DATASTREAM_SOURCE_PROFILE}" source
  verify_profile "${DATASTREAM_DESTINATION_PROFILE}" destination
  preparation_attempted=true
  gcloud run jobs execute "${MIGRATION_JOB_NAME}" --region="${REGION}" \
    --project="${PROJECT_ID}" --wait \
    --update-env-vars="APPROVED_JOB_SCOPE=${PROJECT_ID}/${MIGRATION_JOB_NAME}/cdc-prepare,CDC_RUN_ID=${cdc_run_id},CDC_SCOPE_SHA256=${cdc_scope},CDC_PREPARE_MODE=${prepare_mode},CDC_RESUME_LSN=${resume_lsn}" \
    --args="-m,setup.cdc_database,prepare" >/dev/null
  if [[ "${stream_status}" == "absent" ]]; then
    db_objects_owned=true
    gcloud datastream streams create "${DATASTREAM_STREAM}" \
      --labels="cdc_run=${cdc_run_id}" \
      --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}" \
      --source="${DATASTREAM_SOURCE_PROFILE}" \
      --destination="${DATASTREAM_DESTINATION_PROFILE}" \
      --display-name="${DATASTREAM_STREAM}" \
      --endpoint-mode=regional \
      --postgresql-source-config="${temporary_directory}/source.json" \
      --bigquery-destination-config="${temporary_directory}/destination.json" \
      --rule-sets="${temporary_directory}/rules.json" --backfill-all
  fi
  # Compare the complete readback again immediately before starting.
  verify_profile "${DATASTREAM_SOURCE_PROFILE}" source
  verify_profile "${DATASTREAM_DESTINATION_PROFILE}" destination
  verify_stream "${state}"
  if [[ "${prepare_mode}" == "fresh" ]]; then stream_owned=true; fi
  gcloud datastream streams update "${DATASTREAM_STREAM}" --state=running \
    --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}"
  verify_stream RUNNING
  activation_complete=true
  echo "[OK] CDC activated from measured, verified threshold evidence."
}

case "${ACTION}" in
  plan) "${PYTHON_BIN}" "${SCRIPT_DIR}/cdc_contract.py" ;;
  provision) require_cloud_approval cdc-provision; provision ;;
  start) require_cloud_approval cdc-start; start ;;
  pause)
    require_cloud_approval cdc-pause
    gcloud datastream streams update "${DATASTREAM_STREAM}" --state=paused \
      --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}"
    echo "[WARN] A paused stream can retain WAL; monitor and clean up deliberately."
    ;;
  status)
    require_cloud_approval cdc-status
    gcloud datastream streams describe "${DATASTREAM_STREAM}" \
      --location="${DATASTREAM_LOCATION}" --project="${PROJECT_ID}"
    ;;
  *) echo "Usage: $0 plan|provision|start|pause|status" >&2; exit 2 ;;
esac
