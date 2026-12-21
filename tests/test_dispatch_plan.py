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
    assert result["requires_phase5_approval"] and not result["cloud_change_performed"]
    service = result["service"]
    assert not service["allow_unauthenticated"] and service["min_instances"] == 0
    assert service["args"][:3] == [
        "productivity_intelligence.dispatch:app", "--app-dir", "/app/agents",
    ]
    env = service["environment_overrides"]
    assert env["ENABLE_WORKFLOW_DISPATCH"] == "false" and env["DISPATCH_QUEUE"] == "workflow"
    assert env["TOOLBOX_URL"] == env["TOOLBOX_AUDIENCE"] == ARGS["dispatch_toolbox_url"]
    private = result["dispatch_toolbox"]
    assert private["service_account"] != service["service_account"]
    assert not private["allow_unauthenticated"] and private["min_instances"] == 0
    assert private["dockerfile"] == "Dockerfile.dispatch-toolbox"
    assert private["database"]["group"] == "productivity_dispatch"
    assert private["database"]["password_secret_setting"] == "DISPATCH_DB_PASSWORD"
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
    assert queue["rateLimits"]["maxConcurrentDispatches"] == 4
    assert json.loads(base64.b64decode(scheduler["body"])) == {"limit": 10}
    task = queue["per_task_target"]
    assert scheduler["uri"] == ARGS["url"] + "/internal/scan"
    assert task["url"] == ARGS["url"] + "/internal/work"
    callers = [env["DISPATCH_SCHEDULER_SA"], env["DISPATCH_TASKS_SA"]]
    assert len(set(callers + [result["service"]["service_account"]])) == 3
    for target, caller in zip([scheduler, task], callers, strict=True):
        assert target["httpMethod"] == "POST"
        assert target["oidcToken"] == {"serviceAccountEmail": caller, "audience": ARGS["url"]}
    assert {"role": "roles/run.invoker", "resource": ARGS["url"], "accounts": callers} in (
        result["iam"]
    )


@pytest.mark.parametrize("override", [
    {"project": "bad"}, {"region": "us"}, {"queue": "../../"}, {"queue": "x" * 101},
    {"url": "http://invalid.run.app"}, {"url": ARGS["toolbox_url"]},
    {"url": "https://worker.run.app/scan"}, {"toolbox_url": "https://toolbox.run.app?token=x"},
    {"dispatch_toolbox_url": ARGS["toolbox_url"]}, {"dispatch_toolbox_url": ARGS["url"]},
    {"dispatch_toolbox_url": "https://private.run.app/path"},
])
def test_plan_rejects_invalid_targets(override):
    with pytest.raises(ValueError):
        plan(**(ARGS | override))
