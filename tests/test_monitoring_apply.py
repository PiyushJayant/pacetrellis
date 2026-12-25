"""Run the monitoring command against offline inventory and command doubles."""

import json
import subprocess
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from setup import monitoring_apply as apply
from setup.cloud_guard import BILLING_GATES
from setup.monitoring_contract import from_environment
from setup.monitoring_spec import ANALYTICS_CPU, EXCLUSION_NAME, UPTIME_NAME, desired_resources

PROJECT = "test-project"
HOST = "assistant.run.app"
CHANNEL = f"projects/{PROJECT}/notificationChannels/123"
CHECK = f"projects/{PROJECT}/uptimeCheckConfigs/hosted-check-1"


def configure(monkeypatch, **overrides):
    settings = {
        **BILLING_GATES,
        "GOOGLE_CLOUD_PROJECT": PROJECT,
        "CLOUD_APPROVED_PROJECT": PROJECT,
        "CLOUD_APPROVED_ACTION": "monitoring-apply",
        "REGION": "us-central1",
        "ALLOYDB_INSTANCE": "primary",
        "ANALYTICS_ALLOYDB_INSTANCE": "analytics",
        "ASSISTANT_SERVICE_NAME": "assistant",
        "PRIVACY_JOB_NAME": "privacy",
        "TOOLBOX_SERVICE_NAME": "toolbox",
        "ENABLE_WORKFLOW_DISPATCH": "true",
        "WORKER_SERVICE_NAME": "worker",
        "DISPATCH_SCHEDULER_NAME": "scan", "DISPATCH_QUEUE": "workflow",
        "ENABLE_MONITORING": "true",
        "AUTO_SUSPEND_AFTER_DEPLOY": "false",
        "SHUTDOWN_UPTIME_NAME": "",
        "ENABLE_LOG_METRICS": "true",
        "ENABLE_UPTIME_CHECK": "true",
        "UPTIME_CHECK_PERIOD_MINUTES": "5",
        "EXCLUDE_HEALTH_CHECK_LOGS": "true",
        "MONITORING_REQUIRE_NOTIFICATION_CHANNELS": "true",
        "MONITORING_NOTIFICATION_CHANNELS": CHANNEL,
        **overrides,
    }
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    return desired_resources(from_environment(), HOST)


@pytest.fixture
def offline(approved_operation, monkeypatch):
    # A missing or unexpectedly repeated mock must never reach a command-line client.
    host = Mock(return_value=HOST)
    fetch = Mock(side_effect=AssertionError("unexpected inventory read"))
    run = Mock(side_effect=AssertionError("unexpected provider write"))
    monkeypatch.setattr(apply.inventory, "assistant_host", host)
    monkeypatch.setattr(apply.inventory, "fetch_inventory", fetch)
    monkeypatch.setattr(apply.subprocess, "run", run)
    return host, fetch, run


def config_file(args, flag="config"):
    prefix = f"--{flag}-from-file="
    path = Path(next(arg.removeprefix(prefix) for arg in args if arg.startswith(prefix)))
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("key", "value"), [
    ("CLOUD_APPROVED_PROJECT", "wrong-project"), ("CLOUD_APPROVED_ACTION", "monitoring-validate"),
    ("CLOUD_OPERATION_ACTIVE", "false"),
    ("ENABLE_BILLABLE_OPERATIONS", "false"), ("BILLING_ACK", "disabled"),
])
def test_apply_refuses_unapproved_execution_before_any_contact(monkeypatch, offline, key, value):
    configure(monkeypatch, **{key: value})
    with pytest.raises(RuntimeError, match="Cloud operation"):
        apply.main([])
    for operation in offline:
        operation.assert_not_called()


def test_disabled_monitoring_or_unrecognized_arguments_never_contact_cloud(monkeypatch, offline):
    configure(monkeypatch, ENABLE_MONITORING="false")
    apply.main([])
    with pytest.raises(SystemExit, match="2"):
        apply.main(["--typo"])
    for operation in offline:
        operation.assert_not_called()


@pytest.mark.parametrize("action", ["monitoring-apply", "full", "resume"])
def test_matching_controls_need_no_writes_and_are_reread(monkeypatch, offline, action):
    expected = configure(monkeypatch, CLOUD_APPROVED_ACTION=action)
    host, fetch, run = offline
    initial = deepcopy(expected)
    initial["metrics"][0]["description"] = "operator note"
    initial["metrics"].append({"name": "unrelated"})
    initial["metrics"].append({"name": "productivity_other_service"})
    initial["policies"].append({"displayName": "Productivity Intelligence unrelated"})
    initial["exclusions"][0].pop("disabled")
    fetch.side_effect = [initial, deepcopy(initial)]
    apply.main([])
    host.assert_called_once_with(PROJECT)
    assert fetch.call_args_list == [call(PROJECT), call(PROJECT)]
    run.assert_not_called()


@pytest.mark.parametrize("action", ["monitoring-apply", "resume", "full"])
def test_create_missing_resources_from_full_spec_in_dependency_order(monkeypatch, offline, action):
    expected = configure(monkeypatch, CLOUD_APPROVED_ACTION=action,
                         AUTO_SUSPEND_AFTER_DEPLOY="false" if action == "full" else "true")
    assert expected["uptime"][0]["period"] == "300s"
    monkeypatch.setenv("SMOKE_ID_TOKEN", "private")
    monkeypatch.setenv("ASSISTANT_INVOKER_TOKEN", "private-invoker")
    _, fetch, run = offline
    existing: dict[str, list] = {kind: [] for kind in expected}
    existing["channels"] = [dict(name=CHANNEL, enabled=True, verificationStatus="VERIFIED")]
    fetch.side_effect = [existing, expected]
    operations = []

    def command(args, **kwargs):
        assert args[1:4] and f"--project={PROJECT}" in args and "--quiet" in args
        assert kwargs["check"] and kwargs["capture_output"] and kwargs["timeout"] > 0
        assert "SMOKE_ID_TOKEN" not in kwargs["env"]
        assert "ASSISTANT_INVOKER_TOKEN" not in kwargs["env"]
        operations.append(args[2])
        if args[2] == "metrics":
            row = config_file(args)
            assert args[1:5] == ["logging", "metrics", "create", row["name"]]
            assert row in expected["metrics"]
        elif args[2] == "policies":
            assert args[1:4] == ["monitoring", "policies", "create"]
            assert config_file(args, "policy") in expected["policies"]
        elif args[2] == "dashboards":
            assert args[1:4] == ["monitoring", "dashboards", "create"]
            assert config_file(args) == expected["dashboards"][0]
        elif args[2] == "uptime":
            assert args[1:5] == ["monitoring", "uptime", "create", UPTIME_NAME]
            assert {
                f"--resource-labels=host={HOST},project_id={PROJECT}", "--protocol=https",
                "--resource-type=uptime-url", "--path=/health", "--port=443", "--period=5",
                "--timeout=10", "--validate-ssl=true",
            } <= set(args)
        else:
            assert args[1:5] == ["logging", "sinks", "update", "_Default"]
            rule = expected["exclusions"][0]
            assert (
                f"--add-exclusion=name={EXCLUSION_NAME},description={rule['description']},"
                f"filter={rule['filter']}"
            ) in args

    run.side_effect = command
    apply.main([])
    assert operations == (
        ["metrics"] * len(expected["metrics"]) + ["policies"] * len(expected["policies"])
        + ["dashboards", "uptime", "sinks"]
    )
    assert fetch.call_count == 2


@pytest.mark.parametrize("fault", [
    "policy", "dashboard", "duplicate", "channel_disabled", "channel_missing", "unverified",
    "descriptor", "uptime_host", "uptime_protocol", "conflicting_cpu",
])
def test_unsafe_drift_blocks_all_writes_including_earlier_changes(monkeypatch, offline, fault):
    rows = configure(monkeypatch)
    _, fetch, run = offline
    rows["metrics"].pop(0)
    if fault == "policy":
        rows["policies"][0]["conditions"][0]["conditionThreshold"]["thresholdValue"] += 1
    elif fault == "dashboard":
        rows["dashboards"][0]["gridLayout"]["widgets"].pop()
    elif fault == "conflicting_cpu":
        cpu = next(p for p in rows["policies"] if p["displayName"] == ANALYTICS_CPU)
        cpu["displayName"] = "PaceTrellis analytics replica CPU"
    elif fault == "duplicate":
        rows["policies"].append(rows["policies"][0])
    elif fault == "channel_disabled":
        rows["channels"][0]["enabled"] = False
    elif fault == "channel_missing":
        rows["channels"].clear()
    elif fault == "unverified":
        rows["channels"][0]["verificationStatus"] = "UNVERIFIED"
    elif fault == "descriptor":
        row = next(m for m in rows["metrics"] if "metricDescriptor" in m)
        row["metricDescriptor"]["valueType"] = "INT64"
        row["filter"] = "also stale"
    elif fault == "uptime_host":
        rows["uptime"][0]["monitoredResource"]["labels"]["host"] = "other.run.app"
    else:
        rows["uptime"][0]["httpCheck"]["useSsl"] = False
    fetch.side_effect = [rows]
    with pytest.raises(RuntimeError, match="preflight|Ambiguous"):
        apply.main([])
    run.assert_not_called()


def test_repair_uptime_and_exclusion_without_replacing_other_rules(monkeypatch, offline):
    expected = configure(monkeypatch)
    _, fetch, run = offline
    old = deepcopy(expected)
    old["uptime"][0].update(name=CHECK, period="60s", timeout="25s")
    old["uptime"][0]["httpCheck"].update(path="/wrong", port=8443, validateSsl=False)
    old["exclusions"][0].update(filter="stale", disabled=True)
    old["exclusions"].append({"name": "external"})
    fetch.side_effect = [old, expected, expected, expected]
    run.side_effect = None
    apply.main([])
    apply.main([])
    update, rule = [invocation.args[0][1:] for invocation in run.call_args_list]
    assert update[:4] == ["monitoring", "uptime", "update", "hosted-check-1"]
    assert {"--period=5", "--timeout=10", "--path=/health", "--validate-ssl=true"} <= set(update)
    assert rule[:4] == ["logging", "sinks", "update", "_Default"]
    assert rule[4].startswith(f"--update-exclusion=name={EXCLUSION_NAME},")
    assert rule[4].endswith(f"filter={expected['exclusions'][0]['filter']},disabled=")


@pytest.mark.parametrize(("kind", "prior"), [
    ("uptime", {"name": CHECK, "displayName": "Productivity Intelligence hosted liveness"}),
    ("policies", {"displayName": "Productivity Intelligence 5xx rate"}),
    ("policies", {"displayName": "Productivity Intelligence dispatch delay"}),
    ("metrics", {"name": f"projects/{PROJECT}/metrics/productivity_bigquery_errors"}),
    ("exclusions", {"name": "productivity-health-success"}),
])
def test_prior_controls_cannot_be_duplicated_by_reconciliation(monkeypatch, offline, kind, prior):
    before = configure(monkeypatch)
    before[kind] = [prior]
    _, fetch, run = offline
    fetch.side_effect = [before]
    with pytest.raises(RuntimeError, match=f"{kind}:unexpected"):
        apply.main([])
    run.assert_not_called()


@pytest.mark.parametrize("display", [UPTIME_NAME, "Productivity Intelligence hosted liveness"])
def test_explicit_disable_removes_only_the_named_uptime_and_exclusion(
    monkeypatch, offline, display,
):
    before = configure(monkeypatch)
    before["uptime"][0]["displayName"] = display
    host, fetch, run = offline
    before["uptime"][0]["name"] = CHECK
    before["uptime"].append({"name": CHECK + "2", "displayName": "unrelated"})
    before["exclusions"].append({"name": "external"})
    after = configure(monkeypatch, ENABLE_UPTIME_CHECK="false", EXCLUDE_HEALTH_CHECK_LOGS="false",
                      SHUTDOWN_UPTIME_NAME=CHECK)
    fetch.side_effect = [before, deepcopy(before), after]
    run.side_effect = None
    apply.main([])
    host.assert_called_once_with(PROJECT)
    delete, rule = [invocation.args[0][1:] for invocation in run.call_args_list]
    assert delete[:4] == ["monitoring", "uptime", "delete", "hosted-check-1"]
    assert rule[:5] == [
        "logging", "sinks", "update", "_Default", f"--remove-exclusions={EXCLUSION_NAME}",
    ]


@pytest.mark.parametrize("fault", ["approval", "id", "project", "host", "path", "duplicate"])
def test_unverified_uptime_removal_blocks_all_changes(monkeypatch, offline, fault):
    before = configure(monkeypatch)
    _, fetch, run = offline
    check = before["uptime"][0]
    check["name"] = CHECK
    if fault == "id":
        check["name"] += "2"
    elif fault == "project":
        check["monitoredResource"]["labels"]["project_id"] = "other"
    elif fault == "host":
        check["monitoredResource"]["labels"]["host"] = "other.run.app"
    elif fault == "path":
        check["httpCheck"]["path"] = "/other"
    elif fault == "duplicate":
        before["uptime"].append(dict(check, name=CHECK + "2"))
    before["metrics"].pop()
    configure(monkeypatch, ENABLE_UPTIME_CHECK="false",
              SHUTDOWN_UPTIME_NAME="" if fault == "approval" else CHECK)
    fetch.side_effect = [before]
    with pytest.raises(RuntimeError, match="uptime removal blocked"):
        apply.main([])
    run.assert_not_called()


@pytest.mark.parametrize("action,pin", [
    ("resume", CHECK), ("monitoring-apply", CHECK), ("full", ""),
])
def test_automatic_suspension_preflight_requires_full_scope(monkeypatch, offline, action, pin):
    configure(monkeypatch, CLOUD_APPROVED_ACTION=action, AUTO_SUSPEND_AFTER_DEPLOY="true",
              SHUTDOWN_UPTIME_NAME=pin)
    with pytest.raises(RuntimeError, match="Cloud operation|SHUTDOWN_UPTIME_NAME"):
        apply.main(["--check-auto-suspend"])
    for operation in offline:
        operation.assert_not_called()


@pytest.mark.parametrize("fault", ["missing", "replaced", "duplicate", "host", "renamed", "path"])
def test_auto_suspend_requires_the_same_removable_check_at_every_stage(monkeypatch, offline, fault):
    before = configure(monkeypatch, CLOUD_APPROVED_ACTION="full", AUTO_SUSPEND_AFTER_DEPLOY="true",
                       SHUTDOWN_UPTIME_NAME=CHECK)
    before["uptime"][0]["name"] = CHECK
    changed = deepcopy(before)
    checks = changed["uptime"]
    if fault == "missing":
        checks.clear()
    elif fault == "replaced":
        checks[0]["name"] += "2"
    elif fault == "duplicate":
        checks.append(dict(checks[0], name=CHECK + "2"))
    elif fault == "host":
        checks[0]["monitoredResource"]["labels"]["host"] = "other.run.app"
    elif fault == "renamed":
        checks[0]["displayName"] = "renamed"
    else:
        checks[0]["httpCheck"]["path"] = "/other"

    _, fetch, run = offline
    read = Mock(return_value=checks)
    monkeypatch.setattr(apply.inventory, "gcloud_json", read)
    with pytest.raises(RuntimeError, match="uptime"):
        apply.main(["--check-auto-suspend"])
    fetch.assert_not_called()

    # Even unrelated writes must wait for a valid uptime inventory.
    fetch.side_effect = [dict(changed, metrics=[]), before, changed]
    with pytest.raises(RuntimeError, match="uptime"):
        apply.main([])
    with pytest.raises(RuntimeError, match="uptime"):
        apply.main([])
    assert fetch.call_count == 3
    run.assert_not_called()


def test_auto_suspend_accepts_existing_approved_check_without_creation(monkeypatch, offline):
    current = configure(monkeypatch, CLOUD_APPROVED_ACTION="full", AUTO_SUSPEND_AFTER_DEPLOY="true",
                        SHUTDOWN_UPTIME_NAME=CHECK)
    current["uptime"][0]["name"] = CHECK
    host, fetch, run = offline
    read = Mock(return_value=current["uptime"])
    monkeypatch.setattr(apply.inventory, "gcloud_json", read)
    apply.main(["--check-auto-suspend"])
    host.assert_called_once_with(PROJECT)
    read.assert_called_once_with(["monitoring", "uptime", "list-configs", "--project=" + PROJECT])
    fetch.assert_not_called()
    fetch.side_effect = [current, deepcopy(current)]
    apply.main([])
    assert fetch.call_count == 2
    run.assert_not_called()


def test_renamed_approved_id_is_not_absence_on_postcheck(monkeypatch, offline):
    before = configure(monkeypatch)
    _, fetch, run = offline
    check = before["uptime"][0]
    check["name"] = CHECK
    after = configure(monkeypatch, ENABLE_UPTIME_CHECK="false", SHUTDOWN_UPTIME_NAME=CHECK)
    after["uptime"].append(dict(check, displayName="renamed"))
    fetch.side_effect = [before, deepcopy(before), after]
    run.side_effect = None
    with pytest.raises(RuntimeError, match="uptime removal blocked"):
        apply.main([])
    run.assert_called_once()


@pytest.mark.parametrize("drift", ["absent", "duplicate", "target"])
def test_recheck_immediately_before_uptime_removal(monkeypatch, offline, drift):
    before = configure(monkeypatch)
    before["uptime"][0]["name"] = CHECK
    configure(monkeypatch, ENABLE_UPTIME_CHECK="false", SHUTDOWN_UPTIME_NAME=CHECK)
    changed = deepcopy(before)
    if drift == "absent":
        changed["uptime"].clear()
    elif drift == "duplicate":
        changed["uptime"].append(dict(changed["uptime"][0], name=CHECK + "2"))
    else:
        changed["uptime"][0]["httpCheck"]["path"] = "/other"
    _, fetch, run = offline
    fetch.side_effect = [before, changed]
    with pytest.raises(RuntimeError, match="uptime"):
        apply.main([])
    run.assert_not_called()


def test_deleted_or_changed_policy_during_apply_fails_the_postcheck(monkeypatch, offline):
    rows = configure(monkeypatch)
    _, fetch, run = offline
    rows["policies"].pop()
    fetch.side_effect = [rows, rows]
    run.side_effect = None
    with pytest.raises(RuntimeError, match="postcheck.*policies"):
        apply.main([])
    run.assert_called_once()
    assert fetch.call_count == 2


def test_failed_command_stops_without_leaking_provider_output(monkeypatch, offline):
    rows = configure(monkeypatch)
    _, fetch, run = offline
    rows["metrics"].clear()
    fetch.side_effect = [rows]
    run.side_effect = subprocess.CalledProcessError(1, "secret", stderr=b"secret")
    with pytest.raises(RuntimeError, match="Monitoring command failed") as failure:
        apply.main([])
    assert "secret" not in str(failure.value)
    run.assert_called_once()


def test_disabled_validation_reports_failure_without_inventory(monkeypatch, offline, capsys):
    configure(monkeypatch, ENABLE_MONITORING="false", CLOUD_APPROVED_ACTION="monitoring-validate")
    with pytest.raises(SystemExit) as exit_info:
        apply.inventory.main()
    assert exit_info.value.code == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "fail"
    assert result["missing_controls"] == ["monitoring:disabled"]
    assert not any(result["expected_counts"].values())
    for operation in offline:
        operation.assert_not_called()


def test_conflicting_cpu_alert_is_reported_even_with_the_expected_alert(monkeypatch):
    expected = configure(monkeypatch)
    actual = deepcopy(expected)
    actual["policies"].append({"displayName": "PaceTrellis analytics replica CPU"})
    assert apply.inventory.check_resources(actual, expected) == ["policies:unexpected"]
    actual["policies"][-1]["displayName"] = "Other service analytics replica CPU"
    assert not apply.inventory.check_resources(actual, expected)
