"""Exercise shell gates with no operator configuration, credentials or cloud commands."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMMON = (ROOT / "setup/common.sh").read_text(encoding="utf-8")
GUARD = COMMON[COMMON.index("require_phase5() {"):COMMON.index("require_boolean() {")]
BASH = shutil.which("bash")
if os.name == "nt":
    BASH = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
pytestmark = pytest.mark.skipif(not BASH, reason="Bash is required for approval checks")


STUBS = r"""
set -euo pipefail
SCRIPT_DIR=fixture REPO_ROOT=. PROJECT_ID=test-project GOOGLE_CLOUD_PROJECT=test-project
ENABLE_BILLABLE_PHASE=true BILLING_ACK=I_ACKNOWLEDGE_GCP_CHARGES
PHASE5_ACTIVE=true PHASE5_APPROVED_PROJECT=test-project PHASE5_APPROVED_ACTION=other
AUTH_MODE=identity_platform ENVIRONMENT=demo COST_PROFILE=demo
REGION=nowhere AR_REPO=repo ASSISTANT_SERVICE_NAME=assistant TOOLBOX_SERVICE_NAME=toolbox
MIGRATION_JOB_NAME=migration
PYTHON_BIN=python_stub BQ_BIN=bq ANALYTICS_BACKEND=federated
DATASTREAM_STREAM=fake DATASTREAM_LOCATION=nowhere
export SMOKE_ID_TOKEN=synthetic
require_command() { :; }
validate_config() { :; }
preflight() { echo preflight >>calls; exit 91; }
preflight_project_access() { echo project-access >>calls; exit 92; }
gcloud() {
  echo "gcloud $1" >>calls
  if printenv SMOKE_ID_TOKEN >/dev/null; then exit 90; fi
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
python_stub() { echo "python $* ${PHASE5_APPROVED_ACTION:-none}" >>calls; }
bash() {
  echo "child $* ${PHASE5_ACTIVE:-none} ${PHASE5_APPROVED_PROJECT:-none}" \
    "${PHASE5_APPROVED_ACTION:-none}" >>calls
  if [[ "${PHASE5_ACTIVE:-}" == true ]]; then
    [[ "$(printenv PHASE5_ACTIVE)" == true ]]
    [[ "$(printenv PHASE5_APPROVED_PROJECT)" == test-project ]]
    [[ "$(printenv PHASE5_APPROVED_ACTION)" == "$ACTION" ]]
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
    ("cleanup/cleanup_all.sh", ""),
])
def test_other_action_cannot_authorize_child(tmp_path, name, args):
    result, calls = invoke(tmp_path, name, args)
    assert result.returncode == 1 and "Phase 5" in result.stderr
    assert calls == []


@pytest.mark.parametrize("name,args,approval", [
    ("setup/provision.sh", "", "full"), ("setup/monitoring.sh", "apply", "full"),
    ("setup/monitoring.sh", "apply", "resume"), ("cleanup/cleanup_all.sh", "", "cleanup"),
    ("setup/security_setup.sh", "", "provision"), ("setup/security_setup.sh", "", "full"),
])
def test_approved_parent_allows_only_required_child_steps(tmp_path, name, args, approval):
    result, calls = invoke(
        tmp_path, name, args,
        f"PHASE5_APPROVED_ACTION={approval} ENABLE_CMEK=false ENABLE_VPC_SC=false",
    )
    if name == "setup/security_setup.sh":
        assert result.returncode == 0 and not calls
    else:
        assert result.returncode == 91 and calls == ["preflight"]


@pytest.mark.parametrize("override", [
    "PHASE5_ACTIVE=false", "unset PHASE5_APPROVED_PROJECT", "PHASE5_APPROVED_PROJECT=other",
    "ENABLE_BILLABLE_PHASE=false", "BILLING_ACK=NOT_ACKNOWLEDGED", "unset PHASE5_APPROVED_ACTION",
    "GOOGLE_CLOUD_PROJECT=other",
])
def test_missing_or_stale_approval_cannot_use_matching_action(tmp_path, override):
    result, calls = invoke(
        tmp_path, "setup/datastream_setup.sh", "status",
        "PHASE5_APPROVED_ACTION=cdc-status\n" + override,
    )
    assert result.returncode == 1 and not calls


@pytest.mark.parametrize("action,child", [
    ("cdc-status", "fixture/datastream_setup.sh status"),
    ("cleanup", "fixture/../cleanup/cleanup_all.sh"),
    ("monitoring-apply", "fixture/monitoring.sh apply"),
    ("dr-ha", "fixture/dr_drill.sh ha-failover"), ("resume", "fixture/deploy.sh resume"),
    ("full", "fixture/deploy.sh full"), ("security", "fixture/security_setup.sh"),
])
def test_wrapper_exports_scoped_approval_only_after_checks(tmp_path, action, child):
    args = [action, ""] if action == "full" else [action]
    result, calls = invoke(tmp_path, "setup/phase5.sh", args)
    assert result.returncode == 0, result.stderr
    assert calls == ["gcloud billing", "gcloud config", f"child {child} true test-project {action}"]


@pytest.mark.parametrize("override,expected", [
    ("ENABLE_BILLABLE_PHASE=false", []), ("BILLING_ACK=NOT_ACKNOWLEDGED", []),
    ("BILLING_RESULT=false", ["gcloud billing"]), ("BILLING_RC=1", ["gcloud billing"]),
    ("ACTIVE_PROJECT=other", ["gcloud billing", "gcloud config"]),
    ("CONFIG_RC=1", ["gcloud billing", "gcloud config"]),
])
def test_cdc_status_rejects_missing_approval_and_lookup_failures(tmp_path, override, expected):
    result, calls = invoke(tmp_path, "setup/phase5.sh", "cdc-status", override)
    assert result.returncode != 0 and calls == expected


@pytest.mark.parametrize("name,args", [
    ("setup/deploy.sh", ""), ("setup/deploy.sh", "unknown"),
    ("setup/phase5.sh", "runtime-promote missing"), ("setup/phase5.sh", "rollback"),
    ("setup/phase5.sh", "cdc-reconcile incomplete"), ("setup/phase5.sh", "load --execute"),
    ("setup/monitoring.sh", "plam"), ("setup/dr_drill.sh", "ha-failover extra"),
    ("setup/datastream_setup.sh", "status extra"), ("cleanup/cleanup_all.sh", "plan"),
])
def test_unsupported_or_missing_action_cannot_fall_through_to_cloud(tmp_path, name, args):
    result, calls = invoke(tmp_path, name, args)
    assert result.returncode == 2 and not calls


@pytest.mark.parametrize("name,args", [
    ("setup/phase5.sh", "plan"), ("setup/phase5.sh", "cdc-plan"),
    ("setup/phase5.sh", "monitoring-plan"), ("setup/phase5.sh", "dr-plan"),
    ("setup/datastream_setup.sh", ""), ("setup/monitoring.sh", ""),
])
def test_plan_paths_remain_offline(tmp_path, name, args):
    result, calls = invoke(tmp_path, name, args, "ENABLE_BILLABLE_PHASE=false")
    assert result.returncode == 0, result.stderr
    assert calls and all(line.startswith(("python ", "child ")) for line in calls)
    if name == "setup/phase5.sh":
        assert all(line.endswith(" none") for line in calls)


@pytest.mark.parametrize("action", ["suspend", "cost-status"])
def test_shutdown_and_cost_inspection_still_require_project_access(tmp_path, action):
    result, calls = invoke(tmp_path, "setup/deploy.sh", action, "ENABLE_BILLABLE_PHASE=false")
    assert result.returncode == 92 and calls == ["project-access"]


def test_shutdown_fails_closed_on_failed_project_lookup_with_stdout(tmp_path):
    start = COMMON.index("preflight_project_access() {")
    preflight = COMMON[start:COMMON.index("secret_version() {")]
    result, calls = invoke(
        tmp_path, "setup/deploy.sh", "suspend", preflight + "\nCONFIG_RC=1",
    )
    assert result.returncode == 1
    assert calls == ["gcloud projects", "gcloud config"]


@pytest.mark.parametrize("assignment", [
    "PHASE5_ACTIVE=true", "PHASE5_APPROVED_ACTION=cleanup", "PHASE5_APPROVED_PROJECT=other",
    "ROLLOUT_BASELINE_SHA256=other", "ROLLOUT_CHANGE_SHA256=other", "SHUTDOWN_DRAIN_SHA256=new",
])
def test_configuration_cannot_issue_or_change_approval(tmp_path, assignment):
    block = COMMON[COMMON.index("phase5_scope=("):COMMON.index("unset phase5_scope")]
    assert 'source "${ENV_FILE}"' in block
    fixture = block.replace('source "${ENV_FILE}"', assignment)
    result, calls = invoke(tmp_path, "setup/phase5.sh", "plan", "unset PHASE5_ACTIVE\n" + fixture)
    assert result.returncode == 1 and "execution markers" in result.stderr
    assert not calls


@pytest.mark.parametrize("bad", ["", "missing", "unapproved", "percent", "run", "legacy"])
def test_promotion_wrapper_checks_full_stage_shape_before_contact(tmp_path, bad):
    for kind in ("change", "baseline", "load", "restore", "probe"):
        if bad != "missing" or kind != "load":
            (tmp_path / f"{kind}.json").write_text("{}")
    hashes = f"ROLLOUT_BASELINE_SHA256={'a' * 64} ROLLOUT_CHANGE_SHA256={'b' * 64}"
    values = {
        "run": ". -1 25", "percent": ". 22 10", "legacy": "probe.json restore.json",
    }.get(bad, ". 22 25")
    result, calls = invoke(
        tmp_path, "setup/phase5.sh", "runtime-promote " + values,
        hashes if bad != "unapproved" else "unset ROLLOUT_CHANGE_SHA256",
    )
    if bad:
        assert result.returncode and calls == []
    else:
        assert result.returncode == 0, result.stderr
        assert calls[-1] == "child fixture/deploy.sh runtime-promote . 22 25 true " \
            "test-project runtime-promote"
