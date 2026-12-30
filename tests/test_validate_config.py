"""Deployment preflight shares the parsers used by monitoring and release probes."""

import pytest

from setup import candidate_probe, staging_probe, validate_config
from setup.env_values import probe_max_read_latency_ms
from setup.monitoring_contract import from_environment


@pytest.fixture
def settings(monkeypatch):
    for name, value in {
        "ENVIRONMENT": "demo", "COST_PROFILE": "demo", "RESOURCE_LABELS": "app=demo",
        "ASSISTANT_SERVICE_NAME": "assistant", "TOOLBOX_SERVICE_NAME": "toolbox",
        "MIGRATION_JOB_NAME": "migrate", "LIFECYCLE_JOB_PREFIX": "lifecycle",
        "PRIVACY_JOB_NAME": "privacy", "LIFECYCLE_TIMEZONE": "Asia/Kolkata",
        "PRIVACY_TIMEZONE": "America/Argentina/Buenos_Aires",
        "MONITORING_P95_LATENCY_MS": "6000", "PROBE_MAX_READ_LATENCY_MS": "5000",
        "MONITORING_5XX_REQUESTS_PER_SECOND_THRESHOLD": "0", "ENABLE_WORKFLOW_DISPATCH": "false",
        "WORKER_SERVICE_NAME": "", "DISPATCH_SCHEDULER_NAME": "", "DISPATCH_QUEUE": "",
    }.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("name,valid,invalid", [
    ("MONITORING_ALIGNMENT_SECONDS", [60, 3600], [0, 59, 90, 3660]),
    ("MONITORING_ALLOYDB_CPU_THRESHOLD_PERCENT", [1, 100], [0, 101]),
    ("MONITORING_P95_LATENCY_MS", [1, 6000, 300000], [0, 300001]),
    ("MONITORING_5XX_REQUESTS_PER_SECOND_THRESHOLD", [0, 1], [-1]),
])
def test_monitoring_and_deployment_use_same_bounds(settings, monkeypatch, name, valid, invalid):
    for value in valid:
        monkeypatch.setenv(name, str(value))
        from_environment()
        assert validate_config.validate() == "app=demo,environment=demo"
    for value in [*invalid, "1e2", ""]:
        monkeypatch.setenv(name, str(value))
        for check in (from_environment, validate_config.validate):
            with pytest.raises(ValueError):
                check()


@pytest.mark.parametrize("value", ["0", "5001", "", "1.5", "1_000", "-1"])
def test_probe_ceiling_is_independent_of_monitoring(settings, monkeypatch, value):
    assert from_environment().p95_latency_ms == 6000
    assert probe_max_read_latency_ms() == 5000
    monkeypatch.setenv("PROBE_MAX_READ_LATENCY_MS", value)
    assert from_environment().p95_latency_ms == 6000
    with pytest.raises(ValueError, match="PROBE_MAX_READ_LATENCY_MS"):
        validate_config.validate()


@pytest.mark.parametrize("plan", [candidate_probe.probe, staging_probe.staging_probe])
def test_probe_plans_reflect_configured_limit_and_fail_closed(settings, plan, monkeypatch):
    assert plan()["latency_limit_ms"] == 5000
    monkeypatch.setenv("PROBE_MAX_READ_LATENCY_MS", "5001")
    assert plan()["failure"] == "gate"
    monkeypatch.delenv("PROBE_MAX_READ_LATENCY_MS")
    assert plan()["latency_limit_ms"] == 2000
    assert not plan()["cloud_accessed"]


@pytest.mark.parametrize("base,maximum", [
    ("-1", "1"), ("1", "0.5"), ("nan", "2"), ("0", "inf"), ("bad", "2"), ("0", ""),
])
def test_deployment_rejects_invalid_retry_delays(settings, monkeypatch, base, maximum):
    monkeypatch.setenv("ANALYTICS_RETRY_BASE_SECONDS", base)
    monkeypatch.setenv("ANALYTICS_RETRY_MAX_SECONDS", maximum)
    with pytest.raises(ValueError, match="ANALYTICS_RETRY"):
        validate_config.validate()


@pytest.mark.parametrize("base,maximum", [("0", "0"), ("0.25", "2"), ("0.5", "0.5")])
def test_deployment_accepts_bounded_retry_delays(settings, monkeypatch, base, maximum):
    monkeypatch.setenv("ANALYTICS_RETRY_BASE_SECONDS", base)
    monkeypatch.setenv("ANALYTICS_RETRY_MAX_SECONDS", maximum)
    assert validate_config.validate() == "app=demo,environment=demo"


def test_deployment_derives_environment_label_and_rejects_conflicts():
    labels = validate_config.resource_labels("staging", "app=platform")
    assert labels == "app=platform,environment=staging"
    assert validate_config.resource_labels("staging", labels) == labels
    for invalid in ("environment=demo", labels + ",environment=staging", "app=platform,"):
        with pytest.raises(ValueError, match="RESOURCE_LABELS"):
            validate_config.resource_labels("staging", invalid)
