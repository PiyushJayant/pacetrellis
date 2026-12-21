import asyncio
import json
import os
import shutil
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from productivity_intelligence import analytics_tools, context_policy, runtime_store, tools
from productivity_intelligence.observability import JsonLogFormatter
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


def deployment_filters(tmp_path):
    """Run just the metric reconciliation with an in-process gcloud substitute."""
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = shutil.which(str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
    if not bash:
        pytest.skip("Bash is required for deployment filter tests")
    script = Path("setup/monitoring.sh").read_text(encoding="utf-8")
    function = script[script.index("configure_log_metric() {"):script.index("for metric in ")]
    harness = r"""
PROJECT_ID=test REGION=us-central1 ASSISTANT_SERVICE_NAME=assistant TOOLBOX_SERVICE_NAME=toolbox
gcloud() {
  if [[ "$3" == describe ]]; then
    [[ -n "${saved:-}" ]] || return 1
    echo "$saved"
    return
  fi
  saved="${7#--log-filter=}"
  printf '%s\t%s\t%s\n' "$3" "$4" "$saved"
}
for metric in mcp_failures bigquery_errors toolbox_authorization_failures startup_failures; do
  saved=""
  if [[ "$metric" == mcp_failures ]]; then saved="old filter"; fi
  configure_log_metric "$metric"
  configure_log_metric "$metric"
done
"""
    completed = subprocess.run(
        [bash, "--noprofile", "--norc", "-s"], input="set -euo pipefail\n" + function + harness,
        cwd=tmp_path, capture_output=True, text=True, check=True, timeout=25,
    )
    lines = completed.stdout.splitlines()
    assert len(lines) == 4  # No writes on the second pass.
    filters = {}
    for line in lines:
        action, name, selector = line.split("\t")
        assert action == ("update" if name == "productivity_mcp_failures" else "create")
        assert 'resource.labels.location="us-central1"' in selector
        filters[name] = selector
    return filters


def test_deployed_selectors_match_real_dependency_failures(tmp_path, caplog, monkeypatch):
    filters = deployment_filters(tmp_path)
    mcp = filters["productivity_mcp_failures"]
    query = filters["productivity_bigquery_errors"]
    assert all('resource.labels.service_name="assistant"' in f for f in (mcp, query))
    caplog.set_level("INFO", logger=runtime_store.__name__)
    monkeypatch.setattr(tools, "ToolboxSyncClient", Mock(side_effect=TimeoutError()))
    assert tools.load_toolset("task-tools") is None
    monkeypatch.setattr(runtime_store, "_invoke", Mock(side_effect=TimeoutError()))
    with pytest.raises(runtime_store.StorageUnavailable):
        asyncio.run(runtime_store.execute("session_list", {}))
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
    assert storage["severity"] == "INFO" and storage["status"] == 503
    assert f'jsonPayload.logger="{storage["logger"]}"' in mcp
    assert 'jsonPayload.status=503' in mcp
    auth = filters["productivity_toolbox_authorization_failures"]
    assert "httpRequest.status=401 OR httpRequest.status=403" in auth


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
