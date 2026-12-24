import asyncio
import json
import time
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_monitoring_apply import config_file, configure

from productivity_intelligence import analytics_tools, context_policy, runtime_store, tools
from productivity_intelligence.observability import JsonLogFormatter
from setup import monitoring_apply
from setup.monitoring_contract import from_environment
from setup.monitoring_render import backlog_event, main, manifest

TARGET = ("workflow-dispatch", "task-progress", "us-central1")


def test_runtime_dashboard_has_scoped_metrics_and_no_sensitive_dimensions():
    plan = manifest(*TARGET, replace(from_environment(), log_metrics_enabled=True))
    dashboard = json.dumps(plan["dashboard"])
    assert not plan["cloud_accessed"] and not plan["cloud_change_performed"]
    assert "cloudtasks.googleapis.com/queue/depth" in dashboard
    assert "task_attempt_delays" in dashboard and "task_attempt_count" in dashboard
    assert "ALIGN_PERCENTILE_95" in dashboard and "ALIGN_RATE" in dashboard
    assert len(plan["log_metrics"]) == 12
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
def test_untrusted_filters_are_rejected(target: tuple[str, str, str]):
    with pytest.raises(ValueError):
        manifest(*target, from_environment())


@pytest.mark.parametrize("service", ["", TARGET[0], 'svc" OR severity=INFO'])
def test_assistant_cannot_inject_filters_or_share_the_dispatch_service(service):
    with pytest.raises(ValueError):
        manifest(*TARGET, from_environment(), assistant_service=service)


def emitted(caplog, logger):
    return [
        json.loads(JsonLogFormatter().format(record))
        for record in caplog.records if record.name == logger
    ]


@pytest.mark.parametrize("reason,limit", [("tool_calls", 24), ("repeated_read", 2)])
def test_assistant_metrics_follow_real_callback_counts_and_first_block(caplog, reason, limit):
    plan = manifest(
        *TARGET, replace(from_environment(), log_metrics_enabled=True),
        assistant_service="my-assistant",
    )
    prefix = "productivity_my_assistant_"
    metrics = {
        m["name"].removeprefix(prefix): m for m in plan["log_metrics"]
        if m["name"].startswith(prefix)
    }
    assert set(metrics) == {"tool_calls", "blocked_tool_calls", "blocked_repeated_read"}
    caplog.set_level("INFO", logger="productivity.model")
    token = context_policy.request_budget.set(context_policy.ModelBudget(time.monotonic()))
    try:
        ctx = SimpleNamespace(agent_name="root", invocation_id="turn")
        context_policy.check_model_budget(ctx, None)
        tool = SimpleNamespace(name="list_notes")
        for n in range(limit):
            args = {"tag": f"private-{n}" if reason == "tool_calls" else "private-tag"}
            assert context_policy.check_tool_budget(tool, args, ctx) is None
        response = SimpleNamespace(usage_metadata=SimpleNamespace(total_token_count=8))
        context_policy.record_model_usage(ctx, response)
        for _ in range(2):
            assert context_policy.check_tool_budget(tool, args, ctx)["status"] == "blocked"
        assert context_policy.check_model_budget(ctx, None).turn_complete
    finally:
        context_policy.request_budget.reset(token)
    sample, stopped, model = emitted(caplog, "productivity.model")
    assert sample["tool_calls"] == stopped["tool_calls"] == limit
    assert stopped["budget_limit"] == model["budget_limit"] == reason
    assert stopped["severity"] == "WARNING"
    assert "private-" not in json.dumps([sample, stopped, model])
    assert metrics["tool_calls"]["valueExtractor"] == "EXTRACT(jsonPayload.tool_calls)"
    buckets = metrics["tool_calls"]["bucketOptions"]["linearBuckets"]
    assert buckets["width"] == 1 and buckets["numFiniteBuckets"] > context_policy.MAX_TOOL_CALLS
    assert "jsonPayload.tool_calls:*" in metrics["tool_calls"]["filter"]
    assert f'jsonPayload.message="{sample["message"]}"' in metrics["tool_calls"]["filter"]
    selector = metrics[f"blocked_{reason}"]["filter"]
    assert f'jsonPayload.budget_limit="{reason}"' in selector
    assert f'jsonPayload.message="{stopped["message"]}"' in selector
    assert model["message"] not in selector
    for metric in metrics.values():
        assert 'jsonPayload.logger="productivity.model"' in metric["filter"]
        assert 'resource.labels.service_name="my-assistant"' in metric["filter"]
        assert TARGET[0] not in metric["filter"]
        assert not metric.get("labelExtractors")
        widget = next(
            w for w in plan["dashboard"]["gridLayout"]["widgets"]
            if w["title"] == metric["description"]
        )
        assert "my-assistant" in json.dumps(widget) and TARGET[0] not in json.dumps(widget)


def deployment_filters(monkeypatch):
    """Exercise the approved apply path twice using a stateful command double."""
    with monkeypatch.context() as patch:
        actual = configure(patch, ENABLE_WORKFLOW_DISPATCH="false", ENABLE_UPTIME_CHECK="false")
        actual["metrics"] = [{"name": "productivity_mcp_failures", "filter": "old filter"}]
        writes = []

        def command(args, **kwargs):
            assert args[1:3] == ["logging", "metrics"]
            action, name = args[3:5]
            resource = config_file(args)
            assert 'resource.labels.location="us-central1"' in resource["filter"]
            if name == "productivity_mcp_failures":
                assert action == "update"
                actual["metrics"][0].update(resource)
            else:
                assert action == "create" and resource["name"] == name
                actual["metrics"].append(resource)
            writes.append(name)

        patch.setattr(monitoring_apply.inventory, "fetch_inventory", lambda _: deepcopy(actual))
        patch.setattr(monitoring_apply.subprocess, "run", command)
        monitoring_apply.main([])
        assert len(set(writes)) == len(writes) == 6
        monitoring_apply.main([])
        assert len(writes) == 6
        return {metric["name"]: metric["filter"] for metric in actual["metrics"]}


def test_deployed_selectors_match_real_dependency_failures(caplog, monkeypatch, approved_operation):
    filters = deployment_filters(monkeypatch)
    quota = filters["productivity_tenant_quota_denials"]
    assert 'jsonPayload.message="Tenant quota stopped request"' in quota
    assert 'jsonPayload.budget_limit="tenant_quota"' in quota
    assert 'jsonPayload.budget_limit="quota_unavailable"' in quota
    model = filters["productivity_model_budget_exhaustion"]
    assert 'jsonPayload.message="model budget exhausted"' in model
    for selector in (model, quota):
        assert 'jsonPayload.logger="productivity.model"' in selector
        assert 'resource.labels.service_name="assistant"' in selector
    mcp = filters["productivity_mcp_failures"]
    query = filters["productivity_bigquery_errors"]
    assert all('resource.labels.service_name="assistant"' in f for f in (mcp, query))
    caplog.set_level("INFO", logger=runtime_store.__name__)
    monkeypatch.setattr(tools, "ToolboxSyncClient", Mock(side_effect=TimeoutError()))
    assert tools.load_toolset("task-tools") is None
    monkeypatch.setattr(runtime_store, "_invoke", Mock(side_effect=TimeoutError()))
    with pytest.raises(runtime_store.StorageUnavailable):
        asyncio.run(runtime_store.execute("session_summaries", {}))
    monkeypatch.setattr(analytics_tools, "require_retained_start", Mock())
    monkeypatch.setattr(analytics_tools, "current_tenant_id", lambda: "tenant")
    monkeypatch.setattr(analytics_tools, "current_subject_id", lambda: "subject")
    client = Mock()
    client.query.side_effect = TimeoutError()
    monkeypatch.setattr(analytics_tools.bigquery, "Client", lambda **kwargs: client)
    with pytest.raises(analytics_tools.AnalyticsUnavailableError):
        analytics_tools.get_productivity_trends("2026-01-01", "2026-01-02", "day")
    startup, = emitted(caplog, tools.__name__)
    timeout, = emitted(caplog, analytics_tools.__name__)
    storage, = emitted(caplog, runtime_store.__name__)
    for record, selector in ((startup, mcp), (timeout, query)):
        assert record["severity"] == "WARNING"
        assert f'severity>=WARNING AND jsonPayload.logger="{record["logger"]}"' in selector
    assert f'jsonPayload.message:"{startup["message"].split(" task-tools")[0]}"' in mcp
    assert f'jsonPayload.message="{timeout["message"]}"' in query
    assert storage["workflow_operation"] == "session_summaries"
    assert storage["severity"] == "INFO" and storage["status"] == 503
    assert f'jsonPayload.logger="{storage["logger"]}"' in mcp
    assert 'jsonPayload.status=503' in mcp
    auth = filters["productivity_toolbox_authorization_failures"]
    assert "httpRequest.status=401 OR httpRequest.status=403" in auth


def test_backlog_snapshot_accepts_only_three_aggregate_integers(tmp_path, monkeypatch, capsys):
    data = {"oldest_pending_seconds": 310, "expired_goal_leases": 2, "expired_workflow_leases": 1}
    for change in ({"tenant_id": "private"}, {"expired_goal_leases": True},
                   {"oldest_pending_seconds": -1}, {"expired_workflow_leases": 1.5}):
        with pytest.raises(ValueError):
            backlog_event(data | change, *TARGET)
    snapshot = tmp_path / "backlog.json"
    snapshot.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr("sys.argv", [
        "monitoring_render", "--service", TARGET[0], "--queue", TARGET[1], "--region", TARGET[2],
        "--backlog-snapshot", str(snapshot),
    ])
    main()
    assert json.loads(capsys.readouterr().out) == {
        **data, "logger": "productivity.dispatch.backlog", "service": TARGET[0],
        "queue": TARGET[1], "region": TARGET[2],
    }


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
            "--assistant-service",
            "my-assistant",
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
