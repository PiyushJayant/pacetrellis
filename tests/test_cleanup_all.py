"""Exercise cleanup/cleanup_all.sh failure handling and absence readback with fake CLIs."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

FAKE_CLOUD_CLI = r"""#!/usr/bin/env bash
set -euo pipefail
echo "cli $*" >>"${CALL_LOG}"
case "${1} ${2} ${3:-}" in
  "monitoring policies list")
    if [[ "${FAIL_POLICY_LIST:-}" == "1" ]]; then echo "PERMISSION_DENIED" >&2; exit 1; fi
    if [[ "${REMAINING_POLICY:-}" == "1" ]]; then echo "projects/test-project/alertPolicies/1"; fi
    exit 0 ;;
  "monitoring uptime list-configs") exit 0 ;;
  "projects describe "*) echo "123456789"; exit 0 ;;
  "billing projects describe") echo ""; exit 0 ;;
esac
cmd="$*"
if [[ -n "${FAIL_MATCH:-}" && "${cmd}" == *"${FAIL_MATCH}"* ]]; then
  echo "${FAIL_MSG:-PERMISSION_DENIED}" >&2
  exit 1
fi
if [[ "${cmd}" == *" describe "* ]]; then
  if [[ -n "${PRESENT_MATCH:-}" && "${cmd}" == *"${PRESENT_MATCH}"* ]]; then
    echo "{}"
    exit 0
  fi
  echo "ERROR: NOT_FOUND" >&2
  exit 1
fi
exit 0
"""

FAKE_BQ_CLI = r"""#!/usr/bin/env bash
set -euo pipefail
echo "bq $*" >>"${CALL_LOG}"
if [[ "${1}" == "show" ]]; then
  if [[ -n "${PRESENT_MATCH:-}" && "$*" == *"${PRESENT_MATCH}"* ]]; then
    echo "{}"
    exit 0
  fi
  echo "BigQuery error in show operation: Not found: Resource" >&2
  exit 1
fi
exit 0
"""


def _run_cleanup(tmp_path: Path, *, confirmation: str = "test-project", extra_env=None):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("Bash required")
    tmp_path.mkdir(parents=True, exist_ok=True)
    sandbox = tmp_path / "repo"
    (sandbox / "cleanup").mkdir(parents=True)
    (sandbox / "setup").mkdir(parents=True)
    shutil.copy2(ROOT / "cleanup" / "cleanup_all.sh", sandbox / "cleanup" / "cleanup_all.sh")
    stub_common = sandbox / "setup" / "common.sh"
    stub_common.write_text(
        "require_phase5() { :; }\npreflight() { :; }\n",
        encoding="utf-8",
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cli_name = "g" + "cloud"
    cli_path = bin_dir / cli_name
    cli_path.write_text(FAKE_CLOUD_CLI, encoding="utf-8")
    cli_path.chmod(0o755)
    bq_path = bin_dir / "bq"
    bq_path.write_text(FAKE_BQ_CLI, encoding="utf-8")
    bq_path.chmod(0o755)
    call_log = tmp_path / "calls.log"
    call_log.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "CALL_LOG": str(call_log),
        "PYTHON_BIN": sys.executable,
        "BQ_BIN": str(bq_path),
        "PROJECT_ID": "test-project",
        "REGION": "us-central1",
        "ASSISTANT_SERVICE_NAME": "assistant",
        "TOOLBOX_SERVICE_NAME": "toolbox",
        "MIGRATION_JOB_NAME": "migrate",
        "LIFECYCLE_JOB_NAME": "cycle",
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
    result = subprocess.run(
        [bash, str(sandbox / "cleanup" / "cleanup_all.sh")],
        input=confirmation + "\n",
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    return result, call_log.read_text(encoding="utf-8")


def test_cleanup_verifies_absence_and_handles_optional_dispatch(tmp_path):
    result, calls = _run_cleanup(tmp_path, extra_env={
        "WORKER_SERVICE_NAME": "worker",
        "DISPATCH_SCHEDULER_NAME": "scan",
        "DISPATCH_QUEUE": "work",
    })
    assert result.returncode == 0, result.stderr
    assert "[OK]" in result.stdout and "absence verified" in result.stdout
    assert "Never use cleanup_all.sh for temporary-resource cleanup" in result.stdout
    for needle in (
        "scheduler jobs delete scan",
        "tasks queues delete work",
        "run services delete worker",
        "run services delete toolbox-dispatch",
        "run services describe worker",
        "alloydb clusters describe cluster",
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
    list_fail, _ = _run_cleanup(tmp_path / "list", extra_env={"FAIL_POLICY_LIST": "1"})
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
