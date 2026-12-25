"""Exercise shell gates with no operator configuration, credentials or cloud commands."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMMON = (ROOT / "setup/common.sh").read_text(encoding="utf-8")
GUARD = COMMON[COMMON.index("require_cloud_approval() {"):COMMON.index("require_boolean() {")]
BASH = shutil.which("bash")
if os.name == "nt":
    BASH = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
pytestmark = pytest.mark.skipif(not BASH, reason="Bash is required for approval checks")


STUBS = r"""
set -euo pipefail
SCRIPT_DIR=fixture REPO_ROOT=. PROJECT_ID=test-project GOOGLE_CLOUD_PROJECT=test-project
ENABLE_BILLABLE_OPERATIONS=true BILLING_ACK=I_ACKNOWLEDGE_GCP_CHARGES
CLOUD_OPERATION_ACTIVE=true CLOUD_APPROVED_PROJECT=test-project CLOUD_APPROVED_ACTION=other
AUTH_MODE=identity_platform ENVIRONMENT=demo COST_PROFILE=demo
REGION=nowhere AR_REPO=repo ASSISTANT_SERVICE_NAME=assistant TOOLBOX_SERVICE_NAME=toolbox
MIGRATION_JOB_NAME=migration
PYTHON_BIN=python_stub BQ_BIN=bq ANALYTICS_BACKEND=federated
DATASTREAM_STREAM=fake DATASTREAM_LOCATION=nowhere
export SMOKE_ID_TOKEN=synthetic ASSISTANT_INVOKER_TOKEN=private
verify_operation() { :; }
require_command() { :; }
validate_config() { :; }
preflight() { echo preflight >>calls; exit 91; }
preflight_project_access() { echo project-access >>calls; exit 92; }
gcloud() {
  echo "gcloud $1" >>calls
  if printenv SMOKE_ID_TOKEN >/dev/null; then exit 90; fi
  if printenv ASSISTANT_INVOKER_TOKEN >/dev/null; then exit 90; fi
  case "$1" in
    billing) echo "${BILLING_RESULT:-true}"; return "${BILLING_RC:-0}" ;;
    config) echo "${ACTIVE_PROJECT:-test-project}"; return "${CONFIG_RC:-0}" ;;
    projects) echo "test-project" ;;
    *) exit 93 ;;
  esac
}
git() { echo git >>calls; exit 94; }
curl() { echo curl >>calls; exit 95; }
bq() { echo bq >>calls; exit 96; }
python_stub() {
  if [[ "$*" == *"/resource_names.py" ]]; then
    echo "assistant toolbox migration toolbox-dispatch"
    return 0
  fi
  echo "python $* ${CLOUD_APPROVED_ACTION:-none}" >>calls
}
bash() {
  echo "child $* ${CLOUD_OPERATION_ACTIVE:-none} ${CLOUD_APPROVED_PROJECT:-none}" \
    "${CLOUD_APPROVED_ACTION:-none}" >>calls
  if [[ "${CLOUD_OPERATION_ACTIVE:-}" == true ]]; then
    [[ "$(printenv CLOUD_OPERATION_ACTIVE)" == true ]]
    [[ "$(printenv CLOUD_APPROVED_PROJECT)" == test-project ]]
    [[ "$(printenv CLOUD_APPROVED_ACTION)" == "$ACTION" ]]
  fi
}
"""


def invoke(tmp_path, name, args, overrides=""):
    # Only run the part below the common import. Never load an operator file.
    source = (ROOT / name).read_text(encoding="utf-8")
    body = source.split('common.sh"\n', 1)[1]
    assert 'source "' not in body
    script = STUBS + GUARD + "\n" + overrides + "\n" + body
    keys = ("PATH", "SYSTEMROOT", "TEMP", "TMP")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    args = args.split() if isinstance(args, str) else args
    result = subprocess.run(
        [BASH, "--noprofile", "--norc", "-s", "--", *args], input=script,
        cwd=tmp_path, text=True, capture_output=True, timeout=30, env=env,
    )
    path = tmp_path / "calls"
    return result, path.read_text().splitlines() if path.exists() else []


@pytest.mark.parametrize("name,args", [
    ("setup/datastream_setup.sh", "status"), ("setup/datastream_setup.sh", "pause"),
    ("setup/datastream_setup.sh", "start"), ("setup/datastream_setup.sh", "provision"),
    ("setup/dr_drill.sh", "ha-failover"), ("setup/dr_drill.sh", "pitr-restore"),
    ("setup/dr_drill.sh", "cleanup-restore"), ("setup/security_setup.sh", ""),
    ("setup/monitoring.sh", "apply"), ("setup/provision.sh", ""),
    ("setup/deploy.sh", "build"), ("setup/deploy.sh", "analytics"),
    ("cleanup/teardown_platform.sh", ""),
])
def test_other_action_cannot_authorize_child(tmp_path, name, args):
    result, calls = invoke(tmp_path, name, args)
    assert result.returncode == 1 and "Cloud operation" in result.stderr
    assert calls == []


@pytest.mark.parametrize("name,args,approval", [
    ("setup/provision.sh", "", "full"), ("setup/monitoring.sh", "apply", "full"),
    ("setup/monitoring.sh", "apply", "resume"), ("cleanup/teardown_platform.sh", "", "cleanup"),
    ("setup/security_setup.sh", "", "provision"), ("setup/security_setup.sh", "", "full"),
])
def test_approved_parent_allows_only_required_child_steps(tmp_path, name, args, approval):
    result, calls = invoke(
        tmp_path, name, args,
        f"CLOUD_APPROVED_ACTION={approval} ENABLE_CMEK=false ENABLE_VPC_SC=false",
    )
    if name == "setup/security_setup.sh":
        assert result.returncode == 0 and not calls
    else:
        assert result.returncode == 91 and calls == ["preflight"]


@pytest.mark.parametrize("override", [
    "CLOUD_OPERATION_ACTIVE=false", "unset CLOUD_APPROVED_PROJECT", "CLOUD_APPROVED_PROJECT=other",
    "ENABLE_BILLABLE_OPERATIONS=false",
    "BILLING_ACK=NOT_ACKNOWLEDGED", "unset CLOUD_APPROVED_ACTION",
    "GOOGLE_CLOUD_PROJECT=other",
])
def test_missing_or_stale_approval_cannot_use_matching_action(tmp_path, override):
    result, calls = invoke(
        tmp_path, "setup/datastream_setup.sh", "status",
        "CLOUD_APPROVED_ACTION=cdc-status\n" + override,
    )
    assert result.returncode == 1 and not calls


@pytest.mark.parametrize("action,child", [
    ("cdc-status", "fixture/datastream_setup.sh status"),
    ("cleanup", "fixture/../cleanup/teardown_platform.sh"),
    ("monitoring-apply", "fixture/monitoring.sh apply"),
    ("dr-ha", "fixture/dr_drill.sh ha-failover"), ("resume", "fixture/deploy.sh resume"),
    ("full", "fixture/deploy.sh full"), ("security", "fixture/security_setup.sh"),
])
def test_wrapper_exports_scoped_approval_only_after_checks(tmp_path, action, child):
    result, calls = invoke(tmp_path, "setup/cloud_operations.sh", action)
    assert result.returncode == 0, result.stderr
    assert calls == ["gcloud billing", "gcloud config", f"child {child} true test-project {action}"]


@pytest.mark.parametrize("override,expected", [
    ("ENABLE_BILLABLE_OPERATIONS=false", []), ("BILLING_ACK=NOT_ACKNOWLEDGED", []),
    ("BILLING_RESULT=false", ["gcloud billing"]), ("BILLING_RC=1", ["gcloud billing"]),
    ("ACTIVE_PROJECT=other", ["gcloud billing", "gcloud config"]),
    ("CONFIG_RC=1", ["gcloud billing", "gcloud config"]),
])
def test_cdc_status_rejects_missing_approval_and_lookup_failures(tmp_path, override, expected):
    result, calls = invoke(tmp_path, "setup/cloud_operations.sh", "cdc-status", override)
    assert result.returncode != 0 and calls == expected


@pytest.mark.parametrize("name,args", [
    ("setup/deploy.sh", ""), ("setup/deploy.sh", "unknown"),
    ("setup/cloud_operations.sh", "runtime-promote missing"),
    ("setup/cloud_operations.sh", "rollback"),
    ("setup/cloud_operations.sh", "cdc-reconcile incomplete"),
    ("setup/cloud_operations.sh", "load --execute"),
    ("setup/cloud_operations.sh", ["full", ""]),
    ("setup/monitoring.sh", "plam"), ("setup/dr_drill.sh", "ha-failover extra"),
    ("setup/datastream_setup.sh", "status extra"), ("cleanup/teardown_platform.sh", "plan"),
])
def test_unsupported_or_missing_action_cannot_fall_through_to_cloud(tmp_path, name, args):
    result, calls = invoke(tmp_path, name, args)
    assert result.returncode == 2 and not calls


@pytest.mark.parametrize("name,args", [
    ("setup/cloud_operations.sh", "plan"), ("setup/cloud_operations.sh", "cdc-plan"),
    ("setup/cloud_operations.sh", "monitoring-plan"), ("setup/cloud_operations.sh", "dr-plan"),
    ("setup/datastream_setup.sh", ""), ("setup/monitoring.sh", ""),
])
def test_plan_paths_remain_offline(tmp_path, name, args):
    result, calls = invoke(tmp_path, name, args, "ENABLE_BILLABLE_OPERATIONS=false")
    assert result.returncode == 0, result.stderr
    assert calls and all(line.startswith(("python ", "child ")) for line in calls)
    if name == "setup/cloud_operations.sh":
        assert all(line.endswith(" none") for line in calls)


@pytest.mark.parametrize("action", ["suspend", "cost-status"])
def test_shutdown_and_cost_inspection_still_require_project_access(tmp_path, action):
    result, calls = invoke(
        tmp_path, "setup/deploy.sh", action,
        "ENABLE_BILLABLE_OPERATIONS=false ENVIRONMENT=production COST_PROFILE=lean\n"
        "validate_config() { exit 99; }",
    )
    assert result.returncode == 92 and calls == ["project-access"]


@pytest.mark.parametrize(("args", "expected"), [
    ("suspend", "suspend/"), ("suspend first-install", "suspend/first-install"),
    ("suspend other", None), ("suspend first-install extra", None),
    ("cost-status first-install", None),
])
def test_first_install_scope_is_explicit_before_project_access(tmp_path, args, expected):
    result, calls = invoke(
        tmp_path, "setup/deploy.sh", args,
        'verify_operation() { echo "$1/$CLOUD_OPERATION_TARGET" >>calls; return 1; }',
    )
    assert result.returncode
    assert calls == ([expected] if expected else [])


def test_shutdown_fails_closed_on_failed_project_lookup_with_stdout(tmp_path):
    start = COMMON.index("preflight_project_access() {")
    preflight = COMMON[start:COMMON.index("secret_version() {")]
    result, calls = invoke(
        tmp_path, "setup/deploy.sh", "suspend", preflight + "\nCONFIG_RC=1",
    )
    assert result.returncode == 1
    assert calls == ["gcloud projects", "gcloud config"]


@pytest.mark.parametrize("assignment", [
    "CLOUD_OPERATION_ACTIVE=true", "CLOUD_APPROVED_ACTION=cleanup", "CLOUD_APPROVED_PROJECT=other",
    "ROLLOUT_BASELINE_SHA256=other", "ROLLOUT_CHANGE_SHA256=other", "SHUTDOWN_DRAIN_SHA256=new",
    "SHUTDOWN_UPTIME_NAME=projects/test-project/uptimeCheckConfigs/unapproved",
    "CDC_RESUME_RUN_ID=" + "a" * 32, "CDC_RESUME_LSN=1/AB",
    "APPROVED_JOB_SCOPE=test-project/privacy/retention", "CLOUD_RUN_JOB=privacy",
    "CLOUD_RUN_EXECUTION=privacy-1", "GITHUB_SHA=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "RELEASE_SHA=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "SMOKE_ID_TOKEN=forged",
    "ASSISTANT_INVOKER_TOKEN=forged",
    "STAGING_SMOKE_ID_TOKEN=forged", "CLOUD_OPERATION_TARGET=other",
    "CLOUD_APPROVAL_SHA256=new", "ANALYTICS_OPERATION=promote", "ANALYTICS_APPROVAL_SHA256=new",
    "CLEANUP_INVENTORY_SHA256=new", "LOAD_INVENTORY_SHA256=new",
])
def test_configuration_cannot_issue_or_change_approval(tmp_path, assignment):
    block = COMMON[
        COMMON.index("protected_operation_keys=("):COMMON.index("unset protected_operation_keys")
    ]
    assert 'source "${ENV_FILE}"' in block
    fixture = block.replace('source "${ENV_FILE}"', assignment)
    result, calls = invoke(
        tmp_path, "setup/cloud_operations.sh", "plan",
        "unset CLOUD_OPERATION_ACTIVE SMOKE_ID_TOKEN ASSISTANT_INVOKER_TOKEN\n" + fixture,
    )
    assert result.returncode == 1 and "Cloud operation markers" in result.stderr
    assert not calls


@pytest.mark.parametrize("bad", ["", "missing", "unapproved", "percent", "run", "legacy"])
def test_promotion_wrapper_checks_full_stage_shape_before_contact(tmp_path, bad):
    for kind in ("change", "baseline", "load", "cleanup", "restore", "probe"):
        if bad != "missing" or kind != "load":
            (tmp_path / f"{kind}.json").write_text("{}")
    hashes = f"ROLLOUT_BASELINE_SHA256={'a' * 64} ROLLOUT_CHANGE_SHA256={'b' * 64}"
    values = {
        "run": ". -1 25", "percent": ". 22 10", "legacy": "probe.json restore.json",
    }.get(bad, ". 22 25")
    result, calls = invoke(
        tmp_path, "setup/cloud_operations.sh", "runtime-promote " + values,
        hashes if bad != "unapproved" else "unset ROLLOUT_CHANGE_SHA256",
    )
    if bad:
        assert result.returncode and calls == []
    else:
        assert result.returncode == 0, result.stderr
        assert calls[-1] == "child fixture/deploy.sh runtime-promote . 22 25 true " \
            "test-project runtime-promote"


@pytest.mark.parametrize("environment,profile", [
    ("production", "demo"), ("production", "lean"), ("demo", "production"),
    ("staging", "production"), ("production", "staging"), ("staging", "lean"),
    ("Production", "production"), ("STAGING", "staging"), ("production", "Production"),
    ("Staging", "demo"), ("production ", "demo"),
])
def test_private_profile_mismatch_stops_before_provider(tmp_path, environment, profile):
    validators = COMMON[COMMON.index("require_boolean() {"):COMMON.index("preflight() {")]
    result, calls = invoke(
        tmp_path, "setup/cloud_operations.sh", "provision",
        validators + f"\nENVIRONMENT='{environment}' COST_PROFILE={profile}",
    )
    assert result.returncode and "ENVIRONMENT and COST_PROFILE" in result.stderr
    assert not calls


@pytest.mark.parametrize("environment,profile", [
    ("production", "production"), ("staging", "staging"), ("demo", "demo"), ("demo", "lean"),
])
def test_matching_private_and_nonproduction_profiles(tmp_path, environment, profile):
    start = COMMON.index("validate_release_profile() {")
    check = COMMON[start:COMMON.index("validate_config() {")]
    result, calls = invoke(
        tmp_path, "setup/cloud_operations.sh", "plan",
        check + f"\nENVIRONMENT={environment} COST_PROFILE={profile}\nvalidate_release_profile",
    )
    assert result.returncode == 0, result.stderr
    assert not any(command.startswith("gcloud ") for command in calls)


@pytest.mark.parametrize("override", [
    "COST_PROFILE=staging",
    "PROJECT_ID=BAD/PROJECT",
    "ENVIRONMENT=production AUTH_MODE=disabled",
    "ANALYTICS_BACKEND=native ENABLE_DATASTREAM=false",
    "ALLOYDB_IP_TYPE=public",
    "ENABLE_ALLOYDB_READ_POOL=true ANALYTICS_ALLOYDB_INSTANCE=primary ALLOYDB_READ_POOL=pool",
])
def test_config_drift_and_unsupported_profile_fail_before_gcloud(tmp_path, override):
    start = COMMON.index("require_boolean() {")
    validators = COMMON[start:COMMON.index("preflight() {")]
    base = r"""
APP_MODE=full ANALYTICS_BACKEND=federated ENABLE_DATASTREAM=false
ANALYTICS_MAX_RANGE_DAYS=90 ANALYTICS_QUERY_TIMEOUT_SECONDS=30
ANALYTICS_MAX_BYTES_BILLED=1073741824 TAXONOMY_VERSION=taxonomy_v1
AUTH_MODE=identity_platform ENVIRONMENT=demo COST_PROFILE=demo
DEFAULT_TENANT_ID=11111111-1111-4111-8111-111111111111
DEMO_SUBJECT_ID=22222222-2222-4222-8222-222222222222
LOAD_TEST_TENANT_ID=11111111-1111-4111-8111-111111111111
LOAD_TEST_SUBJECT_ID=22222222-2222-4222-8222-222222222222
ALLOYDB_CLUSTER=cluster DR_RESTORE_CLUSTER=cluster-dr-restore
DR_RESTORE_INSTANCE=dr-primary ALLOYDB_REGION=nowhere ALLOYDB_IP_TYPE=private
ALLOYDB_AVAILABILITY_TYPE=ZONAL ALLOYDB_ACTIVATION_POLICY=NEVER
ALLOYDB_INSTANCE=primary ALLOYDB_READ_POOL=pool ANALYTICS_ALLOYDB_INSTANCE=primary
ENABLE_ALLOYDB_READ_POOL=false ALLOYDB_READ_POOL_NODE_COUNT=1
LOAD_TEST_P95_LIMIT_SECONDS=5 LOAD_TEST_P99_LIMIT_SECONDS=10
LOAD_TEST_MAX_ERROR_RATE_PERCENT=1 LOAD_TEST_FIXTURE_EVENTS=1000000
BOOTSTRAP_IDP_SUBJECT=real-uid ENABLE_IDENTITY_CONTROLLED_REGISTRATION=false
IDENTITY_PASSWORD_MIN_LENGTH=12 IDENTITY_PASSWORD_MAX_LENGTH=128
ASSISTANT_MEMORY=512Mi TOOLBOX_MEMORY=512Mi MIGRATION_MEMORY=512Mi
UPTIME_CHECK_PERIOD_MINUTES=5 BUDGET_THRESHOLD_FRACTIONS=0.5,0.8,1.0
GOOGLE_GENAI_USE_VERTEXAI=true SEED_DEMO=false SKIP_EXISTING_IMAGES=true
ENABLE_MONITORING=false ENABLE_UPTIME_CHECK=false ENABLE_LOG_METRICS=false
ALLOW_ALLOYDB_RESIZE=false EXCLUDE_HEALTH_CHECK_LOGS=false
AUTO_SUSPEND_AFTER_DEPLOY=true ENABLE_STRUCTURED_LOGGING=true
ENABLE_REQUEST_LOGGING=false ENABLE_SCHEDULED_LIFECYCLE=false
ENABLE_CMEK=false ENABLE_VPC_SC=false ENABLE_BILLABLE_OPERATIONS=true
MONITORING_REQUIRE_NOTIFICATION_CHANNELS=false ENABLE_SCHEDULED_PRIVACY=false
ASSISTANT_MIN_INSTANCES=0 ASSISTANT_MAX_INSTANCES=1 ASSISTANT_CPU=1
ASSISTANT_CONCURRENCY=10 ASSISTANT_TIMEOUT_SECONDS=60
TOOLBOX_MIN_INSTANCES=0 TOOLBOX_MAX_INSTANCES=1 TOOLBOX_CPU=1
TOOLBOX_CONCURRENCY=10 TOOLBOX_TIMEOUT_SECONDS=60 MIGRATION_CPU=1 MIGRATION_TIMEOUT_SECONDS=60
ROUTER_MAX_OUTPUT_TOKENS=512 SPECIALIST_MAX_OUTPUT_TOKENS=512
ANALYTICS_MAX_OUTPUT_TOKENS=512 ARTIFACT_KEEP_COUNT=3 ARTIFACT_RETENTION_DAYS=7
DR_RTO_TARGET_SECONDS=900 DR_RPO_TARGET_SECONDS=300
PRIVACY_BATCH_SIZE=100 PRIVACY_MAX_BATCHES=5 DATASTREAM_DB_PORT=5432
DATASTREAM_DATA_FRESHNESS_SECONDS=300 ALLOYDB_STATE_TIMEOUT_SECONDS=300
EMBEDDING_MODEL=gemini-embedding-2 EMBEDDING_DIMENSIONS=3072 MONITORING_ALIGNMENT_SECONDS=300
MONITORING_5XX_REQUESTS_PER_SECOND_THRESHOLD=5 MONITORING_P95_LATENCY_MS=2000
MONITORING_ALLOYDB_CONNECTION_THRESHOLD=80 MONITORING_ALLOYDB_CPU_THRESHOLD_PERCENT=70
DEFAULT_PAGE_SIZE=20 AGENT_CONTEXT_MAX_EVENTS=64
VPC_SC_MODE=dry-run
"""
    result, calls = invoke(
        tmp_path, "setup/cloud_operations.sh", "cdc-status",
        validators + "\n" + base + "\n" + override,
    )
    assert result.returncode != 0
    assert all(not line.startswith(("gcloud ", "child ", "curl ", "bq ")) for line in calls)


@pytest.mark.parametrize("name,args", [
    ("setup/cloud_operations.sh", "cdc-status"),
    ("setup/deploy.sh", "suspend"),
])
def test_missing_cli_dependency_fails_before_cloud_calls(tmp_path, name, args):
    start = COMMON.index("require_command() {")
    require_cmd = COMMON[start:COMMON.index("require_cloud_approval() {")]
    preflight_start = COMMON.index("preflight_project_access() {")
    preflight_access = COMMON[preflight_start:COMMON.index("secret_version() {")]
    overrides = (
        require_cmd + "\n" + preflight_access
        + "\nPATH=\nunset -f gcloud bq curl\n"
    )
    result, calls = invoke(tmp_path, name, args, overrides)
    assert result.returncode == 1
    assert "not found" in result.stderr
    assert calls == []


@pytest.mark.parametrize("action", ["full", "verify", "promote"])
def test_incomplete_smoke_credentials_reject_before_side_effects(tmp_path, action):
    result, calls = invoke(
        tmp_path, "setup/deploy.sh", action,
        f"CLOUD_APPROVED_ACTION={action} AUTH_MODE=identity_platform\nunset SMOKE_ID_TOKEN",
    )
    assert result.returncode == 1
    assert "SMOKE_ID_TOKEN" in result.stderr
    assert calls == []


def test_unexpected_public_toolbox_blocks_verification(tmp_path):
    deploy = (ROOT / "setup/deploy.sh").read_text(encoding="utf-8")
    fn = deploy[deploy.index("verify_candidate() {"):deploy.index("promote() {")]
    script = STUBS + r"""
APP_MODE=full AUTH_MODE=disabled VERIFIED_REVISION=""
ASSISTANT_SA=app@test-project.iam.gserviceaccount.com TOOLBOX_SERVICE_NAME=toolbox
candidate_target() { echo "assistant-001 https://candidate---assistant.run.app"; }
gcloud() {
  echo "gcloud $*" >>calls
  if [[ "$1 $2 $3" == "run services describe" ]]; then echo "https://toolbox.run.app"; return; fi
  exit 93
}
curl() {
  echo "curl $*" >>calls
  echo 200
}
""" + fn + "\nverify_candidate\n"
    result = subprocess.run(
        [BASH, "--noprofile", "--norc", "-s"], input=script, cwd=tmp_path,
        text=True, capture_output=True, timeout=15,
        env={k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ},
    )
    calls = (tmp_path / "calls").read_text().splitlines()
    assert result.returncode == 1
    assert "accepted unauthenticated traffic" in result.stderr
    assert all("print-identity-token" not in c for c in calls)


@pytest.mark.parametrize("app_mode,expected", [
    ("analytics_only", "requires APP_MODE=full"),
    ("full", "use runtime-promote with an approved stage bundle"),
])
def test_direct_production_promotion_reports_mode_requirement(tmp_path, app_mode, expected):
    result, calls = invoke(
        tmp_path, "setup/deploy.sh", "promote",
        "CLOUD_APPROVED_ACTION=promote ENVIRONMENT=production COST_PROFILE=production "
        f"APP_MODE={app_mode}",
    )
    assert result.returncode == 1 and expected in result.stderr
    assert not calls
    if app_mode == "analytics_only":
        assert "runtime-promote" not in result.stderr


def test_deploy_resumes_and_migrates_and_full_only_promotes_demo_or_lean(tmp_path):
    deploy = (ROOT / "setup/deploy.sh").read_text(encoding="utf-8")
    start = deploy.index("  deploy)\n")
    cases = deploy[start:deploy.index("  *)\n", start)]
    profile = deploy.split("is_private_release_profile() {", 1)[1].split("\n}", 1)[0]
    steps_body = deploy.split("deploy_application() {", 1)[1].split("\n}", 1)[0]
    for action, env_name, app_mode, expect_promote in [
        ("deploy", "demo", "full", False),
        ("full", "demo", "full", True),
        ("full", "lean", "full", True),
        ("full", "staging", "full", False),
        ("full", "production", "full", False),
        ("full", "production", "analytics_only", False),
    ]:
        log = tmp_path / f"side_effects_{action}_{env_name}_{app_mode}"
        script = f"""
set -euo pipefail
ACTION={action} ENVIRONMENT={env_name} COST_PROFILE={env_name} APP_MODE={app_mode}
SCRIPT_DIR=fixture PYTHON_BIN=python_stub AUTH_MODE=disabled
ENABLE_MONITORING=false AUTO_SUSPEND_AFTER_DEPLOY=false
is_private_release_profile() {{
{profile}
}}
deploy_application() {{
{steps_body}
}}
bash() {{ echo "bash $*" >>"{log}"; }}
python_stub() {{ echo "python $*" >>"{log}"; }}
build_images() {{ echo build_images >>"{log}"; }}
resume_alloydb() {{ echo resume_alloydb >>"{log}"; }}
run_migration() {{ echo run_migration >>"{log}"; }}
deploy_toolbox() {{ echo deploy_toolbox >>"{log}"; }}
ensure_bigquery_connection() {{ echo ensure_bigquery_connection >>"{log}"; }}
setup_analytics() {{ echo setup_analytics >>"{log}"; }}
deploy_assistant() {{ echo deploy_assistant >>"{log}"; }}
deploy_lifecycle_automation() {{ echo deploy_lifecycle_automation >>"{log}"; }}
deploy_privacy_job() {{ echo deploy_privacy_job >>"{log}"; }}
verify_candidate() {{ echo verify_candidate >>"{log}"; }}
promote() {{ echo promote >>"{log}"; }}
case "${{ACTION}}" in
{cases}
esac
"""
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
        result = subprocess.run(
            [BASH, "--noprofile", "--norc", "-s"], input=script, cwd=tmp_path,
            text=True, capture_output=True, timeout=15, env=env,
        )
        assert result.returncode == 0, result.stderr
        steps = log.read_text().splitlines()
        assert "ensure_bigquery_connection" not in steps
        first = steps.index("resume_alloydb")
        assert steps[first:first + 7] == [
            "resume_alloydb", "run_migration", "deploy_toolbox", "setup_analytics",
            "deploy_assistant", "deploy_lifecycle_automation", "deploy_privacy_job",
        ]
        assert ("promote" in steps) is expect_promote
        if action == "full" and env_name == "production":
            if app_mode == "analytics_only":
                assert "requires APP_MODE=full" in result.stdout
                assert "runtime-probe" not in result.stdout
                assert "runtime-promote" not in result.stdout
            else:
                assert "runtime-probe" in result.stdout
                assert "runtime-promote" in result.stdout
        if action == "full" and env_name == "staging":
            assert "staging-probe" in result.stdout
            assert "runtime-promote" not in result.stdout


def test_emergency_suspend_fails_closed_when_network_denied(tmp_path):
    start = COMMON.index("preflight_project_access() {")
    preflight = COMMON[start:COMMON.index("secret_version() {")]
    overrides = (
        preflight
        + "\ngcloud() { echo \"gcloud $1\" >>calls; return 1; }\n"
    )
    result, calls = invoke(
        tmp_path, "setup/deploy.sh", "suspend",
        "ENABLE_BILLABLE_OPERATIONS=false BILLING_ACK=NOT_ACKNOWLEDGED\n" + overrides,
    )
    assert result.returncode != 0
    assert calls == ["gcloud projects"]


@pytest.mark.parametrize("case", [
    "new", "unrelated", "old-service", "old-cluster", "service-denied", "cluster-denied",
    "api-denied", "hidden-cluster", "wrong-region", "invalid",
])
def test_provision_reconciles_prior_inventory_before_creation(tmp_path, case):
    import sys

    overrides = r"""
CLOUD_APPROVED_ACTION=provision
preflight() { :; }
export GOOGLE_CLOUD_PROJECT REGION=us-central1 ALLOYDB_REGION=us-central1 ALLOYDB_CLUSTER=db-main
export ASSISTANT_SERVICE_NAME TOOLBOX_SERVICE_NAME
gcloud() {
  echo "$1 $2" >>calls
  [[ "$*" == *"--project=test-project"* ]] || exit 95
  case "$1 $2" in
    "services list")
      if [[ "$scenario" == api-denied ]]; then return 88; fi
      if [[ "$scenario" != new && "$scenario" != hidden-cluster ]]; then
        printf '%s\n' run.googleapis.com alloydb.googleapis.com
      fi ;;
    "services enable") return 0 ;;
    "run services"|"alloydb clusters")
      [[ "$3" == list && "$*" == *"--region=us-central1"* ]] || exit 96
      case "$scenario $1" in
        "old-service run") echo '[{"metadata":{"name":"productivity-toolbox"}}]' ;;
        "service-denied run"|"cluster-denied alloydb") echo '[]'; return 89 ;;
        "old-cluster alloydb"|"hidden-cluster alloydb")
          prefix=projects/test-project/locations/us-central1/clusters
          echo "[{\"name\":\"$prefix/productivity-cluster\"}]" ;;
        "wrong-region alloydb")
          echo '[{"name":"projects/test-project/locations/other/clusters/db"}]' ;;
        "unrelated run") echo '[{"metadata":{"name":"productivity-other"}}]' ;;
        "invalid run") echo '{}' ;;
        *) echo '[]' ;;
      esac ;;
    *) exit 97 ;;
  esac
}
bash() { echo security >>calls; exit 92; }
"""
    fixture = (ROOT / "setup").as_posix()
    wrapper = (
        f"scenario={case}\nSCRIPT_DIR='{fixture}'\n"
        f"PYTHON_BIN='{Path(sys.executable).as_posix()}'"
    )
    result, calls = invoke(tmp_path, "setup/provision.sh", "", wrapper + overrides)
    if case in {"new", "unrelated"}:
        assert result.returncode == 92 and calls[-1] == "security", result.stderr
        assert calls.count("run services") == calls.count("alloydb clusters") == 1
    else:
        assert result.returncode and "security" not in calls, result.stderr
    assert ("services enable" in calls) == (case in {"new", "unrelated", "hidden-cluster"})


# Keep the deployed version selector in the test. The fake rejects any access
# to secret bytes and records even attempted writes in an isolated directory.
PROVISION_KEY = COMMON[
    COMMON.index("secret_version() {"):COMMON.index("ensure_secret_from_env() {")
]
PROVISION_KEY += r"""
CLOUD_APPROVED_ACTION=provision
preflight() { :; }
APP_MODE=full ENVIRONMENT=staging COST_PROFILE=staging
ADMIN_DB_SECRET=admin APP_DB_SECRET=app ANALYTICS_DB_SECRET=reports
PRIVACY_DB_SECRET=privacy CDC_DB_SECRET=cdc PSEUDONYMIZATION_SECRET=privacy-key
DISPATCH_DB_SECRET=dispatch IDENTITY_PLATFORM_WEB_API_KEY_SECRET=web-key
case "$scenario" in
  unset) unset IDENTITY_PLATFORM_WEB_API_KEY_SECRET ;;
  malformed) IDENTITY_PLATFORM_WEB_API_KEY_SECRET=invalid/name ;;
  flag) IDENTITY_PLATFORM_WEB_API_KEY_SECRET=--help ;;
  alias) IDENTITY_PLATFORM_WEB_API_KEY_SECRET=admin ;;
  qualified) APP_DB_SECRET=projects/test-project/secrets/web-key ;;
  dispatch) IDENTITY_PLATFORM_WEB_API_KEY_SECRET=dispatch ;;
  lookup|demo|disabled)
    ENVIRONMENT=demo COST_PROFILE=demo
    unset IDENTITY_PLATFORM_WEB_API_KEY_SECRET
    if [[ "$scenario" == lookup ]]; then APP_MODE=analytics_only; fi
    if [[ "$scenario" == disabled ]]; then AUTH_MODE=disabled; fi ;;
  full) CLOUD_APPROVED_ACTION=full ;;
esac
gcloud() {
  echo "$1 $2 $3" >>calls
  [[ "$*" == *"--project=test-project"* ]] || exit 97
  case "$1 $2" in
    "services list")
      if [[ "$scenario" == api-denied ]]; then echo "private diagnostic" >&2; return 88; fi
      if [[ "$scenario" != api-off ]]; then echo secretmanager.googleapis.com; fi ;;
    "secrets versions")
      [[ "$3" == list && "$4" == web-key && "$*" == *"--filter=state=ENABLED"* &&
         "$*" == *"--sort-by=~createTime"* && "$*" == *"--limit=1"* &&
         "$*" == *"--format=value(name.basename())"* ]] || exit 97
      case "$scenario" in
        missing) return 1 ;;
        denied) echo 9; echo "private diagnostic" >&2; return 88 ;;
        no-enabled) return 0 ;;
        invalid) echo latest ;;
        zero) echo 0 ;;
        ambiguous) printf '4\n7\n' ;;
        *) echo 7 ;;
      esac ;;
    "services enable") exit 92 ;;
    *) exit 97 ;;
  esac
}
bash() { echo security >>calls; exit 98; }
"""


@pytest.mark.parametrize("case,reason", [
    ("unset", "prepared web key"), ("malformed", "dedicated secret name"),
    ("flag", "dedicated secret name"), ("alias", "separate from all other secrets"),
    ("qualified", "separate from all other secrets"),
    ("dispatch", "separate from all other secrets"), ("api-off", "API enablement"),
    ("api-denied", "permission to list"), ("missing", "secret exists"),
    ("denied", "list its versions"), ("no-enabled", "enabled numeric"),
    ("invalid", "enabled numeric"), ("zero", "enabled numeric"), ("ambiguous", "enabled numeric"),
])
def test_web_key_problem_stops_provision_before_writes(tmp_path, case, reason):
    result, calls = invoke(tmp_path, "setup/provision.sh", "", f"scenario={case}\n" + PROVISION_KEY)
    assert result.returncode == 1 and reason in result.stderr, result.stderr
    assert "private diagnostic" not in result.stderr + result.stdout
    assert calls == ["services list --enabled"] + (
        ["secrets versions list"] if case in {
            "missing", "denied", "no-enabled", "invalid", "zero", "ambiguous",
        } else []
    )


@pytest.mark.parametrize("case", ["enabled", "full", "demo", "lookup", "disabled"])
def test_web_key_metadata_only_for_configured_exchange(tmp_path, case):
    result, calls = invoke(tmp_path, "setup/provision.sh", "", f"scenario={case}\n" + PROVISION_KEY)
    assert result.returncode == 92, result.stderr
    expected = ["services list --enabled"]
    if case in {"enabled", "full"}:
        expected.append("secrets versions list")
    assert calls[:-1] == expected and calls[-1].startswith("services enable ")


@pytest.mark.parametrize("registry_failure", ["none", "create", "policy"])
def test_fresh_registry_must_be_prepared_before_database_creation(tmp_path, registry_failure):
    # Exercise the actual creation and cleanup-policy steps with no provider.
    provision = (ROOT / "setup/provision.sh").read_text(encoding="utf-8")
    prefix = provision.index('if ! gcloud artifacts repositories describe "${AR_REPO}"')
    end = provision.index('if ! gcloud alloydb instances describe "${ALLOYDB_INSTANCE}"')
    assert provision.index("gcloud services enable") < prefix
    assert provision.index('grant_project_role "${BUILD_SERVICE_ACCOUNT}"') < prefix
    assert provision.index("gcloud alloydb clusters create") > prefix
    script = r"""
set -euo pipefail
PROJECT_ID=test-project REGION=us-central1 AR_REPO=repo RESOURCE_LABELS=test
ARTIFACT_RETENTION_DAYS=14 ARTIFACT_KEEP_COUNT=3 ALLOYDB_CLUSTER=cluster
ADMIN_DB_PASSWORD=inert VPC_NETWORK=network PSA_RANGE_NAME=range ENABLE_CMEK=false
gcloud() {
  echo "$1 $2 $3" >>calls
  [[ "$*" == *"--project=test-project"* ]] || exit 97
  case "$1 $2 $3" in
    "artifacts repositories describe"|"alloydb clusters describe") return 1 ;;
    "artifacts repositories create")
      [[ "$4" == repo && "$*" == *"--repository-format=docker"* &&
         "$*" == *"--location=us-central1"* ]] || exit 97
      [[ "$failure" != create ]] || exit 88 ;;
    "artifacts repositories set-cleanup-policies") [[ "$failure" != policy ]] || exit 88 ;;
    "alloydb clusters create") exit 92 ;;
    *) exit 97 ;;
  esac
}
"""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
    result = subprocess.run(
        [BASH, "--noprofile", "--norc", "-s"],
        input=script + f"\nfailure={registry_failure}\n" + provision[prefix:end],
        cwd=tmp_path, text=True, capture_output=True, timeout=30, env=env,
    )
    expected = ["artifacts repositories describe", "artifacts repositories create"]
    if registry_failure != "create":
        expected.append("artifacts repositories set-cleanup-policies")
    if registry_failure == "none":
        expected.extend(["alloydb clusters describe", "alloydb clusters create"])
    assert result.returncode == (92 if registry_failure == "none" else 88), result.stderr
    assert (tmp_path / "calls").read_text().splitlines() == expected


@pytest.mark.parametrize("failure", [
    "", "present", "legacy", "legacy-label", "denied", "interrupted", "public", "drift",
])
def test_private_bootstrap_requires_absence_and_readback(tmp_path, failure):
    import sys

    deploy = (ROOT / "setup/deploy.sh").read_text(encoding="utf-8")
    definitions = deploy[deploy.index("is_private_release_profile() {"):deploy.index(
        'if [[ "${ACTION}" == "promote"'
    )]
    start = deploy.index("assistant_revision() {")
    definitions += deploy[start:deploy.index("setup_analytics() {")]
    script = r"""
set -eo pipefail
ACTION=bootstrap-assistant PROJECT_ID=test-project REGION=us-central1
AUTH_MODE=identity_platform APP_MODE=full ENVIRONMENT=staging COST_PROFILE=staging
export ASSISTANT_MIN_INSTANCES=0 ASSISTANT_SERVICE_NAME=assistant TOOLBOX_SERVICE_NAME=toolbox
IDENTITY_PLATFORM_WEB_API_KEY_SECRET=web-key
secret_version() { echo 1; }
candidate_target() {
  if [[ "$failure" == drift ]]; then echo assistant-002; else echo assistant-001; fi
}
gcloud() {
  echo "$1 $2 $3" >>calls
  case "$1 $2 $3" in
    "run services list")
      if [[ "$failure" == denied ]]; then echo '[]'; return 1; fi
      if [[ "$failure" == present ]]; then echo '[{"metadata":{"name":"assistant"}}]'
      elif [[ "$failure" == legacy ]]; then
        echo '[{"metadata":{"name":"productivity-intelligence"}}]'
      elif [[ "$failure" == legacy-label ]]; then
        echo '[{"metadata":{"name":"app","labels":{"application":"productivity-intelligence"}}}]'
      else echo '[]'; fi ;;
    "run services describe")
      if [[ "$4" == toolbox ]]; then echo https://toolbox.run.app
      else
        echo '{"metadata":{"name":"assistant","generation":3},
          "status":{"observedGeneration":3,"conditions":[{"type":"Ready","status":"True"}],
          "traffic":[
          {"revisionName":"assistant-001","percent":100}]}}'
      fi ;;
    "run deploy assistant")
      [[ "$*" == *"--no-allow-unauthenticated"* && "$*" == *"--invoker-iam-check"* &&
         "$*" != *"--allow-unauthenticated"* && "$*" != *"--no-traffic"* ]] || exit 84
      [[ "$failure" != interrupted ]] ;;
    "run services get-iam-policy")
      if [[ "$failure" == public ]]; then
        echo '{"bindings":[{"role":"roles/run.invoker","members":["allUsers"]}]}'
      else echo '{"bindings":[]}'; fi ;;
    *) exit 90 ;;
  esac
}
"""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
    result = subprocess.run(
        [BASH, "--noprofile", "--norc", "-s"], timeout=30, capture_output=True, text=True,
        input=script + definitions + "\nbootstrap_assistant\n", cwd=tmp_path,
        env={**env, "failure": failure, "PYTHON_BIN": Path(sys.executable).as_posix(),
             "SCRIPT_DIR": (ROOT / "setup").as_posix()},
    )
    assert (result.returncode == 0) == (not failure), result.stderr
    steps = (tmp_path / "calls").read_text().splitlines()
    before_write = {"present", "denied", "legacy", "legacy-label"}
    assert steps.count("run deploy assistant") == int(failure not in before_write)
    assert ("[PRIVATE]" in result.stdout) == (not failure)
    if failure == "interrupted":
        assert "[PENDING]" in result.stderr and "run services get-iam-policy" not in steps


@pytest.mark.parametrize("action", ["resume", "provision", "cleanup", "suspend", "cost-status"])
def test_review_denial_has_zero_cli_calls(tmp_path, action):
    entry = "deploy" if action in {"suspend", "cost-status"} else "cloud_operations"
    result, calls = invoke(
        tmp_path, f"setup/{entry}.sh", action, "verify_operation() { return 1; }",
    )
    assert result.returncode and not calls


@pytest.mark.parametrize("action", ["deploy", "full"])
def test_reporting_approval_precedes_deployment(tmp_path, action):
    result, calls = invoke(
        tmp_path, "setup/deploy.sh", action,
        f"CLOUD_APPROVED_ACTION={action} ANALYTICS_OPERATION=promote\n"
        'python_stub() { echo "python $*" >>calls; return 1; }',
    )
    assert result.returncode and calls == ["python fixture/bigquery_setup.py --preflight-promotion"]


@pytest.mark.parametrize("scenario", ["safe", "conflict", "reserved", "unpinned"])
def test_rotation_is_a_separate_create_only_operation(tmp_path, scenario):
    import sys

    source = (ROOT / "setup/deploy.sh").read_text(encoding="utf-8")
    start = source.index("ensure_bigquery_connection() (")
    fn = source[start:source.index("assistant_revision() {")]
    script = r"""
set -euo pipefail
PROJECT_ID=test-project REGION=test-region ALLOYDB_CLUSTER=cluster ALLOYDB_DATABASE=db
ANALYTICS_ALLOYDB_INSTANCE=replica BIGQUERY_CONNECTION_ID=reporting_next
ANALYTICS_CONNECTION_USER=reporting_next ANALYTICS_CONNECTION_SECRET=reporting-next
ADMIN_DB_USER=postgres APP_DB_USER=app ANALYTICS_DB_USER=reader
PRIVACY_DB_USER=privacy CDC_DB_USER=cdc
ADMIN_DB_SECRET=admin APP_DB_SECRET=app ANALYTICS_DB_SECRET=reader
PRIVACY_DB_SECRET=privacy CDC_DB_SECRET=cdc PSEUDONYMIZATION_SECRET=pseudo
ANALYTICS_CONNECTION_SECRET_VERSION=4 ANALYTICS_OPERATION=shadow
if [[ "$scenario" == reserved ]]; then ANALYTICS_CONNECTION_USER=postgres; fi
if [[ "$scenario" == unpinned ]]; then ANALYTICS_CONNECTION_SECRET_VERSION=latest; fi
gcloud() {
  case "$1" in
    secrets)
      [[ "$4" == 4 && "$5" == --secret=reporting-next ]] || exit 82
      echo read >>calls
      printf fixture >"${7#--out-file=}" ;;
    auth) echo synthetic ;;
    projects) echo grant >>calls ;;
    *) exit 83 ;;
  esac
}
curl() {
  [[ "$*" == *"-X POST"* && "$*" == *"connectionId=reporting_next"* &&
     "$*" != *"synthetic"* && "$*" != *"PATCH"* ]] || exit 84
  read -r header
  [[ "$header" == "Authorization: Bearer synthetic" ]] || exit 85
  echo create >>calls
  [[ "$scenario" != conflict ]] || return 1
  echo '{"configuration":{"authentication":{"serviceAccount":"test@demo.gserviceaccount.com"}}}'
}
"""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
    if os.name == "nt":
        # Store Python can create a literal %SystemDrive% directory in the working
        # directory without this setting. Keep the cleanup assertion strict.
        env["SYSTEMDRIVE"] = Path(env["SYSTEMROOT"]).drive
    result = subprocess.run(
        [BASH, "--noprofile", "--norc", "-s"], timeout=30, capture_output=True, text=True,
        input=script + fn + "\nensure_bigquery_connection\n", cwd=tmp_path,
        env={**env, "scenario": scenario, "PYTHON_BIN": Path(sys.executable).as_posix(),
             "TMPDIR": tmp_path.as_posix()},
    )
    assert (result.returncode == 0) == (scenario == "safe"), result.stderr
    log = tmp_path / "calls"
    expected = {"safe": ["read", "create", "grant"], "conflict": ["read", "create"]}
    assert (log.read_text().splitlines() if log.exists() else []) == expected.get(scenario, [])
    assert not [p for p in tmp_path.iterdir() if p != log]


@pytest.mark.parametrize("stage", [True, False])
def test_probe_forwards_only_its_own_credentials(tmp_path, stage):
    action = "staging-probe" if stage else "runtime-probe"
    result, calls = invoke(tmp_path, "setup/cloud_operations.sh", action, r"""
export STAGING_SMOKE_ID_TOKEN=staging-user STAGING_ASSISTANT_INVOKER_TOKEN=staging-invoker
gcloud() {
  if env | grep -qE '(SMOKE_ID_TOKEN|ASSISTANT_INVOKER_TOKEN)='; then exit 77; fi
  echo "gcloud $1" >>calls
  if [[ "$1" == billing ]]; then echo true; else echo test-project; fi
}
python_stub() {
  if [[ "$3" == --check-evidence ]]; then
    if env | grep -qE '(SMOKE_ID_TOKEN|ASSISTANT_INVOKER_TOKEN)='; then exit 80; fi
    echo "check $2" >>calls
    return 0
  fi
  if [[ "$2" == setup.staging_probe ]]; then
    [[ "$(printenv STAGING_SMOKE_ID_TOKEN)" == staging-user ]]
    [[ "$(printenv STAGING_ASSISTANT_INVOKER_TOKEN)" == staging-invoker ]]
    if printenv SMOKE_ID_TOKEN || printenv ASSISTANT_INVOKER_TOKEN; then exit 78; fi
  else
    [[ "$2" == setup.candidate_probe ]]
    [[ "$(printenv SMOKE_ID_TOKEN)" == synthetic ]]
    [[ "$(printenv ASSISTANT_INVOKER_TOKEN)" == private ]]
    if printenv STAGING_SMOKE_ID_TOKEN || printenv STAGING_ASSISTANT_INVOKER_TOKEN; then
      exit 79
    fi
  fi
  echo "$2" >>calls
}
""")
    assert result.returncode == 0, result.stderr
    module = "setup.staging_probe" if stage else "setup.candidate_probe"
    assert calls == ["check " + module, "gcloud billing", "gcloud config", module]


@pytest.mark.parametrize("missing", ["SMOKE_ID_TOKEN", "ASSISTANT_INVOKER_TOKEN"])
def test_private_probe_missing_credential_has_no_provider_calls(tmp_path, missing):
    result, calls = invoke(
        tmp_path, "setup/cloud_operations.sh", "runtime-probe", f"unset {missing}"
    )
    assert result.returncode and not calls


@pytest.mark.parametrize("action", ["runtime-probe", "staging-probe"])
def test_unsafe_probe_destination_precedes_billing(tmp_path, action):
    result, calls = invoke(
        tmp_path, "setup/cloud_operations.sh", action, "python_stub() { return 2; }"
    )
    assert result.returncode == 2 and not calls


@pytest.mark.parametrize("script,action,code", [
    ("setup/cloud_operations.sh", "monitoring-validate", 1),
    ("setup/cloud_operations.sh", "monitoring-apply", 0),
    ("setup/monitoring.sh", "apply", 0),
])
def test_disabled_monitoring_stops_before_provider_calls(tmp_path, script, action, code):
    result, calls = invoke(
        tmp_path, script, action, "ENABLE_MONITORING=false CLOUD_APPROVED_ACTION=monitoring-apply",
    )
    assert result.returncode == code and not calls
    if code:
        assert "monitoring:disabled" in result.stderr
    else:
        assert "[SKIP]" in result.stdout
