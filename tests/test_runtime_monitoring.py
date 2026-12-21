import json
from dataclasses import replace

import pytest

from setup.observability_contract import from_environment
from setup.runtime_monitoring import main, manifest

TARGET = ("workflow-dispatch", "task-progress", "us-central1")


def test_runtime_dashboard_has_scoped_metrics_and_no_sensitive_dimensions():
    plan = manifest(*TARGET, replace(from_environment(), log_metrics_enabled=True))
    dashboard = json.dumps(plan["dashboard"])
    assert not plan["cloud_accessed"] and not plan["cloud_change_performed"]
    assert "cloudtasks.googleapis.com/queue/depth" in dashboard
    assert "task_attempt_delays" in dashboard and "task_attempt_count" in dashboard
    assert "ALIGN_PERCENTILE_95" in dashboard and "ALIGN_RATE" in dashboard
    assert len(plan["log_metrics"]) == 10
    for resource in plan["log_metrics"]:
        assert "logging.googleapis.com/user/" + resource["name"] in dashboard
        assert "workflow-dispatch" in resource["filter"] and "us-central1" in resource["filter"]
        assert not resource.get("labelExtractors")
    assert {r["valueExtractor"] for r in plan["log_metrics"] if "valueExtractor" in r} == {
        "EXTRACT(jsonPayload.latency_ms)",
        "EXTRACT(jsonPayload.dispatch_duplicates)",
        "EXTRACT(jsonPayload.dispatch_enqueued)",
    }
    for name in ("tenant_id", "job_id", "subject_id", "request_id", "session_id"):
        assert name not in json.dumps(plan)


@pytest.mark.parametrize(
    "target",
    [
        ('service" OR severity=ERROR', "queue", "us-central1"),
        ("service", "../another", "us-central1"),
        ("service", "queue", "us-central1/other"),
    ],
)
def test_untrusted_filters_are_rejected(target):
    with pytest.raises(ValueError):
        manifest(*target, from_environment())


def test_offline_cli_without_log_metrics(tmp_path, monkeypatch, capsys):
    destination = tmp_path / "resources.json"
    monkeypatch.setenv("ENABLE_LOG_METRICS", "false")
    monkeypatch.setenv("MONITORING_ALIGNMENT_SECONDS", "120")
    monkeypatch.setattr(
        "sys.argv",
        [
            "plan",
            "--service",
            TARGET[0],
            "--queue",
            TARGET[1],
            "--region",
            TARGET[2],
            "--evidence",
            str(destination),
        ],
    )
    main()
    plan = json.loads(destination.read_text(encoding="utf-8"))
    assert plan == json.loads(capsys.readouterr().out)
    assert not plan["log_metrics"]
    assert "logging.googleapis.com" not in json.dumps(plan)
    assert json.dumps(plan).count("120s") == 4
