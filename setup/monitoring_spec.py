"""Build the provider resources shared by monitoring plan, apply and drift checks."""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from setup.observability_contract import ObservabilityContract

UPTIME_NAME = "Productivity Intelligence hosted liveness"
EXCLUSION_NAME = "productivity-health-success"
_PREFIX = "Productivity Intelligence "
_LOG_POLICIES = {
    "startup_failures": _PREFIX + "startup failures",
    "toolbox_authorization_failures": _PREFIX + "Toolbox authorization failures",
    "mcp_failures": _PREFIX + "MCP failures",
    "bigquery_errors": _PREFIX + "BigQuery errors",
    "tenant_quota_denials": _PREFIX + "tenant quota denials",
    "model_budget_exhaustion": _PREFIX + "model budget exhaustion",
}
LOG_POLICY_NAMES = frozenset(_LOG_POLICIES.values())
LOG_METRICS = frozenset("productivity_" + suffix for suffix in _LOG_POLICIES)
HTTP_FAILURES = _PREFIX + "5xx rate"
P95_LATENCY = _PREFIX + "p95 latency"
DATABASE_CONNECTIONS = _PREFIX + "AlloyDB connections"
ANALYTICS_CPU = _PREFIX + "analytics instance CPU"
PRIVACY_FAILURES = _PREFIX + "privacy job failures"
POLICIES = frozenset({
    HTTP_FAILURES, P95_LATENCY, DATABASE_CONNECTIONS, ANALYTICS_CPU, PRIVACY_FAILURES,
    *LOG_POLICY_NAMES,
})
_SERVICE = r"[a-z](?:[a-z0-9-]{0,47}[a-z0-9])?"
_INSTANCE = r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
_REGION = r"[a-z]+-[a-z]+[0-9]+"
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def _identifier(key: str, pattern: str, default: str = "") -> str:
    value = os.getenv(key, default)
    if not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid {key}")
    return value


def monitoring_flag(key: str, default: str) -> bool:
    return _identifier(key, r"true|false", default) == "true"


def monitoring_enabled() -> bool:
    return monitoring_flag("ENABLE_MONITORING", "true")


def conflicts_with_analytics_cpu(display_name: str) -> bool:
    """Stop for review on another analytics CPU alert without claiming ownership."""
    return (
        display_name != ANALYTICS_CPU
        and display_name.startswith(_PREFIX + "analytics ")
        and display_name.endswith(" CPU")
    )


def _channels(project: str, required: bool) -> list[str]:
    raw = os.getenv("MONITORING_NOTIFICATION_CHANNELS", "")
    channels = raw.split(",") if raw else []
    if (
        (required and not channels) or len(set(channels)) != len(channels)
        or any(not re.fullmatch(
            rf"projects/{re.escape(project)}/notificationChannels/[1-9][0-9]*", name
        ) for name in channels)
    ):
        raise ValueError("Expected distinct notification channel names in the selected project")
    return sorted(channels)


def _dependency_filters(run: str, assistant: str, toolbox: str, worker: str) -> dict[str, str]:
    monitored = [assistant, toolbox] + ([worker] if worker else [])
    startup_scope = " OR ".join(f'resource.labels.service_name="{name}"' for name in monitored)
    app = f'{run} AND resource.labels.service_name="{assistant}"'
    return {
        "startup_failures": (
            f'{run} AND ({startup_scope}) AND textPayload:"STARTUP TCP probe failed"'
        ),
        "toolbox_authorization_failures": (
            f'{run} AND resource.labels.service_name="{toolbox}" '
            "AND (httpRequest.status=401 OR httpRequest.status=403)"
        ),
        # The private command transports report dependency outages at INFO.
        # Conflicts and access denials must not trigger those outage alerts.
        "mcp_failures": (
            f"{app} AND ("
            '(severity>=WARNING AND jsonPayload.logger="productivity_intelligence.tools" '
            'AND jsonPayload.message:"Cannot load Toolbox toolset") OR '
            '((jsonPayload.logger="productivity_intelligence.runtime_store" OR '
            'jsonPayload.logger="productivity_intelligence.task_goals") '
            'AND jsonPayload.status=503) '
            'OR textPayload:"Cannot load Toolbox toolset" OR '
            '(severity>=ERROR AND (textPayload:"MCP" OR jsonPayload.message:"MCP")))'
        ),
        "bigquery_errors": (
            f"{app} AND ("
            '(severity>=WARNING AND jsonPayload.logger="productivity_intelligence.analytics_tools" '
            'AND jsonPayload.message="Bounded productivity analytics query failed") OR '
            'textPayload:"Bounded productivity analytics query failed" OR '
            '(severity>=ERROR AND (textPayload:"BigQuery" OR jsonPayload.message:"BigQuery")))'
        ),
        "tenant_quota_denials": (
            f'{app} AND severity>=WARNING AND jsonPayload.logger="productivity.model" '
            'AND jsonPayload.message="Tenant quota stopped request" AND '
            '(jsonPayload.budget_limit="tenant_quota" '
            'OR jsonPayload.budget_limit="quota_unavailable")'
        ),
        "model_budget_exhaustion": (
            f'{app} AND severity>=WARNING AND jsonPayload.logger="productivity.model" '
            'AND jsonPayload.message="model budget exhausted"'
        ),
    }


def desired_resources(
    contract: ObservabilityContract, host: str,
) -> dict[str, list[dict[str, Any]]]:
    """Render a deterministic inventory. The caller supplies the resolved assistant hostname."""
    contract.validate()
    resources: dict[str, list[dict[str, Any]]] = {
        "policies": [], "metrics": [], "uptime": [], "exclusions": [], "dashboards": [],
        "channels": [],
    }
    if not monitoring_enabled():
        return resources
    project = _identifier("GOOGLE_CLOUD_PROJECT", r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
    region = _identifier("REGION", _REGION)
    db_region = _identifier("ALLOYDB_REGION", _REGION, region)
    assistant = _identifier("ASSISTANT_SERVICE_NAME", _SERVICE)
    toolbox = _identifier("TOOLBOX_SERVICE_NAME", _SERVICE)
    privacy = _identifier("PRIVACY_JOB_NAME", _SERVICE)
    primary = _identifier("ALLOYDB_INSTANCE", _INSTANCE)
    analytics = _identifier("ANALYTICS_ALLOYDB_INSTANCE", _INSTANCE)
    channels = _channels(project, contract.notification_channels_required)
    resources["channels"] = [{"name": name, "enabled": True} for name in channels]
    worker = ""
    if monitoring_flag("ENABLE_WORKFLOW_DISPATCH", "false"):
        worker = _identifier("WORKER_SERVICE_NAME", _SERVICE)
    if assistant == toolbox or worker in {assistant, toolbox}:
        raise ValueError("Distinct assistant, Toolbox and worker service names are required")

    def policy(
        display: str, condition: str, selector: str, threshold: int, align: str, reduce: str,
        duration: str = "300s",
    ) -> None:
        resources["policies"].append({
            "displayName": display,
            "enabled": True,
            "combiner": "OR",
            "notificationChannels": channels.copy(),
            "conditions": [{
                "displayName": condition,
                "conditionThreshold": {
                    "filter": selector,
                    "aggregations": [{
                        "alignmentPeriod": f"{contract.alignment_seconds}s",
                        "perSeriesAligner": f"ALIGN_{align}",
                        "crossSeriesReducer": f"REDUCE_{reduce}",
                    }],
                    "comparison": "COMPARISON_GT",
                    "thresholdValue": threshold,
                    "duration": duration,
                    "trigger": {"count": 1},
                },
            }],
            "documentation": {
                "content": (
                    f"Productivity Intelligence Platform alert for {project}. "
                    "Inspect service and dependency logs before rollback."
                ),
                "mimeType": "text/markdown",
            },
        })

    run = f'resource.type="cloud_run_revision" AND resource.labels.location="{region}"'
    app = f'{run} AND resource.labels.service_name="{assistant}"'
    db = (f'resource.type="alloydb.googleapis.com/Instance" '
          f'AND resource.labels.location="{db_region}"')
    policy(
        HTTP_FAILURES, "Cloud Run 5xx responses",
        f'{app} AND metric.type="run.googleapis.com/request_count" '
        'AND metric.labels.response_code_class="5xx"',
        contract.five_xx_rate_threshold, "RATE", "SUM",
    )
    policy(
        P95_LATENCY, f"Cloud Run p95 latency above {contract.p95_latency_ms} ms",
        f'{app} AND metric.type="run.googleapis.com/request_latencies"',
        contract.p95_latency_ms, "PERCENTILE_95", "MAX",
    )
    policy(
        DATABASE_CONNECTIONS,
        f"AlloyDB connections above {contract.alloydb_connection_threshold}",
        f'{db} AND resource.labels.instance_id="{primary}" '
        'AND metric.type="alloydb.googleapis.com/instance/postgres/total_connections"',
        contract.alloydb_connection_threshold, "MAX", "MAX",
    )
    policy(
        ANALYTICS_CPU,
        f"Analytics instance CPU above {contract.alloydb_cpu_threshold_percent}%",
        f'{db} AND resource.labels.instance_id="{analytics}" '
        'AND metric.type="alloydb.googleapis.com/instance/cpu/maximum_utilization"',
        contract.alloydb_cpu_threshold_percent, "MAX", "MAX",
    )
    # One failed execution matters even when the privacy job runs only once a day.
    policy(
        PRIVACY_FAILURES, "Failed privacy job execution",
        f'resource.type="cloud_run_job" AND resource.labels.location="{region}" '
        f'AND resource.labels.job_name="{privacy}" '
        'AND metric.type="run.googleapis.com/job/completed_execution_count" '
        'AND metric.labels.result="failed"', 0, "RATE", "SUM", "0s",
    )
    if contract.log_metrics_enabled:
        for suffix, selector in _dependency_filters(run, assistant, toolbox, worker).items():
            name = "productivity_" + suffix
            display = _LOG_POLICIES[suffix]
            resources["metrics"].append({
                "name": name, "filter": selector,
                "description": "Productivity deployment " + suffix.replace("_", " "),
            })
            policy(
                display, display,
                f'{run} AND metric.type="logging.googleapis.com/user/{name}"', 0, "RATE", "SUM",
                "0s" if suffix in {"tenant_quota_denials", "model_budget_exhaustion"} else "300s",
            )

    if worker:
        from setup.runtime_monitoring import manifest

        queue = _identifier("DISPATCH_QUEUE", r"[A-Za-z0-9_-]{1,100}")
        runtime = manifest(worker, queue, region, contract, assistant_service=assistant)
        resources["metrics"].extend(runtime["log_metrics"])
        resources["dashboards"].append(runtime["dashboard"])
        for display, signal in runtime["alert_signals"].items():
            policy(display, display, **signal)

    if contract.uptime_enabled:
        if not isinstance(host, str) or len(host) > 253 or not re.fullmatch(
            rf"(?:{_DNS_LABEL}\.)+[a-z]{{2,63}}", host,
        ):
            raise ValueError("Invalid assistant hostname")
        minutes = int(_identifier("UPTIME_CHECK_PERIOD", r"1|5|10|15", "5"))
        resources["uptime"].append({
            "displayName": UPTIME_NAME,
            "monitoredResource": {
                "type": "uptime_url", "labels": {"host": host, "project_id": project},
            },
            "httpCheck": {"useSsl": True, "validateSsl": True, "path": "/health", "port": 443},
            "period": f"{minutes * 60}s", "timeout": "10s",
        })

    if monitoring_flag("EXCLUDE_HEALTH_CHECK_LOGS", "true"):
        resources["exclusions"].append({
            "name": EXCLUSION_NAME, "disabled": False,
            "description": "Exclude successful productivity health requests",
            "filter": (
                f'{app} AND httpRequest.status<400 AND (httpRequest.requestUrl:"/health" OR '
                'httpRequest.requestUrl:"/healthz" OR httpRequest.requestUrl:"/readyz")'
            ),
        })
    return resources
