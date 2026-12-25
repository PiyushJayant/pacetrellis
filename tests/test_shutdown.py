"""Exercise the real shutdown functions against a stateful CLI double only."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from setup import shutdown

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2030, 1, 7, 8, tzinfo=UTC)
CHECK = {
    "name": "projects/test-project/uptimeCheckConfigs/ping",
    "displayName": "PaceTrellis hosted liveness",
    "monitoredResource": {
        "type": "uptime_url", "labels": {"project_id": "test-project", "host": "assistant.run.app"},
    },
    "httpCheck": {"path": "/health", "port": 443, "useSsl": True, "validateSsl": True},
}
ENV = {
    "SCRIPT_DIR": (ROOT / "setup").as_posix(),
    "PYTHON_BIN": Path(sys.executable).as_posix(),
    "PROJECT_ID": "test-project", "GOOGLE_CLOUD_PROJECT": "test-project",
    "REGION": "us-central1", "ALLOYDB_REGION": "us-central1",
    "ALLOYDB_CLUSTER": "cluster", "ALLOYDB_INSTANCE": "primary", "ALLOYDB_READ_POOL": "pool",
    "ALLOYDB_STATE_TIMEOUT_SECONDS": "10", "ENABLE_ALLOYDB_READ_POOL": "false",
    "ASSISTANT_SERVICE_NAME": "assistant", "TOOLBOX_SERVICE_NAME": "toolbox",
    "SHUTDOWN_UPTIME_NAME": CHECK["name"], "UPTIME_BEFORE": json.dumps([CHECK]),
    "UPTIME_AFTER": "[]",
    "LIFECYCLE_JOB_PREFIX": "cycle", "PRIVACY_JOB_NAME": "privacy", "MIGRATION_JOB_NAME": "migrate",
    "WORKER_SERVICE_NAME": "worker", "DISPATCH_QUEUE": "work", "DISPATCH_SCHEDULER_NAME": "scan",
    "ENABLE_WORKFLOW_DISPATCH": "false", "ENVIRONMENT": "demo", "COST_PROFILE": "demo",
    "ENABLE_BILLABLE_OPERATIONS": "false", "BILLING_ACK": "NOT_ACKNOWLEDGED",
    "ALLOYDB_ACTIVATION_POLICY": "NEVER", "FAIL": "none",
}
EVIDENCE = {
    "observed_at": NOW.isoformat().replace("+00:00", "Z"), "schema_version": 1,
    "project": "test-project", "region": "us-central1", "scheduler": "scan", "queue": "work",
    "worker": "worker", "worker_revisions": ["worker-001"], "dispatch_toolbox": "toolbox-dispatch",
    "scheduler_paused": True, "queue_paused": True, "dispatch_disabled": True, "in_flight": 0,
    "active_writes": 0, "leases_reconciled": True,
}


def evidence(tmp_path, **changes):
    path = tmp_path / "drain.json"
    data = json.dumps({**EVIDENCE, **changes}).encode()
    path.write_bytes(data)
    return dict(ENV, SHUTDOWN_DRAIN_PATH=path.as_posix(),
                SHUTDOWN_DRAIN_SHA256=hashlib.sha256(data).hexdigest())


DOUBLE = r"""
set -euo pipefail
gcloud() {
  echo "$*" >>calls
  [[ "$*" == *"--project=test-project"* ]] || return 91
  if [[ "$*" == *"$FAIL"* ]]; then echo '[]'; return 92; fi
  local state role first name prefix=projects/test-project/locations/us-central1
  case "$1 $2 $3" in
    "run services list")
      if [[ -n "${INSTALL_SERVICES:-}" ]]; then
        if [[ -f inventory-seen && -n "${LATER_SERVICES:-}" ]]; then echo "$LATER_SERVICES"
        else echo "$INSTALL_SERVICES"; fi
        : >inventory-seen
        return 0
      fi
      echo '[{"metadata":{"name":"assistant"},"status":{"url":"https://assistant.run.app"}},
             {"metadata":{"name":"toolbox"}}'
      if [[ -n "$WORKER_SERVICE_NAME" ]]; then
        echo ',{"metadata":{"name":"worker"}},{"metadata":{"name":"toolbox-dispatch"}}'
      fi
      echo ']' ;;
    "scheduler jobs list")
      if [[ -n "${INSTALL_JOBS:-}" ]]; then echo "$INSTALL_JOBS"; return 0; fi
      first=true
      echo '['
      for name in scan cycle-resume cycle-suspend privacy-retention unrelated; do
        state=ENABLED
        if [[ -e paused-$name ]]; then state=PAUSED; fi
        if [[ "$first" != true ]]; then echo ,; fi
        printf '{"name":"%s/jobs/%s","state":"%s"}' "$prefix" "$name" "$state"
        first=false
      done
      echo ']' ;;
    "scheduler jobs pause") : >"paused-$4" ;;
    "scheduler jobs describe") [[ "$4" == cycle-resume ]] ;;
    "scheduler jobs resume") : >"resumed-$4" ;;
    "tasks queues list")
      state=RUNNING
      if [[ -e paused-work ]]; then state=PAUSED; fi
      printf '[{"name":"%s/queues/work","state":"%s"}]' "$prefix" "$state" ;;
    "tasks queues pause") : >"paused-$4" ;;
    "run services get-iam-policy")
      if [[ -e "$4-allUsers" && -e "$4-allAuthenticatedUsers" ]]; then
        echo '{"etag":"opaque"}'
      else
        echo '{"bindings":[{"role":"roles/run.invoker",
          "members":["allUsers","allAuthenticatedUsers"]}]}'
      fi ;;
    "run services remove-iam-policy-binding")
      for role in allUsers allAuthenticatedUsers; do
        if [[ "$*" == *"--member=$role "* ]]; then : >"$4-$role"; fi
      done ;;
    "run services describe")
      echo '{"metadata":{"name":"'"$4"'","generation":2,"annotations":'
      if [[ -e "updated-$4" ]]; then echo '{}'
      else echo '{"run.googleapis.com/minScale":"1",
        "run.googleapis.com/invoker-iam-disabled":"true"}'
      fi
      echo '},"status":{"observedGeneration":2,"traffic":['
      echo '{"revisionName":"'"$4"'-001","percent":100}]}}' ;;
    "run services update")
      [[ "$*" == *"--invoker-iam-check --min=0"* ]] || return 93
      : >"updated-$4" ;;
    "run revisions describe")
      name="$(echo "$4" | sed 's/-001$//')"
      printf '{"metadata":{"name":"%s","labels":{"serving.knative.dev/service":"%s"}}' "$4" "$name"
      echo ',"spec":{"containers":[{"env":[{"name":"ENABLE_WORKFLOW_DISPATCH",
        "value":"false"}]}]}}' ;;
    "run jobs executions") echo "${EXECUTIONS:-[]}" ;;
    "monitoring uptime list-configs")
      if [[ -e removed ]]; then echo "$UPTIME_AFTER"
      elif [[ -e observed && -n "${UPTIME_CHANGED:-}" ]]; then echo "$UPTIME_CHANGED"
      else : >observed; echo "$UPTIME_BEFORE"; fi ;;
    "monitoring uptime delete") [[ "$4" == ping ]] || return 94; : >removed ;;
    "alloydb clusters list")
      if [[ -n "${CLUSTERS:-}" ]]; then echo "$CLUSTERS"; return 0; fi
      echo "[{\"name\":\"$prefix/clusters/cluster\"}${EXTRA_CLUSTER:-}]" ;;
    "alloydb instances list")
      echo '['
      for name in primary pool; do
        printf '{"name":"%s/clusters/cluster/instances/%s",' "$prefix" "$name"
        if [[ -e "stopped-$name" ]]; then echo '"activationPolicy":"NEVER","state":"STOPPED"}'
        elif [[ "$name" == primary ]]; then echo '"activationPolicy":"ALWAYS","state":"STOPPED"}'
        else echo '"activationPolicy":"NEVER","state":"STOPPING"}'; fi
        if [[ "$name" == primary ]]; then
          if [[ "${NO_POOL:-}" == true ]]; then break; fi
          echo ,
        fi
      done
      echo ']' ;;
    "alloydb instances update") [[ "$*" == *"--activation-policy=NEVER"* ]] || return 95 ;;
    "alloydb instances describe") : >"stopped-$4"; echo STOPPED ;;
    *) return 96 ;;
  esac
}
"""


@pytest.mark.parametrize("override,expected", [
    ({}, ["check"]),
    ({"ENABLE_UPTIME_CHECK": "false"}, ["provision"]),
    ({"ENABLE_MONITORING": "false"}, ["provision"]),
    ({"AUTO_SUSPEND_AFTER_DEPLOY": "false"}, ["provision"]),
    ({"CHECK_STATUS": "0"}, ["check", "provision"]),
])
def test_full_checks_automatic_suspension_before_provisioning(tmp_path, override, expected):
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    if not bash:
        pytest.skip("Bash required")
    common = (ROOT / "setup/common.sh").read_text(encoding="utf-8")
    deploy = (ROOT / "setup/deploy.sh").read_text(encoding="utf-8")
    start = common.index("requires_existing_uptime() {")
    predicate = common[start:common.index("verify_operation() {", start)]
    full = deploy.split("  full)\n", 1)[1].split("    ;;", 1)[0]
    script = r"""
set -euo pipefail
ACTION=full
REPO_ROOT=.
SCRIPT_DIR=setup
PYTHON_BIN=check
check() {
  [[ "$*" == "-m setup.monitoring_apply --check-auto-suspend" ]] || exit 91
  echo check
  return "$CHECK_STATUS"
}
bash() {
  [[ "$*" == "setup/provision.sh" ]] || exit 92
  echo provision
  exit 0
}
""" + predicate + full
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-s"], input=script, cwd=tmp_path,
        env={**env, "ENABLE_MONITORING": "true", "ENABLE_UPTIME_CHECK": "true",
             "AUTO_SUSPEND_AFTER_DEPLOY": "true", "CHECK_STATUS": "93", **override},
        text=True, capture_output=True, timeout=30,
    )
    assert result.returncode == (93 if expected == ["check"] else 0), result.stderr
    assert result.stdout.splitlines() == expected


def run(tmp_path, action="suspend_application", confirmation="wrong-project", **changes):
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    if not bash:
        pytest.skip("Bash required")
    source = (ROOT / "setup/deploy.sh").read_text(encoding="utf-8")
    common = (ROOT / "setup/common.sh").read_text(encoding="utf-8")
    guard = "verify_operation() { :; }\n"
    guard += common[common.index("require_cloud_approval() {"):common.index("require_boolean() {")]
    start = source.index("is_private_release_profile() {")
    functions = source[start:source.index("\n}", start) + 2]
    functions += "\n" + source[source.index("wait_for_alloydb_state() {"):
                               source.index("resume_application() {")]
    assert "source " not in functions
    keys = ("PATH", "SYSTEMROOT", "TEMP", "TMP")
    env = {name: os.environ[name] for name in keys if name in os.environ}
    script = DOUBLE + guard + functions + "\n" + action + ' <<<"' + confirmation + '"\n'
    log = tmp_path / "calls"
    log.write_text("")
    # The subprocess checks real UTC. Collection can precede execution by over ten minutes.
    observed = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-s"],
        env={**env, **evidence(tmp_path, observed_at=observed), **changes}, input=script,
        cwd=tmp_path, text=True, capture_output=True, timeout=120,
    )
    return result, log.read_text()


def test_shutdown_requires_drain_after_pausing_and_converges_without_repeating_writes(tmp_path):
    paused, calls = run(tmp_path)
    assert paused.returncode and "Drain work" in paused.stderr, paused.stderr
    assert calls.index("scheduler jobs pause scan") < calls.index("tasks queues pause work")
    assert "pause unrelated" not in calls and "alloydb " not in calls
    for name in ("cycle-resume", "cycle-suspend", "privacy-retention"):
        assert "scheduler jobs pause " + name in calls
    for name in ("assistant", "toolbox", "worker", "toolbox-dispatch"):
        assert "run services update " + name in calls
        assert calls.count("remove-iam-policy-binding " + name + " ") == 2
        assert "run revisions describe " + name + "-001" in calls
    assert calls.count("uptime delete ping") == 1
    assert calls.index("uptime delete ping") < calls.rindex("uptime list-configs")
    result, calls = run(tmp_path)
    assert result.returncode == 0 and "STOPPED/NEVER" in result.stdout, result.stderr
    assert calls.index("tasks queues list") < calls.index("alloydb instances update primary")
    assert "alloydb instances describe pool" in calls and "instances update pool" not in calls
    assert calls.count("alloydb instances list") == 2
    assert "billing" not in calls and "ALWAYS" not in calls and "resume " not in calls
    repeat, calls = run(tmp_path)
    assert repeat.returncode == 0, repeat.stderr
    for write in (" update ", " delete ", " pause ", "remove-iam-policy-binding", "billing"):
        assert write not in calls


INSTALL = {
    "ENVIRONMENT": "staging", "COST_PROFILE": "staging", "ACTION": "suspend",
    "CLOUD_OPERATION_TARGET": "first-install", "ENABLE_DATASTREAM": "false",
    "WORKER_SERVICE_NAME": "", "DISPATCH_QUEUE": "", "DISPATCH_SCHEDULER_NAME": "",
    "SHUTDOWN_DRAIN_SHA256": "", "SHUTDOWN_DRAIN_PATH": "", "SHUTDOWN_UPTIME_NAME": "",
    "UPTIME_BEFORE": "[]", "INSTALL_SERVICES": "[]", "INSTALL_JOBS": "[]", "NO_POOL": "true",
}
TOOLBOX_ONLY = '[{"metadata":{"name":"toolbox"}}]'


@pytest.mark.parametrize("toolbox", [False, True])
def test_interrupted_first_install_can_stop_only_the_database(tmp_path, toolbox):
    settings = INSTALL.copy()
    if toolbox:
        settings.update(INSTALL_SERVICES=TOOLBOX_ONLY, ENABLE_ALLOYDB_READ_POOL="true", NO_POOL="")
        for suffix in ("allUsers", "allAuthenticatedUsers"):
            (tmp_path / ("toolbox-" + suffix)).touch()
        (tmp_path / "updated-toolbox").touch()
    result, calls = run(tmp_path, confirmation="test-project", **settings)
    assert result.returncode == 0 and "STOPPED/NEVER" in result.stdout, result.stderr
    assert "First installation" in result.stdout and "Checked service IAM" not in result.stdout
    assert calls.count("run services list") == calls.count("alloydb instances list") == 2
    assert calls.count("alloydb instances update primary") == 1
    assert ("run revisions describe toolbox" in calls) == toolbox
    if toolbox:
        assert calls.index("instances describe pool") < calls.index("instances update primary")
    for forbidden in ("run services update", "delete", "ALWAYS", "resume", "billing"):
        assert forbidden not in calls


@pytest.mark.parametrize("override", [
    {"CLOUD_OPERATION_TARGET": ""}, {"FAIL": "run services list"},
    {"FAIL": "alloydb clusters list"}, {"FAIL": "scheduler jobs list"},
    {"FAIL": "run jobs executions"}, {"FAIL": "monitoring uptime"},
    {"CLUSTERS": "[]"}, {"INSTALL_SERVICES": "{}"}, {"INSTALL_SERVICES": TOOLBOX_ONLY},
    {"NO_POOL": ""}, {"FAIL": "alloydb instances list"},
    {"INSTALL_SERVICES": '[{"metadata":{"name":"assistant"}}]'},
    {"INSTALL_SERVICES": '[{"metadata":{"name":"productivity-intelligence"}}]'},
    {"INSTALL_JOBS": json.dumps([{
        "name": "projects/test-project/locations/us-central1/jobs/x", "state": "ENABLED",
    }])},
    {"EXECUTIONS": '[{"metadata":{"labels":{"run.googleapis.com/job":"custom"}},"status":{}}]'},
    {"UPTIME_BEFORE": json.dumps([CHECK])}, {"ENABLE_ALLOYDB_READ_POOL": "true"},
])
def test_partial_shutdown_rejects_unproven_inventory_before_writes(tmp_path, override):
    result, calls = run(tmp_path, confirmation="test-project", **(INSTALL | override))
    assert result.returncode and "STOPPED/NEVER" not in result.stdout
    assert all(word not in calls for word in (" update ", " delete ", " pause ", "remove-iam"))


def test_partial_shutdown_rechecks_after_stopping_and_never_claims_full_shutdown(tmp_path):
    result, calls = run(
        tmp_path, confirmation="test-project", **INSTALL, LATER_SERVICES=TOOLBOX_ONLY,
    )
    assert "alloydb instances update primary" in calls
    assert result.returncode and "STOPPED/NEVER" not in result.stdout


LEGACY_CHECK = dict(CHECK, displayName="Productivity Intelligence hosted liveness")


@pytest.mark.parametrize("checks,approved", [
    ([LEGACY_CHECK], ""), ([LEGACY_CHECK], CHECK["name"] + "2"),
    ([LEGACY_CHECK, dict(CHECK, name=CHECK["name"] + "2")], CHECK["name"]),
    ([CHECK], ""), ([CHECK], CHECK["name"] + "2"),
    ([CHECK, dict(CHECK, name=CHECK["name"] + "2")], CHECK["name"]),
    ([CHECK, dict(CHECK, displayName="unrelated")], CHECK["name"]),
    ([dict(CHECK, name="projects/other/uptimeCheckConfigs/ping")],
     "projects/other/uptimeCheckConfigs/ping"),
    ([dict(CHECK, httpCheck=dict(CHECK["httpCheck"], path="/other"))], CHECK["name"]),
    ([dict(CHECK, monitoredResource={
        "type": "uptime_url", "labels": {"project_id": "test-project", "host": "other.run.app"},
    })], CHECK["name"]),
    ([{"name": CHECK["name"], "displayName": CHECK["displayName"]}], CHECK["name"]),
])
def test_shutdown_blocks_unverified_uptime_before_writes(tmp_path, checks, approved):
    result, calls = run(tmp_path, UPTIME_BEFORE=json.dumps(checks), SHUTDOWN_UPTIME_NAME=approved)
    assert result.returncode and "Readback blocked" in result.stderr, result.stderr
    assert "monitoring uptime list-configs" in calls
    for write in (" update ", " delete ", " pause ", "remove-iam-policy-binding", "alloydb "):
        assert write not in calls


@pytest.mark.parametrize("display", [CHECK["displayName"], "renamed"])
def test_shutdown_verifies_approved_id_disappeared_before_database_stop(tmp_path, display):
    result, calls = run(tmp_path, UPTIME_AFTER=json.dumps([dict(CHECK, displayName=display)]))
    assert result.returncode and "alloydb " not in calls
    assert calls.count("uptime delete ping") == 1
    assert calls.index("uptime delete ping") < calls.rindex("uptime list-configs")


def test_uptime_replacement_between_inventory_and_deletion_blocks_removal(tmp_path):
    changed = dict(CHECK, name=CHECK["name"] + "2")
    result, calls = run(tmp_path, UPTIME_CHANGED=json.dumps([changed]))
    assert result.returncode and "Readback blocked" in result.stderr
    assert calls.count("uptime list-configs") == 2
    assert " delete " not in calls and "alloydb " not in calls


@pytest.mark.parametrize("change", [
    {"monitoredResource": {"type": "uptime_url", "labels": {
        "host": "assistant.run.app", "project_id": "other",
    }}},
    {"httpCheck": dict(CHECK["httpCheck"], port=8443)},
    {"httpCheck": dict(CHECK["httpCheck"], useSsl=False)},
    {"httpCheck": dict(CHECK["httpCheck"], validateSsl=1)},
    {"httpCheck": dict(CHECK["httpCheck"], requestMethod="POST")},
    {"httpCheck": dict(CHECK["httpCheck"], headers={"Host": "other.run.app"})},
    {"tcpCheck": {}},
])
def test_untrusted_uptime_protocol_or_project_is_rejected(change):
    with pytest.raises(shutdown.ShutdownError):
        shutdown.uptime_checks([CHECK | change], "test-project",
                               approved_name=CHECK["name"], host="assistant.run.app")


def test_exact_legacy_uptime_still_requires_approved_host_and_id():
    assert shutdown.uptime_checks(
        [LEGACY_CHECK], "test-project", approved_name=CHECK["name"], host="assistant.run.app"
    ) == ["ping"]
    with pytest.raises(shutdown.ShutdownError, match="target mismatch"):
        shutdown.uptime_checks(
            [LEGACY_CHECK], "test-project", approved_name=CHECK["name"], host="other.run.app"
        )


def test_unrelated_checks_do_not_require_removal_authority():
    assert not shutdown.uptime_checks([dict(CHECK, displayName="unrelated")], "test-project")


@pytest.mark.parametrize("failure", [
    "scheduler jobs list", "tasks queues pause", "remove-iam-policy-binding assistant",
    "monitoring uptime list-configs", "run services update assistant",
])
def test_failed_call_never_becomes_absence_or_success(tmp_path, failure):
    result, calls = run(tmp_path, FAIL=failure)
    assert result.returncode and failure in calls, result.stderr
    assert "alloydb " not in calls and "[OK]" not in result.stdout


def test_scheduler_pause_needs_new_drain_even_when_queue_was_already_paused(tmp_path):
    (tmp_path / "paused-work").touch()
    result, calls = run(tmp_path)
    assert result.returncode and "Drain work" in result.stderr, result.stderr
    assert "scheduler jobs pause scan" in calls and "tasks queues pause" not in calls
    assert "alloydb " not in calls


@pytest.mark.parametrize("denied", [False, True])
def test_incomplete_cluster_inventory_cannot_verify_shutdown(tmp_path, denied):
    path = "projects/test-project/locations/us-central1/clusters/productivity-cluster"
    result, calls = run(
        tmp_path, WORKER_SERVICE_NAME="", DISPATCH_QUEUE="", DISPATCH_SCHEDULER_NAME="",
        FAIL="alloydb clusters list" if denied else "none",
        EXTRA_CLUSTER="," + json.dumps({"name": path}),
    )
    assert result.returncode and "alloydb clusters list" in calls
    assert "alloydb instances update" not in calls and "[OK]" not in result.stdout


def test_no_dispatch_does_not_require_queue_or_drain(tmp_path):
    result, calls = run(
        tmp_path, WORKER_SERVICE_NAME="", DISPATCH_QUEUE="", DISPATCH_SCHEDULER_NAME="",
        SHUTDOWN_DRAIN_PATH="", SHUTDOWN_DRAIN_SHA256="",
    )
    assert result.returncode == 0, result.stderr
    assert "tasks queues" not in calls and "scheduler jobs pause scan" not in calls
    assert "alloydb instances update primary" in calls and "billing" not in calls


def test_resume_still_targets_only_configured_existing_jobs(tmp_path):
    result, calls = run(tmp_path, "set_schedulers_state resume cycle-resume cycle-suspend")
    assert result.returncode == 0, result.stderr
    assert "scheduler jobs resume cycle-resume" in calls
    assert "scheduler jobs resume cycle-suspend" not in calls
    assert "tasks queues" not in calls and "alloydb " not in calls


@pytest.mark.parametrize("field", ["ENVIRONMENT", "COST_PROFILE"])
def test_production_confirmation_precedes_every_change(tmp_path, field):
    result, calls = run(tmp_path, **{field: "production"})
    assert result.returncode and not calls


def test_unattended_production_requires_approved_full_deployment_and_explicit_option(tmp_path):
    scope = dict(
        ENVIRONMENT="production", ACTION="full", AUTO_SUSPEND_AFTER_DEPLOY="true",
        CLOUD_OPERATION_ACTIVE="true",
        ENABLE_BILLABLE_OPERATIONS="true", BILLING_ACK="I_ACKNOWLEDGE_GCP_CHARGES",
        CLOUD_APPROVED_PROJECT="test-project", CLOUD_APPROVED_ACTION="full",
        FAIL="run services list",
    )
    for change in (
        {"CLOUD_APPROVED_PROJECT": "another-project"}, {"CLOUD_APPROVED_ACTION": "deploy"},
        {"AUTO_SUSPEND_AFTER_DEPLOY": "false"}, {"ACTION": "suspend"},
    ):
        result, calls = run(tmp_path, **{**scope, **change})
        assert result.returncode and not calls
    result, calls = run(tmp_path, **scope)
    assert "run services list" in calls


@pytest.mark.parametrize("field,value", [
    ("project", "wrong"), ("region", "other"), ("worker", "other"),
    ("worker_revisions", ["worker-002"]), ("scheduler", "other"), ("queue", "wrong"),
    ("scheduler_paused", False), ("queue_paused", False), ("dispatch_disabled", False),
    ("leases_reconciled", False), ("active_writes", 1), ("in_flight", 1), ("in_flight", False),
    ("schema_version", True), ("unexpected", True),
    ("observed_at", (NOW - timedelta(minutes=11)).isoformat().replace("+00:00", "Z")),
    ("observed_at", (NOW + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")),
])
def test_mismatched_stale_or_incomplete_drain_is_rejected(tmp_path, field, value):
    with pytest.raises(shutdown.ShutdownError):
        shutdown.drain(evidence(tmp_path, **{field: value}), ["worker-001"], NOW)


def test_drain_accepts_exactly_ten_minutes_and_expires_immediately_after(tmp_path):
    env = evidence(tmp_path)
    expiry = NOW + timedelta(minutes=10)
    shutdown.drain(env, ["worker-001"], expiry)
    with pytest.raises(shutdown.ShutdownError, match="fresh"):
        shutdown.drain(env, ["worker-001"], expiry + timedelta(microseconds=1))


def test_independent_digest_and_strict_json(tmp_path):
    env = evidence(tmp_path)
    shutdown.drain(env, ["worker-001"], NOW)
    Path(env["SHUTDOWN_DRAIN_PATH"]).write_bytes(b"{}")
    with pytest.raises(shutdown.ShutdownError, match="digest"):
        shutdown.drain(env, ["worker-001"], NOW)
    for data in (b'{"n":0,"n":1}', b'{"n":NaN}'):
        with pytest.raises(shutdown.ShutdownError):
            shutdown.decode(data)


@pytest.mark.parametrize("entry", ["productivity_intelligence.dispatch:app",
                                   "pacetrellis.dispatch:app"])
def test_unconfigured_worker_cannot_be_skipped_even_with_a_custom_service_name(entry):
    args = [entry, "--app-dir", "/app/agents"]
    record = {"metadata": {"name": "old-worker"},
              "spec": {"template": {"spec": {"containers": [{"args": args}]}}}}
    with pytest.raises(shutdown.ShutdownError, match="Unconfigured dispatch"):
        shutdown.service_inventory([record], ENV)
    record["metadata"]["name"] = "worker"
    assert shutdown.service_inventory([record], ENV) == {"worker": record}


@pytest.mark.parametrize("name", [
    "productivity-intelligence", "productivity-toolbox", "productivity-toolbox-dispatch",
])
def test_previous_services_must_be_in_reviewed_shutdown_scope(name):
    services = [{"metadata": {"name": item}} for item in
                ("assistant", "toolbox", "worker", "toolbox-dispatch")]
    with pytest.raises(shutdown.ShutdownError, match="legacy service"):
        shutdown.inventory([*services, {"metadata": {"name": name}}], ENV)
    approved = dict(ENV, ASSISTANT_SERVICE_NAME="productivity-intelligence",
                    TOOLBOX_SERVICE_NAME="productivity-toolbox", SHUTDOWN_UPTIME_NAME="")
    prior = [{"metadata": {"name": item}} for item in
             ("productivity-intelligence", "productivity-toolbox", "worker",
              "productivity-toolbox-dispatch")]
    assert shutdown.inventory(prior, approved) == ""


def test_legacy_writers_block_unrelated_shutdown_until_quiescent():
    schedule = {
        "name": "projects/test-project/locations/us-central1/jobs/productivity-lifecycle-resume",
        "state": "ENABLED",
    }
    with pytest.raises(shutdown.ShutdownError, match="legacy schedule"):
        shutdown.triggers([schedule], "scheduler", [], ENV)
    job = {"metadata": {"labels": {"run.googleapis.com/job": "productivity-migrate"}},
           "status": {}}
    with pytest.raises(shutdown.ShutdownError, match="active"):
        shutdown.check_executions([job], ENV)
    shutdown.check_executions([dict(job, status={"completionTime": "2030-01-07T08:00:00Z"})], ENV)


def test_orphan_dispatch_partial_targets_and_unknown_trigger_states_block_shutdown():
    services = [{"metadata": {"name": name}} for name in
                ("assistant", "toolbox", "worker", "toolbox-dispatch")]
    assert not shutdown.inventory(services, {**ENV, "SHUTDOWN_UPTIME_NAME": ""})
    with pytest.raises(shutdown.ShutdownError, match="uptime target"):
        shutdown.inventory(services, ENV)
    services[0]["status"] = {"url": "https://assistant.run.app"}
    assert shutdown.inventory(services, ENV) == "assistant.run.app"
    for changed in (
        {"DISPATCH_QUEUE": ""}, {"WORKER_SERVICE_NAME": "assistant"},
        {"WORKER_SERVICE_NAME": "", "DISPATCH_QUEUE": "", "DISPATCH_SCHEDULER_NAME": ""},
        {"ALLOYDB_REGION": "another-region"},
    ):
        with pytest.raises(shutdown.ShutdownError):
            shutdown.inventory(services, {**ENV, **changed})
    for inventory in (
        [], [{"name": "projects/other/locations/us-central1/queues/work", "state": "PAUSED"}],
        [{"name": "projects/test-project/locations/us-central1/queues/work", "state": "UNKNOWN"}],
    ):
        with pytest.raises(shutdown.ShutdownError):
            shutdown.triggers(inventory, "queue", ["work"], ENV)


def test_tagged_revisions_and_paused_dispatch_must_be_safe():
    service = {"metadata": {"name": "worker", "generation": 2},
               "status": {"observedGeneration": 2, "traffic": [
        {"revisionName": "worker-002", "percent": 100},
        {"revisionName": "worker-001", "tag": "rollback"},
    ]}}
    assert shutdown.revisions(service, "worker") == ["worker-001", "worker-002"]
    for annotation in (
        {"run.googleapis.com/invoker-iam-disabled": "true"},
        {"run.googleapis.com/minScale": "1"}, {"run.googleapis.com/scalingMode": "manual"},
    ):
        service["metadata"]["annotations"] = annotation
        with pytest.raises(shutdown.ShutdownError):
            shutdown.revisions(service, "worker")
    metadata = {"name": "worker-001", "labels": {"serving.knative.dev/service": "worker"}}
    data = {"metadata": metadata, "spec": {"containers": [{"env": [
        {"name": "ENABLE_WORKFLOW_DISPATCH", "value": "true"},
    ]}]}}
    with pytest.raises(shutdown.ShutdownError, match="Disable dispatch"):
        shutdown.revision(data, "worker", "worker-001", "worker")
    metadata["annotations"] = {"autoscaling.knative.dev/minScale": "1"}
    with pytest.raises(shutdown.ShutdownError, match="Revision minimum"):
        shutdown.revision(data, "worker", "worker-001", "worker")


def test_unresolved_public_grants_and_active_writes_block_database_shutdown():
    with pytest.raises(shutdown.ShutdownError):
        shutdown.public_members({"bindings": [{"role": "roles/editor", "members": ["allUsers"]}]})
    with pytest.raises(shutdown.ShutdownError):
        shutdown.public_members({})
    with pytest.raises(shutdown.ShutdownError, match="still active"):
        shutdown.check_executions([{
            "metadata": {"labels": {"run.googleapis.com/job": "privacy"}},
            "status": {"runningCount": 1},
        }], ENV)


def test_stopped_state_and_never_policy_are_both_required_for_every_instance():
    prefix = "projects/test-project/locations/us-central1/clusters/cluster/instances/"
    primary = {"name": prefix + "primary", "state": "STOPPED", "activationPolicy": "NEVER"}
    for pool in (
        dict(primary, name=prefix + "pool", state="READY"),
        dict(primary, name=prefix + "pool", activationPolicy="ALWAYS"),
        dict(primary, name=prefix + "unknown"),
    ):
        with pytest.raises(shutdown.ShutdownError):
            shutdown.instances([primary, pool], ENV, verify=True)
    with pytest.raises(shutdown.ShutdownError):
        shutdown.instances([primary], {**ENV, "ENABLE_ALLOYDB_READ_POOL": "true"}, verify=True)


@pytest.mark.parametrize("scenario", [
    "generation", "service", "bool_generation", "readiness", "duplicate_ready", "fractional",
    "extra_tag", "sum", "duplicate", "candidate_rollback", "wrong_revision",
])
def test_unverified_release_traffic_cannot_be_a_baseline_or_rollback(scenario):
    metadata = {"name": "worker", "generation": "7"}
    conditions = [{"type": "Ready", "status": "True"}]
    traffic = [
        {"revisionName": "worker-001", "percent": 100, "tag": "rollback"},
        {"revisionName": "worker-002", "tag": "candidate"},
    ]
    status = {"observedGeneration": 7, "conditions": conditions, "traffic": traffic}
    service = {"metadata": metadata, "status": status}
    assert shutdown.assistant_target(service, "worker", "baseline") == "worker-001"
    if scenario == "generation":
        status["observedGeneration"] = 6
    elif scenario == "service":
        metadata["name"] = "unrelated"
    elif scenario == "bool_generation":
        metadata["generation"], status["observedGeneration"] = True, 1
    elif scenario == "readiness":
        conditions[0]["status"] = "Unknown"
    elif scenario == "duplicate_ready":
        conditions.append(conditions[0])
    elif scenario == "fractional":
        traffic[0]["percent"] = 100.0
    elif scenario == "extra_tag":
        traffic.append({"revisionName": "worker-003", "tag": "candidate"})
    elif scenario == "sum":
        traffic[0]["percent"] = 99
    elif scenario == "duplicate":
        traffic[0]["percent"] = 50
        traffic.append({"revisionName": "worker-001", "percent": 50})
    elif scenario == "candidate_rollback":
        traffic[1]["revisionName"] = "worker-001"
        with pytest.raises(shutdown.ShutdownError):
            shutdown.assistant_target(service, "worker", "rollback")
        return
    else:
        traffic[1]["revisionName"] = "other-002"
    with pytest.raises(shutdown.ShutdownError):
        shutdown.assistant_target(service, "worker", "baseline")
    with pytest.raises(shutdown.ShutdownError):
        shutdown.assistant_target(service, "worker", "rolled-back")
