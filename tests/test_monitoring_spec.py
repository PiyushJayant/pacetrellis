"""Validate desired monitoring resources without credentials or provider calls."""

import json
from dataclasses import replace

import pytest

from setup.monitoring_contract import ObservabilityContract
from setup.monitoring_render import manifest
from setup.monitoring_spec import (
    EXCLUSION_NAME,
    LOG_METRICS,
    LOG_POLICY_NAMES,
    POLICIES,
    UPTIME_NAME,
    desired_resources,
)

HOST = "assistant.example.run.app"
CHANNEL = "projects/test-project/notificationChannels/"
CONTRACT = ObservabilityContract(120, 3, 1710, 86, 72, True, True, True)


@pytest.fixture(autouse=True)
def target(monkeypatch):
    for name, value in {
        "GOOGLE_CLOUD_PROJECT": "test-project", "REGION": "us-central1",
        "ASSISTANT_SERVICE_NAME": "assistant", "TOOLBOX_SERVICE_NAME": "toolbox",
        "PRIVACY_JOB_NAME": "privacy",
        "ALLOYDB_REGION": "us-east1", "ALLOYDB_INSTANCE": "primary-db",
        "ANALYTICS_ALLOYDB_INSTANCE": "analytics-db",
        "ENABLE_MONITORING": "true", "EXCLUDE_HEALTH_CHECK_LOGS": "true",
        "MONITORING_NOTIFICATION_CHANNELS": f"{CHANNEL}42,{CHANNEL}21",
        "UPTIME_CHECK_PERIOD_MINUTES": "10", "ENABLE_WORKFLOW_DISPATCH": "false",
        "WORKER_SERVICE_NAME": "", "DISPATCH_QUEUE": "", "DISPATCH_SCHEDULER_NAME": "",
    }.items():
        monkeypatch.setenv(name, value)


def test_provider_resources_are_deterministic_and_policy_thresholds_follow_contract():
    resources = desired_resources(CONTRACT, HOST)
    assert set(resources) == {
        "policies", "metrics", "uptime", "exclusions", "channels", "dashboards"
    }
    assert resources == json.loads(json.dumps(desired_resources(CONTRACT, HOST)))
    assert not resources["dashboards"]
    channels = [CHANNEL + "21", CHANNEL + "42"]
    assert resources["channels"] == [{"name": name, "enabled": True} for name in channels]
    assert {p["displayName"] for p in resources["policies"]} == POLICIES
    assert {m["name"] for m in resources["metrics"]} == LOG_METRICS
    expected = {
        "5xx rate": (3, "RATE", "SUM", 'metric.labels.response_code_class="5xx"'),
        "p95 latency": (1710, "PERCENTILE_95", "MAX", "run.googleapis.com/request_latencies"),
        "AlloyDB connections": (86, "MAX", "MAX", 'resource.labels.instance_id="primary-db"'),
        "analytics instance CPU": (72, "MAX", "MAX", 'resource.labels.instance_id="analytics-db"'),
        "privacy job failures": (
            0, "RATE", "SUM", "run.googleapis.com/job/completed_execution_count",
        ),
    }
    for policy in resources["policies"]:
        assert policy["enabled"] and policy["combiner"] == "OR"
        assert policy["notificationChannels"] == channels
        condition, = policy["conditions"]
        threshold = condition["conditionThreshold"]
        assert threshold["comparison"] == "COMPARISON_GT"
        name = policy["displayName"].removeprefix("Productivity Intelligence ")
        immediate = {"privacy job failures", "tenant quota denials", "model budget exhaustion"}
        assert threshold["trigger"] == {"count": 1}
        assert threshold["duration"] == ("0s" if name in immediate else "300s")
        value, align, reduce, scope = expected.get(
            name, (0, "RATE", "SUM", "logging.googleapis.com/user/productivity_")
        )
        assert threshold["thresholdValue"] == value
        assert threshold["aggregations"] == [{
            "alignmentPeriod": "120s", "perSeriesAligner": "ALIGN_" + align,
            "crossSeriesReducer": "REDUCE_" + reduce,
        }]
        assert scope in threshold["filter"]
        location = "us-east1" if "instance_id" in scope else "us-central1"
        assert f'resource.labels.location="{location}"' in threshold["filter"]
    for metric in resources["metrics"]:
        assert 'resource.labels.location="us-central1"' in metric["filter"]
        assert "labelExtractors" not in metric
        assert sum(
            metric["name"] in p["conditions"][0]["conditionThreshold"]["filter"]
            for p in resources["policies"]
        ) == 1


def test_uptime_and_log_exclusions_bind_only_the_assistant():
    resources = desired_resources(CONTRACT, HOST)
    assert resources["uptime"] == [{
        "displayName": UPTIME_NAME,
        "monitoredResource": {"type": "uptime_url",
                              "labels": {"host": HOST, "project_id": "test-project"}},
        "httpCheck": {"useSsl": True, "validateSsl": True, "path": "/health", "port": 443},
        "period": "600s", "timeout": "10s",
    }]
    exclusion, = resources["exclusions"]
    assert exclusion["name"] == EXCLUSION_NAME and exclusion["disabled"] is False
    assert 'resource.labels.service_name="assistant"' in exclusion["filter"]
    assert "httpRequest.status<400" in exclusion["filter"]
    assert all(path in exclusion["filter"] for path in ("/health", "/healthz", "/readyz"))


@pytest.mark.parametrize("enabled", [False, True])
def test_dispatch_reuses_the_runtime_dashboard_and_only_enabled_metrics(monkeypatch, enabled):
    monkeypatch.setenv("ENABLE_WORKFLOW_DISPATCH", "true")
    monkeypatch.setenv("DISPATCH_SCHEDULER_NAME", "scan")
    monkeypatch.setenv("WORKER_SERVICE_NAME", "worker")
    monkeypatch.setenv("DISPATCH_QUEUE", "workflow")
    contract = replace(CONTRACT, log_metrics_enabled=enabled)
    resources = desired_resources(contract, HOST)
    runtime = manifest("worker", "workflow", "us-central1", contract, assistant_service="assistant")
    assert resources["dashboards"] == [runtime["dashboard"]]
    assert resources["metrics"][len(LOG_METRICS):] == runtime["log_metrics"]
    assert len(resources["metrics"]) == (21 if enabled else 0)
    policies = {p["displayName"] for p in resources["policies"]}
    assert sorted(policies) == contract.manifest()["required_alert_policies"]
    required = contract.manifest()["required_log_metrics"]
    assert required == sorted(m["name"] for m in resources["metrics"])
    assert set(runtime["alert_signals"]) <= policies
    assert resources == desired_resources(contract, HOST)
    if enabled:
        assert len({m["name"] for m in resources["metrics"]}) == 21
        startup = next(m for m in resources["metrics"] if m["name"].endswith("startup_failures"))
        assert 'resource.labels.service_name="worker"' in startup["filter"]
    else:
        assert "logging.googleapis.com" not in json.dumps(resources)
        assert policies == POLICIES - LOG_POLICY_NAMES | set(runtime["alert_signals"])


def test_privacy_execution_is_job_scoped_even_without_log_metrics():
    plan = desired_resources(replace(CONTRACT, log_metrics_enabled=False), HOST)
    privacy, = (p for p in plan["policies"] if p["displayName"].endswith("privacy job failures"))
    selector = privacy["conditions"][0]["conditionThreshold"]["filter"]
    assert 'resource.type="cloud_run_job"' in selector
    assert 'resource.labels.job_name="privacy"' in selector
    assert 'metric.labels.result="failed"' in selector
    assert 'run.googleapis.com/job/completed_execution_count' in selector


def test_dispatch_alerts_measure_durable_backlog_and_queue_independently(monkeypatch):
    monkeypatch.setenv("ENABLE_WORKFLOW_DISPATCH", "true")
    monkeypatch.setenv("DISPATCH_SCHEDULER_NAME", "scan")
    monkeypatch.setenv("WORKER_SERVICE_NAME", "worker")
    monkeypatch.setenv("DISPATCH_QUEUE", "workflow")
    resources = desired_resources(CONTRACT, HOST)
    alerts = {
        p["displayName"].removeprefix("Productivity Intelligence "):
        p["conditions"][0]["conditionThreshold"] for p in resources["policies"]
    }
    assert alerts["sustained dispatch queue"]["aggregations"][0]["perSeriesAligner"] == "ALIGN_MIN"
    assert alerts["dispatch delay"]["thresholdValue"] == 300_000
    for name in ("sustained dispatch queue", "dispatch delay"):
        assert 'resource.labels.queue_id="workflow"' in alerts[name]["filter"]
        assert 'resource.labels.location="us-central1"' in alerts[name]["filter"]
    for name, suffix, predicate in (
        ("stalled dispatch job age", "stalled_jobs", "oldest_pending_seconds>=300"),
        ("expired lease backlog", "expired_leases", "expired_workflow_leases>0"),
    ):
        metric = "productivity_worker_" + suffix
        assert metric in alerts[name]["filter"]
        row, = (m for m in resources["metrics"] if m["name"] == metric)
        assert predicate in row["filter"]
        assert 'jsonPayload.service="worker"' in row["filter"]
        assert 'jsonPayload.queue="workflow"' in row["filter"]
        assert 'jsonPayload.region="us-central1"' in row["filter"]
        assert "labelExtractors" not in row


def test_optional_controls_can_be_disabled_independently(monkeypatch):
    monkeypatch.setenv("MONITORING_NOTIFICATION_CHANNELS", "")
    monkeypatch.setenv("EXCLUDE_HEALTH_CHECK_LOGS", "false")
    contract = replace(CONTRACT, uptime_enabled=False, notification_channels_required=False)
    resources = desired_resources(contract, "")
    assert not resources["channels"] and not resources["uptime"] and not resources["exclusions"]
    assert all(p["notificationChannels"] == [] for p in resources["policies"])
    assert len(resources["policies"]) == 11
    monkeypatch.setenv("ENABLE_MONITORING", "false")
    assert all(rows == [] for rows in desired_resources(CONTRACT, "").values())


@pytest.mark.parametrize("channel", [
    "", "42", "projects/other-project/notificationChannels/42", CHANNEL + "0",
    CHANNEL + "01", CHANNEL + "42 ", CHANNEL + "42,", CHANNEL + "not-a-number",
    CHANNEL + "1," + CHANNEL + "1", CHANNEL + "1/extra",
])
def test_channels_are_unique_project_scoped_resource_names(monkeypatch, channel):
    monkeypatch.setenv("MONITORING_NOTIFICATION_CHANNELS", channel)
    with pytest.raises(ValueError, match="notification channel"):
        desired_resources(CONTRACT, HOST)


@pytest.mark.parametrize(("name", "value"), [
    ("GOOGLE_CLOUD_PROJECT", "bad"), ("GOOGLE_CLOUD_PROJECT", "test-project/extra"),
    ("REGION", "us-central1/other"), ("ALLOYDB_REGION", "../us-west1"),
    ("ALLOYDB_INSTANCE", ""), ("ANALYTICS_ALLOYDB_INSTANCE", 'db" OR enabled'),
    ("ASSISTANT_SERVICE_NAME", "assistant-"), ("TOOLBOX_SERVICE_NAME", "assistant"),
    ("PRIVACY_JOB_NAME", 'privacy" OR true'),
    ("EXCLUDE_HEALTH_CHECK_LOGS", "1"), ("ENABLE_WORKFLOW_DISPATCH", "yes"),
    ("ENABLE_MONITORING", ""), ("UPTIME_CHECK_PERIOD_MINUTES", "2"),
])
def test_settings_cannot_escape_their_selector(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        desired_resources(CONTRACT, HOST)


@pytest.mark.parametrize("host", [
    "", "https://assistant.run.app", "assistant.example/health", "127.0.0.1",
    "name@assistant.run.app", "assistant.run.app:443", "assistant.run.app?foo",
])
def test_uptime_requires_a_bare_hostname(host):
    with pytest.raises(ValueError, match="hostname"):
        desired_resources(CONTRACT, host)


@pytest.mark.parametrize(("worker", "queue"), [
    ("", "queue"), ("worker", ""), ("assistant", "queue"), ("toolbox", "queue"),
    ("worker", "../other"), ('worker" OR severity=ERROR', "queue"),
])
def test_dispatch_requires_valid_dedicated_targets(monkeypatch, worker, queue):
    monkeypatch.setenv("ENABLE_WORKFLOW_DISPATCH", "true")
    monkeypatch.setenv("DISPATCH_SCHEDULER_NAME", "scan")
    monkeypatch.setenv("WORKER_SERVICE_NAME", worker)
    monkeypatch.setenv("DISPATCH_QUEUE", queue)
    with pytest.raises(ValueError):
        desired_resources(CONTRACT, HOST)


def test_disabled_monitoring_produces_no_effective_requirements(monkeypatch):
    monkeypatch.setenv("ENABLE_MONITORING", "false")
    monkeypatch.setenv("ENABLE_WORKFLOW_DISPATCH", "true")
    monkeypatch.setenv("DISPATCH_SCHEDULER_NAME", "scan")
    evidence = CONTRACT.manifest()
    assert not any(desired_resources(CONTRACT, HOST).values())
    assert evidence["required_alert_policies"] == []
    assert evidence["required_log_metrics"] == []


@pytest.mark.parametrize("flag", ["ENABLE_MONITORING", "ENABLE_WORKFLOW_DISPATCH"])
def test_mixed_case_flags_are_invalid_in_both_plan_and_manifest(monkeypatch, flag):
    monkeypatch.setenv(flag, "False")
    with pytest.raises(ValueError, match=flag):
        CONTRACT.manifest()
    with pytest.raises(ValueError, match=flag):
        desired_resources(CONTRACT, HOST)
