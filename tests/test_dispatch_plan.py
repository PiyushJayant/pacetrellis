import base64
import json
import sys

import pytest

from setup.dispatch_plan import main, plan

ARGS = {
    "project": "test-project", "region": "us-central1",
    "url": "https://worker.example.run.app", "toolbox_url": "https://toolbox.example.run.app",
    "dispatch_toolbox_url": "https://dispatch-toolbox.example.run.app",
}


def test_offline_command_is_inert_and_ignores_environment(monkeypatch, capsys):
    monkeypatch.setenv("ENABLE_WORKFLOW_DISPATCH", "true")
    monkeypatch.setenv("DISPATCH_QUEUE", "untrusted")
    argv = ["setup.dispatch_plan"]
    for name, value in ARGS.items():
        argv.extend(["--" + name.replace("_", "-"), value])
    monkeypatch.setattr(sys, "argv", argv)
    main()
    result = json.loads(capsys.readouterr().out)
    assert result == plan(**ARGS)
    assert result["mode"] == "plan" and result["cloud_accessed"] is False
    assert result["requires_cloud_approval"] and not result["cloud_change_performed"]
    service = result["service"]
    assert not service["allow_unauthenticated"] and service["min_instances"] == 0
    assert service["args"][:3] == [
        "pacetrellis.dispatch:app", "--app-dir", "/app/agents",
    ]
    env = service["environment_overrides"]
    assert env["ENABLE_WORKFLOW_DISPATCH"] == "false" and env["DISPATCH_QUEUE"] == "workflow"
    assert env["TOOLBOX_URL"] == env["TOOLBOX_AUDIENCE"] == ARGS["dispatch_toolbox_url"]
    private = result["dispatch_toolbox"]
    assert private["service_account"] != service["service_account"]
    assert not private["allow_unauthenticated"] and private["min_instances"] == 0
    assert private["dockerfile"] == "Dockerfile.dispatch-toolbox"
    assert private["database"]["group"] == "pacetrellis_dispatch"
    assert private["database"]["password_runtime_setting"] == "DISPATCH_DB_PASSWORD"
    assert private["database"]["password_secret_id_setting"] == "DISPATCH_DB_SECRET"
    assert private["url"] == env["TOOLBOX_URL"]
    assert {
        "resource": private["url"],
        "role": "roles/run.invoker",
        "accounts": [service["service_account"]],
    } in result["iam"]
    assert ARGS["toolbox_url"] not in json.dumps(result)
    assert result["scheduler"]["paused"] and result["queue"]["paused"]
    assert result["suspend"] and result["rollback"]


def test_distinct_authenticated_targets_and_bounded_dispatch():
    result = plan(**ARGS, queue="custom")
    env = result["service"]["environment_overrides"]
    scheduler = result["scheduler"]["httpTarget"]
    queue = result["queue"]
    assert queue["name"] == "projects/test-project/locations/us-central1/queues/custom"
    assert queue["retryConfig"]["maxAttempts"] == 5
    assert queue["rateLimits"] == {"maxDispatchesPerSecond": 2, "maxConcurrentDispatches": 4}
    assert result["scheduler"]["schedule"] == "*/5 * * * *"
    assert result["scheduler"]["timeZone"] == "UTC"
    assert json.loads(base64.b64decode(scheduler["body"])) == {"limit": 10}
    db_cfg = result["dispatch_toolbox"]["database"]
    assert db_cfg["requires_separate_login"] and db_cfg["requires_pinned_secret_version"]
    task = queue["per_task_target"]
    assert scheduler["uri"] == ARGS["url"] + "/internal/scan"
    assert task["url"] == ARGS["url"] + "/internal/work"
    callers = [env["DISPATCH_SCHEDULER_SA"], env["DISPATCH_TASKS_SA"]]
    accounts = callers + [
        result["service"]["service_account"],
        result["dispatch_toolbox"]["service_account"],
    ]
    assert len(set(accounts)) == 4
    for target, caller in zip([scheduler, task], callers, strict=True):
        assert target["httpMethod"] == "POST"
        assert target["oidcToken"] == {"serviceAccountEmail": caller, "audience": ARGS["url"]}
    assert {"role": "roles/run.invoker", "resource": ARGS["url"], "accounts": callers} in (
        result["iam"]
    )
    assert {
        "role": "roles/cloudtasks.enqueuer",
        "resource": queue["name"],
        "accounts": [result["service"]["service_account"]],
    } in result["iam"]
    assert {
        "role": "roles/iam.serviceAccountUser",
        "resource": env["DISPATCH_TASKS_SA"],
        "accounts": [result["service"]["service_account"]],
    } in result["iam"]


def test_deploy_full_does_not_apply_optional_worker_plan():
    from pathlib import Path

    deploy = (Path(__file__).resolve().parents[1] / "setup/deploy.sh").read_text(encoding="utf-8")
    full_block = deploy[deploy.index("  full)"):deploy.index("  *)", deploy.index("  full)"))]
    full_block += deploy.split("deploy_application() {", 1)[1].split("\n}", 1)[0]
    for forbidden in (
        "dispatch_plan", "WORKER_SERVICE_NAME", "DISPATCH_QUEUE",
        "DISPATCH_SCHEDULER_NAME", "cloudtasks", "tasks queues create",
        "scheduler jobs create",
    ):
        assert forbidden not in full_block


@pytest.mark.parametrize("override", [
    {"dispatch_role": "postgres"}, {"dispatch_role": ""},
    {"queue": "_jobs"}, {"queue": "-jobs"}, {"queue": ""},
    {"project": "bad"}, {"region": "us"}, {"queue": "../../"}, {"queue": "x" * 101},
    {"url": "http://invalid.run.app"}, {"url": ARGS["toolbox_url"]},
    {"url": "https://worker.run.app/scan"}, {"toolbox_url": "https://toolbox.run.app?token=x"},
    {"dispatch_toolbox_url": ARGS["toolbox_url"]}, {"dispatch_toolbox_url": ARGS["url"]},
    {"dispatch_toolbox_url": "https://private.run.app/path"},
])
def test_plan_rejects_invalid_targets(override):
    with pytest.raises(ValueError):
        plan(**(ARGS | override))


def test_existing_database_keeps_the_verified_dispatch_group():
    proposal = plan(**ARGS, dispatch_role="productivity_dispatch")
    private = proposal["dispatch_toolbox"]
    assert private["database"]["group"] == "productivity_dispatch"
    assert any("only productivity_dispatch." in line for line in private["preconditions"])
    assert proposal["service"]["args"][0] == "pacetrellis.dispatch:app"
    assert proposal["queue"]["paused"] and proposal["scheduler"]["paused"]
