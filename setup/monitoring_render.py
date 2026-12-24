"""Render Cloud Monitoring and Logging resources offline. Never call an API."""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from productivity_intelligence.resource_names import QUEUE_ID, SERVICE_ID
from setup.monitoring_contract import ObservabilityContract, from_environment

_SERVICE = re.compile(SERVICE_ID)
_BACKLOG = {
    "oldest_pending_seconds", "expired_goal_leases", "expired_workflow_leases",
}
_BACKLOG_LOGGER = "productivity.dispatch.backlog"


def backlog_event(snapshot: dict, service: str, queue: str, region: str) -> dict:
    """Format the aggregate column from runtime_metrics.sql for an approved log collector."""
    if (
        not isinstance(snapshot, dict) or set(snapshot) != _BACKLOG
        or any(type(value) is not int or value < 0 for value in snapshot.values())
        or not _SERVICE.fullmatch(service)
        or not re.fullmatch(QUEUE_ID, queue)
        or not re.fullmatch(r"[a-z]+-[a-z]+[0-9]+", region)
    ):
        raise ValueError("Invalid dispatch backlog snapshot")
    return {
        "logger": _BACKLOG_LOGGER, "service": service, "queue": queue, "region": region,
        **snapshot,
    }


def manifest(
    service: str,
    queue: str,
    region: str,
    contract: ObservabilityContract,
    *,
    assistant_service: str | None = None,
) -> dict[str, Any]:
    contract.validate()
    if not (
        _SERVICE.fullmatch(service)
        and (assistant_service is None or _SERVICE.fullmatch(assistant_service))
        and assistant_service != service
        and re.fullmatch(QUEUE_ID, queue)
        and re.fullmatch(r"[a-z]+-[a-z]+[0-9]+", region)
    ):
        raise ValueError("Invalid service, queue or region")
    location = f'resource.labels.location="{region}"'

    def run_scope(name: str) -> str:
        return (
            f'resource.type="cloud_run_revision" AND resource.labels.service_name="{name}"'
            f" AND {location}"
        )

    run = run_scope(service)
    tasks = f'resource.type="cloud_tasks_queue" AND resource.labels.queue_id="{queue}"'
    tasks = f"{tasks} AND {location}"
    log_metrics: list[dict[str, Any]] = []
    widgets = []

    def chart(title: str, resource: str, metric: str, align: str, reduce: str) -> None:
        series = {
            "filter": f'{resource} AND metric.type="{metric}"',
            "aggregation": {
                "alignmentPeriod": f"{contract.alignment_seconds}s",
                "perSeriesAligner": "ALIGN_" + align,
                "crossSeriesReducer": "REDUCE_" + reduce,
            },
        }
        widgets.append(
            {
                "title": title,
                "xyChart": {
                    "dataSets": [
                        {
                            "timeSeriesQuery": {"timeSeriesFilter": series},
                            "plotType": "LINE",
                        }
                    ]
                },
            }
        )

    prefix = "cloudtasks.googleapis.com/queue/"
    # Queue age can continue rising without attempts. Pair measured delay with
    # sustained depth, then use a separate aggregate snapshot for durable jobs.
    alerts = {
        "Productivity Intelligence sustained dispatch queue": {
            "selector": f'{tasks} AND metric.type="{prefix}depth"',
            "threshold": 0, "align": "MIN", "reduce": "MAX", "duration": "300s",
        },
        "Productivity Intelligence dispatch delay": {
            "selector": f'{tasks} AND metric.type="{prefix}task_attempt_delays"',
            "threshold": 300_000, "align": "PERCENTILE_95", "reduce": "MAX", "duration": "0s",
        },
    }
    chart("Queue depth (peak)", tasks, prefix + "depth", "MAX", "SUM")
    chart("Delivery attempts per second", tasks, prefix + "task_attempt_count", "RATE", "SUM")
    chart("Dispatch delay p95 (ms)", tasks, prefix + "task_attempt_delays", "PERCENTILE_95", "MAX")
    chart(
        "HTTP 5xx per second",
        run + ' AND metric.labels.response_code_class="5xx"',
        "run.googleapis.com/request_count",
        "RATE",
        "SUM",
    )

    def logged(
        title: str, suffix: str, selector: str, field: str = "", *,
        source: str = service, logger: str = "productivity_intelligence.dispatch",
    ) -> None:
        name = f"productivity_{source.replace('-', '_')}_{suffix}"
        scope = run_scope(source)
        if field:
            selector += f" AND jsonPayload.{field}:*"
        resource: dict[str, Any] = {
            "name": name,
            "description": title,
            "filter": f'{scope} AND jsonPayload.logger="{logger}" AND {selector}',
        }
        if field:
            # Integer tool counts need separate buckets near the cap. Other
            # distributions cover a much wider range of latencies and batch sizes.
            buckets = (
                {"linearBuckets": {"numFiniteBuckets": 32, "width": 1, "offset": -0.5}}
                if field == "tool_calls"
                else {"exponentialBuckets": {"numFiniteBuckets": 18, "growthFactor": 2, "scale": 1}}
            )
            resource.update(
                metricDescriptor={
                    "metricKind": "DELTA",
                    "valueType": "DISTRIBUTION",
                    "unit": "ms" if field == "latency_ms" else "1",
                },
                valueExtractor=f"EXTRACT(jsonPayload.{field})",
                bucketOptions=buckets,
            )
        log_metrics.append(resource)
        chart(
            title,
            scope,
            "logging.googleapis.com/user/" + name,
            "PERCENTILE_95" if field else "RATE",
            "MAX" if field else "SUM",
        )

    if contract.log_metrics_enabled:
        # The maintenance query emits only counts and age. It runs outside the
        # worker and needs a separately authorized collector in this project.
        for suffix, title, predicate in (
            ("stalled_jobs", "stalled dispatch job age", "jsonPayload.oldest_pending_seconds>=300"),
            ("expired_leases", "expired lease backlog",
             "(jsonPayload.expired_goal_leases>0 OR jsonPayload.expired_workflow_leases>0)"),
        ):
            name = f"productivity_{service.replace('-', '_')}_{suffix}"
            scope = 'resource.type="global"'
            log_metrics.append({
                "name": name, "description": title,
                "filter": (
                    f'{scope} AND jsonPayload.logger="{_BACKLOG_LOGGER}" '
                    f'AND jsonPayload.service="{service}" AND jsonPayload.region="{region}" '
                    f'AND jsonPayload.queue="{queue}" AND {predicate}'
                ),
            })
            metric = "logging.googleapis.com/user/" + name
            chart(title.capitalize() + " per second", scope, metric, "RATE", "SUM")
            alerts["Productivity Intelligence " + title] = {
                "selector": f'{scope} AND metric.type="{metric}"',
                "threshold": 0, "align": "RATE", "reduce": "SUM", "duration": "0s",
            }
        logged(
            "Worker latency p95, slowest revision (ms)",
            "worker_latency",
            'jsonPayload.workflow_operation=~"^work[.]"',
            "latency_ms",
        )
        logged(
            "Jobs enqueued per scan p95",
            "scan_enqueued",
            'jsonPayload.workflow_operation="scan"',
            "dispatch_enqueued",
        )
        logged(
            "Repeated queue names per scan p95",
            "scan_duplicates",
            'jsonPayload.workflow_operation="scan"',
            "dispatch_duplicates",
        )
        for status in ("completed", "duplicate", "failed", "stale", "denied", "retry"):
            logged(
                f"Worker {status} per second",
                f"work_{status}",
                f'jsonPayload.workflow_operation="work.{status}"',
            )
        logged(
            "Scanner retries per second",
            "scan_retry",
            'jsonPayload.workflow_operation="scan.retry"',
        )
        if assistant_service:
            # Model callbacks emit cumulative counters at each completion, not
            # a final request total. A tool stop can also cause a later model
            # stop, so count only the first blocked tool callback.
            logged(
                "Tool reservations observed at model completion p95",
                "tool_calls",
                'jsonPayload.message="model response completed"',
                "tool_calls",
                source=assistant_service,
                logger="productivity.model",
            )
            for reason, label in (("tool_calls", "tool cap"), ("repeated_read", "repeated read")):
                logged(
                    f"Requests stopped by {label} per second",
                    f"blocked_{reason}",
                    'severity>=WARNING AND jsonPayload.message="tool budget exhausted" '
                    f'AND jsonPayload.budget_limit="{reason}"',
                    source=assistant_service,
                    logger="productivity.model",
                )

    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "evidence_type": "runtime_monitoring_plan",
        "cloud_accessed": False,
        "cloud_change_performed": False,
        "log_metrics": log_metrics,
        "alert_signals": alerts,
        "dashboard": {
            "displayName": f"Workflow dispatch · {service} · {region}",
            "gridLayout": {"columns": "2", "widgets": widgets},
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    for option in ("service", "queue", "region"):
        parser.add_argument("--" + option, required=True)
    parser.add_argument("--assistant-service", help="Include model and tool budget metrics")
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--backlog-snapshot", type=Path,
                        help="Format only the dispatch_backlog JSON column. No upload.")
    args = parser.parse_args()
    if args.backlog_snapshot:
        if args.evidence or args.assistant_service:
            parser.error("Backlog snapshots cannot be combined with plan output options")
        snapshot = json.loads(args.backlog_snapshot.read_text(encoding="utf-8"))
        print(json.dumps(backlog_event(snapshot, args.service, args.queue, args.region)))
        return
    plan = manifest(
        args.service, args.queue, args.region, from_environment(),
        assistant_service=args.assistant_service,
    )
    rendered = json.dumps(plan, indent=2, sort_keys=True) + "\n"
    if args.evidence:
        args.evidence.write_text(rendered, encoding="utf-8")
    print(rendered, end="")


if __name__ == "__main__":
    main()
