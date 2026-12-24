"""Project-local name resolution and deletion ownership, with no provider commands."""

from itertools import product
from pathlib import Path

import pytest

from productivity_intelligence.resource_names import (
    DispatchInventory,
    image_names,
    validate_inventory,
)
from setup.dispatch_plan import plan
from setup.job_ownership import owned_jobs
from setup.monitoring_render import backlog_event
from setup.shutdown import inventory

ENV = {
    "ASSISTANT_SERVICE_NAME": "app", "TOOLBOX_SERVICE_NAME": "store",
    "MIGRATION_JOB_NAME": "migrate", "PRIVACY_JOB_NAME": "privacy",
    "LIFECYCLE_JOB_PREFIX": "life", "PROJECT_ID": "test-project",
    "GOOGLE_CLOUD_PROJECT": "test-project", "REGION": "us-central1",
    "ENABLE_WORKFLOW_DISPATCH": "false", "ALLOYDB_REGION": "us-central1",
    "ALLOYDB_CLUSTER": "db", "ALLOYDB_INSTANCE": "primary", "ALLOYDB_READ_POOL": "read",
    "ENABLE_ALLOYDB_READ_POOL": "false", "ALLOYDB_STATE_TIMEOUT_SECONDS": "60",
    "SCHEDULER_SA": "scheduler@test-project.iam.gserviceaccount.com",
    "LIFECYCLE_SA": "lifecycle@test-project.iam.gserviceaccount.com",
}
DISPATCH = {
    "WORKER_SERVICE_NAME": "worker", "DISPATCH_SCHEDULER_NAME": "scan", "DISPATCH_QUEUE": "q",
}


@pytest.mark.parametrize("override", [
    {"MIGRATION_JOB_NAME": "life-resume"}, {"PRIVACY_JOB_NAME": "life-suspend"},
    {"MIGRATION_JOB_NAME": "privacy"}, {"MIGRATION_JOB_NAME": "app"},
    {"MIGRATION_JOB_NAME": "store-dispatch"}, {"ASSISTANT_SERVICE_NAME": "store-dispatch"},
    {"LIFECYCLE_JOB_PREFIX": "a" * 42}, {"TOOLBOX_SERVICE_NAME": "t" * 41},
    {"ASSISTANT_SERVICE_NAME": "a" * 50}, {"PRIVACY_JOB_NAME": "p" * 50},
    {**DISPATCH, "DISPATCH_SCHEDULER_NAME": "life-resume"},
    {**DISPATCH, "DISPATCH_SCHEDULER_NAME": "privacy-retention"},
    {**DISPATCH, "WORKER_SERVICE_NAME": "store-dispatch"},
])
def test_inventory_includes_derived_identifiers(override):
    with pytest.raises(ValueError):
        validate_inventory(ENV | override)


def test_namespace_and_length_boundaries():
    # A new image cannot reuse an existing tag even across service and job kinds.
    env = ENV | {"ASSISTANT_SERVICE_NAME": "ab", "TOOLBOX_SERVICE_NAME": "t" * 40,
                 "MIGRATION_JOB_NAME": "m" * 49, "LIFECYCLE_JOB_PREFIX": "a" * 41}
    assert validate_inventory(env) == ("ab", "t" * 40, "m" * 49, "t" * 40 + "-dispatch")
    assert image_names(env) == validate_inventory(env)
    inventory([{"metadata": {"name": name}} for name in ("ab", "t" * 40)], env)
    script = Path("setup/deploy.sh").read_text(encoding="utf8")
    assert script.index("resource_names.py") < script.index("image_exists()")
    assert "run jobs delete" not in script.split("deploy_lifecycle_automation()")[1]


@pytest.mark.parametrize("flags", list(product((True, False), repeat=3)))
def test_paused_dispatch_keeps_a_complete_or_absent_inventory(flags):
    env = ENV | {k: v for (k, v), keep in zip(DISPATCH.items(), flags, strict=True) if keep}
    if all(flags):
        assert DispatchInventory.from_env(env) == DispatchInventory("worker", "scan", "q")
    elif any(flags):
        with pytest.raises(ValueError):
            validate_inventory(env)
    else:
        assert DispatchInventory.from_env(env) is None
        with pytest.raises(ValueError):
            validate_inventory(env | {"ENABLE_WORKFLOW_DISPATCH": "true"})


@pytest.mark.parametrize("queue,valid", [
    ("", False), ("_jobs", False), ("-jobs", False), ("a", True),
    ("a_B-9", True), ("q" * 100, True), ("q" * 101, False),
])
def test_queue_policy_is_shared(queue, valid):
    snapshot = {"expired_workflow_leases": 0, "expired_goal_leases": 0, "oldest_pending_seconds": 0}
    for check in (
        lambda: plan("test-project", "us-central1", "https://w.run.app", "https://t.run.app",
                     "https://d.run.app", queue),
        lambda: validate_inventory(ENV | DISPATCH | {"DISPATCH_QUEUE": queue}),
        lambda: backlog_event(snapshot, "worker", queue, "us-central1"),
    ):
        if valid:
            check()
        else:
            with pytest.raises(ValueError):
                check()


def test_delete_selection_binds_scope_account_and_invocation_target():
    job = "life-resume"
    scope = {"name": "APPROVED_JOB_SCOPE", "value": "test-project/life-resume/resume"}
    spec = {"serviceAccountName": ENV["LIFECYCLE_SA"], "containers": [{"env": [scope]}]}
    run = {"metadata": {"name": job}, "spec": {"template": {"spec": {"template": {"spec": spec}}}}}
    target = "projects/test-project/locations/us-central1/jobs/" + job
    http = {"httpMethod": "POST", "uri": f"https://run.googleapis.com/v2/{target}:run",
            "oauthToken": {"serviceAccountEmail": ENV["SCHEDULER_SA"]}}
    schedule = {"name": target, "httpTarget": http}
    for operation in ("lifecycle", "teardown"):
        for kind, row in (("run", run), ("scheduler", schedule)):
            assert owned_jobs(kind, operation, [], ENV) == []
            assert owned_jobs(kind, operation, [row], ENV) == [job]
            with pytest.raises(ValueError):
                owned_jobs(kind, operation, [row, row], ENV)
            bad = ENV | {"LIFECYCLE_SA": "other", "SCHEDULER_SA": "other"}
            with pytest.raises(ValueError):
                owned_jobs(kind, operation, [row], bad)
    scope["value"] = "test-project/life-resume/migrate"
    http["uri"] = http["uri"].replace("life-resume", "other")
    for kind, row in (("run", run), ("scheduler", schedule)):
        with pytest.raises(ValueError):
            owned_jobs(kind, "lifecycle", [row], ENV)


@pytest.mark.parametrize("approval,subcommand,result", [
    ("dr-ha", "ha-failover", "ha_failover"), ("dr-pitr", "pitr-restore", "pitr_restore"),
])
def test_drill_commands_match_approval_and_evidence(approval, subcommand, result):
    wrapper = Path("setup/cloud_operations.sh").read_text(encoding="utf8")
    drill = Path("setup/dr_drill.sh").read_text(encoding="utf8")
    assert f'{approval}) bash "${{SCRIPT_DIR}}/dr_drill.sh" {subcommand} ;;' in wrapper
    assert f"DR_RESULT_OPERATION={result}" in wrapper
    body = drill.split(f"  {subcommand})", 1)[1].split(";;", 1)[0]
    assert f"require_cloud_approval {approval}" in body
    assert r'\"evidence_type\":\"' + result + r'\"' in body
