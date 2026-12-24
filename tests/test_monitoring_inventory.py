"""Compare complete monitoring resources without contacting a provider."""

import copy
import json
from unittest.mock import Mock

import pytest

from setup import monitoring_inventory as inventory
from setup.monitoring_contract import from_environment, validate_inventory
from setup.monitoring_spec import desired_resources

CHANNEL = "projects/test-project/notificationChannels/123"
HOST = "assistant-abc.run.app"


@pytest.fixture
def expected(approved_operation, monkeypatch):
    for key, value in {
        "GOOGLE_CLOUD_PROJECT": "test-project", "REGION": "us-central1",
        "ASSISTANT_SERVICE_NAME": "assistant", "TOOLBOX_SERVICE_NAME": "toolbox",
        "PRIVACY_JOB_NAME": "privacy",
        "ALLOYDB_INSTANCE": "primary", "ANALYTICS_ALLOYDB_INSTANCE": "analytics",
        "ENABLE_MONITORING": "true", "ENABLE_LOG_METRICS": "true",
        "ENABLE_WORKFLOW_DISPATCH": "true", "WORKER_SERVICE_NAME": "worker",
        "DISPATCH_SCHEDULER_NAME": "scan", "DISPATCH_QUEUE": "workflow",
        "MONITORING_NOTIFICATION_CHANNELS": CHANNEL,
        "EXCLUDE_HEALTH_CHECK_LOGS": "true", "ENABLE_UPTIME_CHECK": "true",
        "MONITORING_ASSISTANT_HOST": HOST, "MONITORING_REQUIRE_NOTIFICATION_CHANNELS": "true",
    }.items():
        monkeypatch.setenv(key, value)
    resources = desired_resources(from_environment(), HOST)
    assert not validate_inventory(resources, from_environment())
    return resources


@pytest.mark.parametrize("kind", inventory.KINDS)
def test_absent_duplicate_or_incomplete_control_fails(expected, kind):
    replacement: list
    for replacement in ([], expected[kind] * 2, [{}]):
        assert inventory.check_resources(expected | {kind: replacement}, expected)


@pytest.mark.parametrize("path,value", [
    ("policies.0.name", "projects/other-project/alertPolicies/123"),
    ("policies.0.conditions.0.conditionThreshold.filter", "unrelated"),
    ("policies.0.conditions.0.conditionThreshold.thresholdValue", 999999),
    ("policies.0.conditions.0.conditionThreshold.thresholdValue", False),
    ("policies.1.conditions.0.conditionThreshold.duration", "30s"),
    ("policies.1.conditions.0.conditionThreshold.aggregations.0.alignmentPeriod", "5s"),
    ("policies.2.conditions.0.conditionThreshold.aggregations.0.perSeriesAligner", "ALIGN_MIN"),
    ("policies.2.conditions.0.conditionThreshold.trigger.count", 3),
    ("policies.3.notificationChannels", [CHANNEL + "456"]),
    ("policies.3.notificationChannels", [CHANNEL, CHANNEL]),
    ("policies.4.enabled", False),
    ("channels.0.enabled", False), ("channels.0.verificationStatus", "UNVERIFIED"),
    ("metrics.0.filter", "wrong filter"), ("metrics.1.disabled", True),
    ("exclusions.0.filter", "too broad"), ("exclusions.0.disabled", True),
    ("uptime.0.httpCheck.validateSsl", False), ("uptime.0.httpCheck.path", "/wrong"),
    ("uptime.0.monitoredResource.labels.host", "different.run.app"),
    ("uptime.0.period", "600s"),
    ("dashboards.0.gridLayout.widgets.0.xyChart.dataSets.0.timeSeriesQuery.timeSeriesFilter.filter",
     "wrong queue"),
])
def test_configuration_drift_cannot_pass_on_a_matching_name(expected, path, value):
    actual = copy.deepcopy(expected)
    node = actual
    *parents, field = path.split(".")
    for name in parents:
        node = node[int(name)] if isinstance(node, list) else node[name]
    node[field] = value
    assert inventory.check_resources(actual, expected) == [f"{parents[0]}:{parents[1]}:drift"]


def test_distribution_and_notification_metadata(expected):
    actual = copy.deepcopy(expected)
    actual["channels"][0]["labels"] = {"email_address": "synthetic@example.invalid"}
    actual["metrics"][0]["name"] = "projects/test-project/metrics/" + actual["metrics"][0]["name"]
    assert not inventory.check_resources(actual, expected)
    item = next(row for row in actual["metrics"] if row.get("valueExtractor"))
    item["bucketOptions"] = {}
    assert inventory.check_resources(actual, expected)
    del actual["policies"][0]["enabled"]
    assert "policies:0:drift" in inventory.check_resources(actual, expected)


def test_check_cli_reports_drift_without_leaking_destinations(expected, monkeypatch, capsys):
    for name, value in {
        "ENABLE_BILLABLE_OPERATIONS": "true", "CLOUD_OPERATION_ACTIVE": "true",
        "CLOUD_APPROVED_PROJECT": "test-project", "CLOUD_APPROVED_ACTION": "monitoring-validate",
        "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
    }.items():
        monkeypatch.setenv(name, value)
    commands = {
        "run services": {"status": {"url": "https://" + HOST}},
        "logging sinks": {"exclusions": expected["exclusions"]},
        "logging metrics": expected["metrics"], "monitoring channels": expected["channels"],
        "monitoring dashboards": expected["dashboards"],
        "monitoring policies": expected["policies"],
        "monitoring uptime": expected["uptime"],
    }

    def fetch(args):
        assert "--project=test-project" in args
        return commands[" ".join(args[:2])]

    expected["channels"][0]["labels"] = {"token": "sensitive"}
    monkeypatch.setattr(inventory, "gcloud_json", Mock(side_effect=fetch))
    inventory.main()
    assert json.loads(capsys.readouterr().out)["status"] == "pass"
    expected["policies"][0]["enabled"] = False
    with pytest.raises(SystemExit):
        inventory.main()
    output = capsys.readouterr().out
    assert json.loads(output)["status"] == "fail"
    assert "sensitive" not in output and CHANNEL not in output


def test_same_name_different_limits_cannot_be_treated_as_already_applied(expected):
    from setup.monitoring_apply import plan_changes

    actual = copy.deepcopy(expected)
    assert plan_changes("test-project", actual, expected) == []
    actual["policies"][0]["conditions"][0]["conditionThreshold"]["thresholdValue"] = 999999
    with pytest.raises(RuntimeError, match="policies:0:drift"):
        plan_changes("test-project", actual, expected)


def test_disabled_channel_prevents_any_initial_install(expected):
    from setup.monitoring_apply import plan_changes

    actual: dict[str, list] = {key: [] for key in inventory.KINDS}
    actual["channels"] = [{"name": CHANNEL, "enabled": False}]
    with pytest.raises(RuntimeError, match="channels:0:drift"):
        plan_changes("test-project", actual, expected)


def test_gcloud_json_strips_tokens_and_redacts_errors(monkeypatch):
    import subprocess

    monkeypatch.setenv("SMOKE_ID_TOKEN", "secret-smoke")
    monkeypatch.setenv("ASSISTANT_INVOKER_TOKEN", "secret-invoker")
    seen = {}

    def run(args, **kwargs):
        seen["env"] = kwargs["env"]
        return Mock(stdout='{"ok": true}')

    monkeypatch.setattr(inventory.subprocess, "run", run)
    assert inventory.gcloud_json(["logging", "metrics", "list"]) == {"ok": True}
    assert "SMOKE_ID_TOKEN" not in seen["env"]
    assert "ASSISTANT_INVOKER_TOKEN" not in seen["env"]

    monkeypatch.setattr(
        inventory.subprocess, "run",
        Mock(side_effect=subprocess.CalledProcessError(1, ["cli"], stderr="secret-invoker")),
    )
    with pytest.raises(RuntimeError, match="Failed to read deployed monitoring inventory") as stop:
        inventory.gcloud_json(["logging", "metrics", "list"])
    assert "secret-invoker" not in str(stop.value) and stop.value.__cause__ is None
