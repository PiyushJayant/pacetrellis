#!/usr/bin/env bash
# Sole entry point for billing-dependent deployment, migration and cloud tests.
set -euo pipefail

# Strip credentials before even the directory and configuration helpers run.
export -n ASSISTANT_INVOKER_TOKEN SMOKE_ID_TOKEN STAGING_SMOKE_ID_TOKEN STAGING_ASSISTANT_INVOKER_TOKEN
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=setup/common.sh
source "${SCRIPT_DIR}/common.sh"

# Billing and project lookups do not need the synthetic end-user credential.
export -n SMOKE_ID_TOKEN ASSISTANT_INVOKER_TOKEN STAGING_SMOKE_ID_TOKEN STAGING_ASSISTANT_INVOKER_TOKEN
unset CLOUD_OPERATION_TARGET CLOUD_OPERATION_ACTIVE CLOUD_APPROVED_PROJECT CLOUD_APPROVED_ACTION

verify_billing_and_approval() {
  [[ "${ENABLE_BILLABLE_OPERATIONS}" == "true" ]] || {
    echo "Cloud operation disabled: set ENABLE_BILLABLE_OPERATIONS=true in .env." >&2
    exit 1
  }
  [[ "${BILLING_ACK}" == "I_ACKNOWLEDGE_GCP_CHARGES" ]] || {
    echo "Cloud operation disabled: explicit BILLING_ACK is required." >&2
    exit 1
  }
  validate_config
  verify_operation "${ACTION}" || exit 1
  if [[ "${ENABLE_MONITORING:-true}" == false ]]; then
    case "${ACTION}" in
      monitoring-validate) echo "monitoring:disabled" >&2; exit 1 ;;
      monitoring-apply) echo "[SKIP] Monitoring is disabled."; exit 0 ;;
    esac
  fi
  if [[ "${ACTION}" == runtime-probe ]]; then
    [[ "${SMOKE_ID_TOKEN:-}" =~ ^[A-Za-z0-9_.-]+$ && "${#SMOKE_ID_TOKEN}" -le 8192 &&
       "${ASSISTANT_INVOKER_TOKEN:-}" =~ ^[A-Za-z0-9_.-]+$ &&
       "${#ASSISTANT_INVOKER_TOKEN}" -le 8192 &&
       "${SMOKE_ID_TOKEN}" != "${ASSISTANT_INVOKER_TOKEN}" ]] || {
      echo "A distinct private invoker and end-user credential are required." >&2
      exit 1
    }
  fi
  if [[ "${ACTION}" == runtime-probe || "${ACTION}" == staging-probe ]]; then
    local probe_module=setup.candidate_probe
    if [[ "${ACTION}" == staging-probe ]]; then probe_module=setup.staging_probe; fi
    (cd "${REPO_ROOT}" &&
      "${PYTHON_BIN}" -m "${probe_module}" --check-evidence --evidence "$1") || exit 2
  fi
  local enabled
  if ! enabled="$(gcloud billing projects describe "${PROJECT_ID}" \
    --format='value(billingEnabled)' 2>/dev/null)" ||
    [[ "${enabled}" != "True" && "${enabled}" != "true" ]]; then
    echo "Cloud operation stopped: billing is not enabled for ${PROJECT_ID}." >&2
    exit 1
  fi
  local active_project
  if ! active_project="$(gcloud config get-value project 2>/dev/null)" ||
    [[ "${active_project}" != "${PROJECT_ID}" ]]; then
    echo "Cloud operation stopped: active gcloud project '${active_project}' differs from '${PROJECT_ID}'." >&2
    exit 1
  fi
  export CLOUD_APPROVED_PROJECT="${PROJECT_ID}"
  export CLOUD_APPROVED_ACTION="${ACTION}"
  export CLOUD_OPERATION_ACTIVE=true
}

ACTION="${1:-help}"
case "${ACTION}" in
  rollback|privacy-erase) [[ $# == 2 && -n "$2" ]] || {
    echo "Expected one explicit target." >&2; exit 2;
  } ;;
  cdc-reconcile) [[ $# == 4 && -n "$2" && -n "$3" && -n "$4" ]] || {
    echo "Expected a start date, end date and output path." >&2; exit 2;
  } ;;
  runtime-promote)
    [[ $# == 4 && -d "$2" && "$3" =~ ^[1-9][0-9]*$ && "$4" =~ ^(5|25|100)$ &&
       "${ROLLOUT_BASELINE_SHA256:-}" =~ ^[0-9a-f]{64}$ &&
       "${ROLLOUT_CHANGE_SHA256:-}" =~ ^[0-9a-f]{64}$ ]] || {
      echo "Expected reviewed bundle, build ID, approved percent and two independent hashes." >&2
      exit 2
    }
    for evidence in baseline change probe restore load cleanup; do
      [[ -f "$2/$evidence.json" && ! -L "$2/$evidence.json" ]] || {
        echo "Missing or unsafe rollout evidence file." >&2; exit 2;
      }
    done
    ;;
  staging-probe|runtime-probe) [[ $# -le 2 ]] || { echo "Expected at most one output path." >&2; exit 2; } ;;
  *) [[ $# -le 1 ]] || { echo "Unexpected cloud operation arguments." >&2; exit 2; } ;;
esac
case "${ACTION}" in
  rollback|privacy-erase) export CLOUD_OPERATION_TARGET="$2" ;;
  runtime-promote) export CLOUD_OPERATION_TARGET="$3/$4" ;;
  cdc-reconcile) export CLOUD_OPERATION_TARGET="$2/$3" ;;
esac
case "${ACTION}" in
  help)
    cat <<'EOF'
Usage: setup/cloud_operations.sh ACTION
  plan       print validated configuration without cloud mutation
  preflight  verify deployment configuration and project access
  resume     resume the application
  cleanup    teardown-platform (all reviewed resources, interactive project confirmation)
  identity   configure and validate Identity Platform
  provision  provision networking, data and security resources
  build      build immutable images
  migrate    run authenticated database migrations
  bootstrap-assistant  first private install only after verified absence
  deploy     resume AlloyDB, migrate and deploy the application and jobs
  analytics-connection  create a separate reporting connection with a pinned credential
  toolbox, assistant, lifecycle, analytics  run the named deployment step
  verify     run authenticated cloud smoke tests
  staging-probe [OUTPUT_PATH]  rehearse private staging reads only
  runtime-probe [OUTPUT_PATH]  check the approved candidate's authenticated runtime reads
  runtime-promote BUNDLE BUILD_RUN_ID PERCENT  validate and execute one approved stage
  promote    smoke and promote a demo or lean candidate only
  rollback   send traffic to the explicit prior revision (private profiles require the rollback tag)
  security   provision enabled CMEK and VPC-SC controls
  privacy    deploy the disabled-by-default privacy maintenance job
  privacy-erase REQUEST_UUID  execute one confirmed erasure request
  native     provision native BigQuery v3 contracts (CDC prerequisite)
  cdc-plan   render and validate the CDC contract without cloud mutation
  cdc-provision provision private CDC connectivity; does not create a stream
  cdc-start  create/start CDC only with fresh threshold evidence and extra acknowledgment
  cdc-reconcile START END OUTPUT  compare v2/v3 before cutover
  cdc-pause  pause the stream (WAL retention must be monitored)
  cdc-status inspect stream state without mutation
  load       run the bounded authenticated analytics load contract
  monitoring-plan  validate the monitoring contract without cloud mutation
  monitoring-apply  configure monitoring
  monitoring-validate  compare deployed monitoring inventory to the contract
  dr-plan    validate the HA/PITR drill contract without cloud mutation
  dr-ha      HA failover (ha-failover, DR_RESULT_OPERATION=ha_failover)
  dr-pitr    out-of-place restore (pitr-restore, DR_RESULT_OPERATION=pitr_restore)
  dr-cleanup delete-restore-cluster (only the reviewed PITR copy)
  full       provision, configure identity, build, migrate, deploy and verify
             demo and lean can promote after verification. Staging cannot promote.
             Production promotion requires APP_MODE=full and an approved runtime-promote.

Authenticated actions require a protected CLOUD_APPROVAL_SHA256 and both:
  ENABLE_BILLABLE_OPERATIONS=true
  BILLING_ACK=I_ACKNOWLEDGE_GCP_CHARGES
Single-maintainer staging requires the one-use setup/maintainer.py supervisor.
EOF
    ;;
  plan)
    validate_config
    "${PYTHON_BIN}" "${SCRIPT_DIR}/identity_setup.py"
    echo "[PLAN] project=${PROJECT_ID} region=${REGION} backend=${ANALYTICS_BACKEND}"
    echo "[PLAN] no cloud mutation performed"
    ;;
  monitoring-plan)
    bash "${SCRIPT_DIR}/monitoring.sh" plan
    ;;
  dr-plan)
    bash "${SCRIPT_DIR}/dr_drill.sh" plan
    ;;
  cdc-plan)
    validate_config
    bash "${SCRIPT_DIR}/datastream_setup.sh" plan
    ;;
  cdc-status)
    require_command gcloud
    verify_billing_and_approval
    bash "${SCRIPT_DIR}/datastream_setup.sh" status
    ;;
  runtime-promote)
    export -n SMOKE_ID_TOKEN
    require_command gcloud
    verify_billing_and_approval
    SMOKE_ID_TOKEN="${SMOKE_ID_TOKEN:-}" bash "${SCRIPT_DIR}/deploy.sh" runtime-promote "$2" "$3" "$4"
    ;;
  staging-probe)
    require_command gcloud
    verify_billing_and_approval "${2:-staging-probe.json}"
    (
      cd "${REPO_ROOT}"
      export STAGING_SMOKE_ID_TOKEN STAGING_ASSISTANT_INVOKER_TOKEN
      "${PYTHON_BIN}" -m setup.staging_probe --execute --evidence "${2:-staging-probe.json}"
    )
    ;;
  runtime-probe)
    export -n SMOKE_ID_TOKEN
    require_command gcloud
    verify_billing_and_approval "${2:-runtime-probe.json}"
    (
      cd "${REPO_ROOT}"
      export SMOKE_ID_TOKEN ASSISTANT_INVOKER_TOKEN
      "${PYTHON_BIN}" -m setup.candidate_probe --execute --evidence "${2:-runtime-probe.json}"
    )
    ;;
  identity|provision|build|migrate|deploy|verify|promote|rollback|security|privacy|privacy-erase|native|cdc-provision|cdc-start|cdc-pause|cdc-reconcile|load|monitoring-validate|monitoring-apply|dr-ha|dr-pitr|dr-cleanup|full|preflight|resume|cleanup|toolbox|assistant|lifecycle|analytics|analytics-connection|bootstrap-assistant)
    require_command gcloud
    verify_billing_and_approval
    if [[ "${ACTION}" =~ ^(verify|promote|full)$ ]]; then
      export SMOKE_ID_TOKEN
    fi
    case "${ACTION}" in
      preflight|resume|toolbox|assistant|lifecycle|analytics|analytics-connection|bootstrap-assistant)
        bash "${SCRIPT_DIR}/deploy.sh" "${ACTION}"
        ;;
      cleanup) bash "${SCRIPT_DIR}/../cleanup/teardown_platform.sh" ;;
      identity) "${PYTHON_BIN}" "${SCRIPT_DIR}/identity_setup.py" --apply ;;
      provision) bash "${SCRIPT_DIR}/provision.sh" ;;
      build) bash "${SCRIPT_DIR}/deploy.sh" build ;;
      migrate) bash "${SCRIPT_DIR}/deploy.sh" migrate ;;
      deploy) bash "${SCRIPT_DIR}/deploy.sh" deploy ;;
      verify) bash "${SCRIPT_DIR}/deploy.sh" verify ;;
      promote) bash "${SCRIPT_DIR}/deploy.sh" promote ;;
      rollback) bash "${SCRIPT_DIR}/deploy.sh" rollback "$2" ;;
      security) bash "${SCRIPT_DIR}/security_setup.sh" ;;
      privacy) bash "${SCRIPT_DIR}/deploy.sh" privacy ;;
      privacy-erase) bash "${SCRIPT_DIR}/deploy.sh" privacy-erase "$2" ;;
      native) "${PYTHON_BIN}" "${SCRIPT_DIR}/native_bigquery_setup.py" ;;
      cdc-provision) bash "${SCRIPT_DIR}/datastream_setup.sh" provision ;;
      cdc-start) bash "${SCRIPT_DIR}/datastream_setup.sh" start ;;
      cdc-pause) bash "${SCRIPT_DIR}/datastream_setup.sh" pause ;;
      cdc-reconcile)
        "${PYTHON_BIN}" "${SCRIPT_DIR}/cdc_reconcile.py" run "$2" "$3" --output "$4"
        ;;
      load) "${PYTHON_BIN}" "${SCRIPT_DIR}/load_test.py" --execute ;;
      monitoring-apply) bash "${SCRIPT_DIR}/monitoring.sh" apply ;;
      monitoring-validate)
        (cd "${REPO_ROOT}" && "${PYTHON_BIN}" -m setup.monitoring_inventory)
        ;;
      dr-ha) bash "${SCRIPT_DIR}/dr_drill.sh" ha-failover ;;
      dr-pitr) bash "${SCRIPT_DIR}/dr_drill.sh" pitr-restore ;;
      dr-cleanup) bash "${SCRIPT_DIR}/dr_drill.sh" cleanup-restore ;;
      full)
        bash "${SCRIPT_DIR}/deploy.sh" full
        ;;
    esac
    ;;
  *)
    echo "Unknown cloud action: ${ACTION}" >&2
    exit 2
    ;;
esac
