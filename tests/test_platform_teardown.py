"""Exercise cleanup/teardown_platform.sh failure handling and absence readback with fake CLIs."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from setup.teardown_inventory import (
    UPTIME,
    budget_for_project,
    configured_targets,
    monitoring_targets,
)

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT = "AAAAAA-BBBBBB-CCCCCC"
BUDGET = f"billingAccounts/{ACCOUNT}/budgets/ours"
POLICY = "Productivity Intelligence 5xx rate"
POLICY_ID = "projects/test-project/alertPolicies/1"
UPTIME_ID = "projects/test-project/uptimeCheckConfigs/abc"

STUB_COMMON = r"""
export PATH=/usr/bin:/bin
require_cloud_approval() { :; }
preflight() { :; }
gcloud() {
echo "cli $*" >>"${CALL_LOG}"
local cmd="$*"
if [[ -n "${FAIL_MATCH:-}" && "${cmd}" == *"${FAIL_MATCH}"* ]]; then
  echo "${FAIL_MSG:-PERMISSION_DENIED}" >&2
  return 1
fi
case "${1} ${2} ${3:-}" in
  "monitoring policies list")
    if [[ "${REMAINING_POLICY:-}" == 1 ]]; then
      echo "${POLICIES}"
    else
      echo "${CURRENT_POLICIES:-[]}"
    fi
    return 0 ;;
  "monitoring uptime list-configs") echo "${UPTIME_LIST:-[]}"; return 0 ;;
  "monitoring dashboards list") echo "${DASHBOARDS:-[]}"; return 0 ;;
  "scheduler jobs list") echo "${SCHEDULERS:-[]}"; return 0 ;;
  "run jobs list") echo "${RUN_JOBS:-[]}"; return 0 ;;
  "projects describe "*) echo "123456789"; return 0 ;;
  "billing projects describe") echo "${ACCOUNT}"; return 0 ;;
  "billing budgets list")
    if grep -q '^cli billing budgets delete' "${CALL_LOG}"; then
      echo "${BUDGETS_AFTER:-[]}"
    else
      echo "${BUDGETS:-[]}"
    fi
    return 0 ;;
  "projects get-iam-policy "*) echo "${IAM}"; return 0 ;;
  "logging sinks describe") echo "${SINK}"; return 0 ;;
  "services vpc-peerings list") echo "${PEERING:-[]}"; return 0 ;;
  "kms keys versions")
    if [[ "${4}" == list ]]; then
      if [[ "${5}" == --key=k1 ]]; then echo "${KMS:-[]}"; else echo '[]'; fi
    fi
    return 0 ;;
esac
if [[ "${cmd}" == *" describe "* ]]; then
  if [[ -n "${PRESENT_MATCH:-}" && "${cmd}" == *"${PRESENT_MATCH}"* ]]; then
    echo "{}"
    return 0
  fi
  echo "ERROR: NOT_FOUND" >&2
  return 1
fi
return 0
}

bq() {
echo "bq $*" >>"${CALL_LOG}"
if [[ "${1}" == "show" ]]; then
  if [[ -n "${PRESENT_MATCH:-}" && "$*" == *"${PRESENT_MATCH}"* ]]; then
    echo "{}"
    return 0
  fi
  if [[ -n "${BQ_ERROR:-}" ]]; then echo "${BQ_ERROR}" >&2; fi
  if [[ "${2}" == --connection ]]; then
    echo "BigQuery error in show operation: Not found: Connection test-project.us-central1.alloydb"
  else
    echo "BigQuery error in show operation: Not found: Dataset test-project:analytics"
  fi
  return 1
fi
return 0
}
"""


def _run_cleanup(tmp_path: Path, *, confirmation: str = "test-project", extra_env=None):
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    if not bash:
        pytest.skip("Bash required")
    assert bash
    tmp_path.mkdir(parents=True, exist_ok=True)
    sandbox = tmp_path / "repo"
    (sandbox / "cleanup").mkdir(parents=True)
    (sandbox / "setup").mkdir(parents=True)
    script = Path("cleanup/teardown_platform.sh")
    shutil.copy2(ROOT / script, sandbox / script)
    for module in (
        "teardown_inventory.py", "job_ownership.py", "monitoring_contract.py", "monitoring_spec.py",
        "monitoring_render.py",
    ):
        shutil.copy2(ROOT / "setup" / module, sandbox / "setup" / module)
    package = sandbox / "productivity_intelligence"
    package.mkdir()
    for module in ("__init__.py", "resource_names.py"):
        shutil.copy2(ROOT / package.name / module, package / module)
    (sandbox / "setup" / "__init__.py").touch()
    (sandbox / "setup" / "common.sh").write_text(STUB_COMMON, encoding="utf-8", newline="\n")
    call_log = tmp_path / "calls.log"
    call_log.write_text("", encoding="utf-8")
    env = {
        **{key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ},
        "PATH": os.pathsep.join([str(Path(bash).parents[1] / "usr/bin"), str(Path(bash).parent)]),
        "HOME": str(tmp_path),
        "TMPDIR": tmp_path.as_posix(),
        "CALL_LOG": call_log.as_posix(),
        "PYTHON_BIN": Path(sys.executable).as_posix(),
        "BQ_BIN": "bq",
        "ACCOUNT": ACCOUNT,
        "POLICIES": json.dumps([{"name": POLICY_ID, "displayName": POLICY}]),
        "IAM": '{"bindings":[]}',
        "SINK": '{"name":"_Default"}',
        "PROJECT_ID": "test-project",
        "REGION": "us-central1",
        "ASSISTANT_SERVICE_NAME": "assistant",
        "TOOLBOX_SERVICE_NAME": "toolbox",
        "MIGRATION_JOB_NAME": "migrate",
        "LIFECYCLE_JOB_PREFIX": "cycle",
        "PRIVACY_JOB_NAME": "privacy",
        "ALLOYDB_CLUSTER": "cluster",
        "BIGQUERY_DATASET": "analytics",
        "BIGQUERY_CONNECTION_ID": "alloydb",
        "AR_REPO": "repo",
        "ADMIN_DB_SECRET": "sec-admin",
        "APP_DB_SECRET": "sec-app",
        "ANALYTICS_DB_SECRET": "sec-analytics",
        "PRIVACY_DB_SECRET": "sec-privacy",
        "CDC_DB_SECRET": "sec-cdc",
        "PSEUDONYMIZATION_SECRET": "sec-pseudo",
        "DATASTREAM_STREAM": "stream",
        "DATASTREAM_SOURCE_PROFILE": "src",
        "DATASTREAM_DESTINATION_PROFILE": "dst",
        "DATASTREAM_PRIVATE_CONNECTION": "priv",
        "DATASTREAM_LOCATION": "us-central1",
        "ENABLE_CMEK": "false",
        "KMS_KEYRING": "kr",
        "KMS_ALLOYDB_KEY": "k1",
        "KMS_BIGQUERY_KEY": "k2",
        "KMS_SECRET_KEY": "k3",
        "ASSISTANT_SA": "a@test-project.iam.gserviceaccount.com",
        "TOOLBOX_SA": "t@test-project.iam.gserviceaccount.com",
        "MIGRATION_SA": "m@test-project.iam.gserviceaccount.com",
        "LIFECYCLE_SA": "l@test-project.iam.gserviceaccount.com",
        "PRIVACY_SA": "p@test-project.iam.gserviceaccount.com",
        "SCHEDULER_SA": "s@test-project.iam.gserviceaccount.com",
        "LIFECYCLE_ROLE_ID": "lifecycleRole",
        "BUDGET_NAME": "budget",
        "VPC_NETWORK": "vpc",
        "VPC_SUBNET": "subnet",
        "PSA_RANGE_NAME": "psa",
        "WORKER_SERVICE_NAME": "",
        "DISPATCH_SCHEDULER_NAME": "",
        "DISPATCH_QUEUE": "",
    }
    if extra_env:
        env.update(extra_env)
    resources = configured_targets(env)
    metrics, _, _ = monitoring_targets(resources, env["REGION"])
    plan = {
        "schema_version": 1,
        "operation": "full-platform-teardown",
        "run_id": "approved-01",
        "project": "test-project",
        "project_number": "123456789",
        "region": "us-central1",
        "billing_account": ACCOUNT,
        "resources": resources,
        "budget": BUDGET,
        "policies": {POLICY: POLICY_ID},
        "uptime": {UPTIME: UPTIME_ID},
        "kms_versions": (
            {k: ["1"] for k in ("k1", "k2", "k3")} if env["ENABLE_CMEK"] == "true" else {}
        ),
        "log_metrics": sorted(metrics),
        "dashboards": {},
    }
    approval = tmp_path / "inventory.json"
    approval.write_text(json.dumps(plan), encoding="utf-8")
    env["CLEANUP_INVENTORY_PATH"] = approval.as_posix()
    env.setdefault("CLEANUP_INVENTORY_SHA256", hashlib.sha256(approval.read_bytes()).hexdigest())
    result = subprocess.run(
        [bash, "--noprofile", "--norc", (sandbox / "cleanup" / "teardown_platform.sh").as_posix()],
        input=(confirmation + "\n").encode(),
        env=env,
        capture_output=True,
        timeout=90,
        check=False,
    )
    return subprocess.CompletedProcess(
        result.args, result.returncode, result.stdout.decode(), result.stderr.decode()
    ), call_log.read_text(encoding="utf-8")


def test_unowned_run_job_blocks_every_delete_including_valid_scheduler(tmp_path):
    scheduler = "projects/test-project/locations/us-central1/jobs/cycle-resume"
    spec = {
        "serviceAccountName": "other@test-project.iam.gserviceaccount.com",
        "containers": [{"env": [
            {"name": "APPROVED_JOB_SCOPE", "value": "test-project/cycle-resume/resume"},
        ]}],
    }
    result, calls = _run_cleanup(tmp_path, extra_env={
        "SCHEDULERS": json.dumps([{
            "name": scheduler,
            "httpTarget": {
                "httpMethod": "POST", "uri": f"https://run.googleapis.com/v2/{scheduler}:run",
                "oauthToken": {"serviceAccountEmail": "s@test-project.iam.gserviceaccount.com"},
            },
        }]),
        "RUN_JOBS": json.dumps([{
            "metadata": {"name": "cycle-resume"},
            "spec": {"template": {"spec": {"template": {"spec": spec}}}},
        }]),
    })
    assert result.returncode != 0
    assert "run jobs list" in calls
    assert "ownership could not be verified" in result.stderr
    assert " delete " not in calls


def test_cleanup_verifies_absence_and_handles_optional_dispatch(tmp_path):
    result, calls = _run_cleanup(tmp_path, extra_env={
        "WORKER_SERVICE_NAME": "worker",
        "DISPATCH_SCHEDULER_NAME": "scan",
        "DISPATCH_QUEUE": "work",
        "DISPATCH_URL": "https://worker.run.app",
        "DISPATCH_SCHEDULER_SA": "scanner@test-project.iam.gserviceaccount.com",
        "SCHEDULERS": json.dumps([{
            "name": "projects/test-project/locations/us-central1/jobs/scan",
            "httpTarget": {
                "httpMethod": "POST", "uri": "https://worker.run.app/internal/scan",
                "oidcToken": {
                    "audience": "https://worker.run.app",
                    "serviceAccountEmail": "scanner@test-project.iam.gserviceaccount.com",
                },
            },
        }]),
    })
    assert result.returncode == 0, result.stderr
    assert "[OK]" in result.stdout and "absence verified" in result.stdout
    assert "Never use teardown_platform.sh for temporary-resource cleanup" in result.stdout
    for needle in (
        "scheduler jobs delete scan",
        "tasks queues delete work",
        "run services delete worker",
        "run services delete toolbox-dispatch",
        "run services describe worker",
        "alloydb clusters describe cluster",
        "datastream streams describe stream",
        "datastream connection-profiles describe src",
        "datastream connection-profiles describe dst",
        "datastream private-connections describe priv",
        "logging metrics describe productivity_mcp_failures",
        "logging metrics describe productivity_worker_expired_leases",
        "monitoring dashboards list",
        "iam service-accounts describe a@test-project.iam.gserviceaccount.com",
        "iam roles describe lifecycleRole",
        "compute addresses describe psa",
        "logging sinks describe _Default",
        "projects get-iam-policy test-project",
        "services vpc-peerings list",
    ):
        assert needle in calls


def test_cleanup_cancelled_confirmation_issues_zero_deletes(tmp_path):
    result, calls = _run_cleanup(tmp_path, confirmation="wrong-project")
    assert result.returncode == 1
    assert "Cleanup cancelled." in result.stdout
    assert "delete" not in calls and "[OK]" not in result.stdout


def test_cleanup_fails_nonzero_on_delete_error_and_never_prints_ok(tmp_path):
    result, calls = _run_cleanup(tmp_path, extra_env={
        "FAIL_MATCH": "run services delete assistant",
        "FAIL_MSG": "PERMISSION_DENIED",
    })
    assert result.returncode == 1
    assert "[OK]" not in result.stdout
    assert "run-service:assistant:delete_failed" in result.stderr
    # Continues cleaning remaining resources instead of masking or stopping early.
    assert "alloydb clusters delete cluster" in calls


def test_cleanup_treats_confirmed_not_found_as_absent(tmp_path):
    result, _ = _run_cleanup(tmp_path, extra_env={
        "FAIL_MATCH": "run services delete assistant",
        "FAIL_MSG": "ERROR: NOT_FOUND",
    })
    assert result.returncode == 0, result.stderr
    assert "[ABSENT] run-service:assistant" in result.stdout
    assert "[OK]" in result.stdout


def test_cleanup_fails_nonzero_on_failed_list_or_remaining_resource(tmp_path):
    list_fail, calls = _run_cleanup(
        tmp_path / "list", extra_env={"FAIL_MATCH": "monitoring policies list"}
    )
    assert " delete " not in calls
    assert list_fail.returncode == 1
    assert "[OK]" not in list_fail.stdout
    assert "monitoring-policies:list_failed" in list_fail.stderr

    still_here, _ = _run_cleanup(tmp_path / "present", extra_env={
        "PRESENT_MATCH": "alloydb clusters describe cluster",
    })
    assert still_here.returncode == 1
    assert "[OK]" not in still_here.stdout
    assert "alloydb-cluster:cluster:still_present" in still_here.stderr

    policy_left, _ = _run_cleanup(tmp_path / "policy", extra_env={"REMAINING_POLICY": "1"})
    assert policy_left.returncode == 1
    assert "[OK]" not in policy_left.stdout
    assert "monitoring-policies:still_present" in policy_left.stderr


def _budget(name=BUDGET, projects=("projects/123456789",)):
    return {"name": name, "displayName": "budget", "budgetFilter": {"projects": list(projects)}}


OTHER = _budget(BUDGET + "2", ("projects/different",))


def test_provisioning_preserves_other_projects_and_refuses_ambiguous_budgets():
    args = ACCOUNT, "test-project", "123456789", "budget"
    assert not budget_for_project([OTHER], *args)
    assert budget_for_project([OTHER, _budget()], *args) == BUDGET
    assert budget_for_project([_budget(projects=("projects/test-project",))], *args) == BUDGET
    for rows in (
        [_budget(), _budget(BUDGET + "2")],
        [_budget(projects=())],
        [_budget(projects=("projects/test-project", "projects/shared"))],
        [_budget(name="billingAccounts/WRONG/budgets/ours")],
    ):
        with pytest.raises(ValueError):
            budget_for_project(rows, *args)


@pytest.mark.parametrize("env", [
    {"ACCOUNT": ""},
    {"CLEANUP_INVENTORY_SHA256": "0" * 64},
    {"BUDGETS": "null"},
    {"BUDGETS": json.dumps([_budget(BUDGET + "changed")])},
    {"BUDGETS": json.dumps([_budget(), _budget(BUDGET + "2")])},
    {"BUDGETS": json.dumps([_budget(projects=("projects/different",))])},
    {"UPTIME_LIST": json.dumps([{"name": UPTIME_ID + "2", "displayName": UPTIME}])},
    {"CURRENT_POLICIES": json.dumps([{"name": POLICY_ID + "2", "displayName": POLICY}])},
    {"CURRENT_POLICIES": json.dumps([{
        "name": POLICY_ID + "2",
        "displayName": "Productivity Intelligence analytics replica CPU",
    }])},
    {"ENABLE_CMEK": "true", "KMS": '[{"state":"ENABLED","name":"unexpected"}]'},
])
def test_unapproved_inventory_stops_before_any_mutation(tmp_path, env):
    result, calls = _run_cleanup(tmp_path, extra_env=env)
    assert result.returncode == 1 and "[OK]" not in result.stdout
    for action in (" delete ", " destroy ", " update ", " remove-iam-policy-binding ", "bq rm "):
        assert action not in calls


def test_cleanup_deletes_only_approved_project_budget(tmp_path):
    result, calls = _run_cleanup(tmp_path, extra_env={
        "BUDGETS": json.dumps([OTHER, _budget()]),
        "BUDGETS_AFTER": json.dumps([OTHER]),
        "CURRENT_POLICIES": json.dumps([{
            "displayName": "Productivity Intelligence unrelated",
            "name": POLICY_ID + "2",
        }]),
    })
    assert result.returncode == 0, result.stderr
    assert calls.count("billing budgets list") == 2
    assert calls.count("billing budgets delete") == 1
    assert f"billing budgets delete ours --billing-account={ACCOUNT}" in calls
    assert "monitoring policies delete" not in calls


def test_denial_wrong_command_and_mixed_output_never_prove_absence(tmp_path):
    result, _ = _run_cleanup(tmp_path, extra_env={
        "FAIL_MATCH": "run services describe assistant",
        "FAIL_MSG": "ERROR: PERMISSION_DENIED: access denied (or it does not exist)",
        "BQ_ERROR": "WARNING: PERMISSION_DENIED",
    })
    assert result.returncode == 1 and "[OK]" not in result.stdout
    for label in (
        "run-service:assistant", "bigquery-dataset:analytics", "bigquery-connection:alloydb",
    ):
        assert label + ":readback_failed" in result.stderr


def test_incomplete_and_inconclusive_readback_blocks_success(tmp_path):
    result, calls = _run_cleanup(tmp_path, extra_env={
        "BUDGETS": json.dumps([_budget()]),
        "BUDGETS_AFTER": json.dumps([_budget()]),
        "FAIL_MATCH": "run services describe assistant",
        "FAIL_MSG": "ERROR: (gcloud.compute.networks.describe) NOT_FOUND: other resource",
        "SINK": '{"name":"_Default","exclusions":[{"name":"productivity-health-success"}]}',
        "PEERING": '[{"service":"servicenetworking.googleapis.com"}]',
        "IAM": json.dumps({"bindings": [{
            "role": "roles/aiplatform.user",
            "members": ["serviceAccount:a@test-project.iam.gserviceaccount.com"],
        }]}),
        "PRESENT_MATCH": "datastream streams describe stream",
        "ENABLE_CMEK": "true",
        "KMS": json.dumps([{"state": "ENABLED", "name": (
            "projects/test-project/locations/us-central1/keyRings/kr/cryptoKeys/k1/cryptoKeyVersions/1"
        )}]),
    })
    assert result.returncode == 1 and "[OK]" not in result.stdout
    assert "kms keys versions destroy 1 --key=k1" in calls
    for failure in (
        "billing-budgets:still_present", "datastream-stream:stream:still_present",
        "kms-k1:still_present", "iam:still_present", "sink:still_present",
        "peering:readback_failed", "run-service:assistant:readback_failed",
    ):
        assert failure in result.stderr
