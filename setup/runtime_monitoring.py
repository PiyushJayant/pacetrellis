"""Render Cloud Monitoring and Logging resources offline. Never call an API."""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from setup.observability_contract import ObservabilityContract, from_environment


def manifest(
    service: str, queue: str, region: str, contract: ObservabilityContract
) -> dict[str, Any]:
    contract.validate()
    if not (
        re.fullmatch(r"[a-z](?:[a-z0-9-]{0,47}[a-z0-9])?", service)
        and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", queue)
        and re.fullmatch(r"[a-z]+-[a-z]+[0-9]+", region)
    ):
        raise ValueError("Invalid service, queue or region")
    location = f'resource.labels.location="{region}"'
    run = f'resource.type="cloud_run_revision" AND resource.labels.service_name="{service}"'
    run = f"{run} AND {location}"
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

    def logged(title: str, suffix: str, selector: str, field: str = "") -> None:
        name = f"productivity_{service.replace('-', '_')}_{suffix}"
        resource: dict[str, Any] = {
            "name": name,
            "description": title,
            "filter": f'{run} AND jsonPayload.logger="productivity_intelligence.dispatch" '
            f"AND {selector}",
        }
        if field:
            resource.update(
                metricDescriptor={
                    "metricKind": "DELTA",
                    "valueType": "DISTRIBUTION",
                    "unit": "ms" if field == "latency_ms" else "1",
                },
                valueExtractor=f"EXTRACT(jsonPayload.{field})",
                bucketOptions={
                    "exponentialBuckets": {
                        "numFiniteBuckets": 18,
                        "growthFactor": 2,
                        "scale": 1,
                    }
                },
            )
        log_metrics.append(resource)
        chart(
            title,
            run,
            "logging.googleapis.com/user/" + name,
            "PERCENTILE_95" if field else "RATE",
            "MAX" if field else "SUM",
        )

    if contract.log_metrics_enabled:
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

    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "evidence_type": "runtime_monitoring_plan",
        "cloud_accessed": False,
        "cloud_change_performed": False,
        "log_metrics": log_metrics,
        "dashboard": {
            "displayName": f"Workflow dispatch · {service} · {region}",
            "gridLayout": {"columns": "2", "widgets": widgets},
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    for option in ("service", "queue", "region"):
        parser.add_argument("--" + option, required=True)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    plan = manifest(args.service, args.queue, args.region, from_environment())
    rendered = json.dumps(plan, indent=2, sort_keys=True) + "\n"
    if args.evidence:
        args.evidence.write_text(rendered, encoding="utf-8")
    print(rendered, end="")


if __name__ == "__main__":
    main()
