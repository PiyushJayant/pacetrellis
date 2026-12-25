"""Compare scoped provider objects with the approved monitoring specification."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from typing import Any

from setup.cloud_guard import require_cloud_approval
from setup.monitoring_contract import from_environment
from setup.monitoring_spec import (
    EXCLUSION_NAME,
    LOG_METRICS,
    POLICIES,
    UPTIME_NAMES,
    conflicts_with_analytics_cpu,
    desired_resources,
    monitoring_enabled,
)

Resource = dict[str, Any]
Inventory = dict[str, list[Resource]]
KINDS = ("policies", "metrics", "uptime", "dashboards", "exclusions", "channels")


def resource_id(kind: str, row: Resource) -> str:
    field = "displayName" if kind in ("policies", "uptime", "dashboards") else "name"
    name = row.get(field)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Invalid monitoring control identifier")
    return name.rsplit("/", 1)[-1] if kind == "metrics" else name


def _matches(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and _matches(actual[key], value) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            _matches(a, e) for a, e in zip(actual, expected, strict=True)
        )
    if type(expected) in (int, float):
        return type(actual) in (int, float) and math.isfinite(actual) and actual == expected
    return type(expected) is type(actual) and expected == actual


def _equivalent(kind: str, actual: Resource, wanted: Resource) -> bool:
    # Ignore provider IDs, descriptions and creation metadata. Do not infer active
    # policies from display names or allow extra conditions to change behavior.
    row = actual.copy()
    expected = wanted.copy()
    name = actual.get("name", "")
    if not isinstance(name, str):
        return False
    if name.startswith("projects/") and not name.startswith(
        f"projects/{os.getenv('GOOGLE_CLOUD_PROJECT')}/"
    ):
        return False
    for key in ("description", "documentation"):
        expected.pop(key, None)
    if kind == "policies":
        channels = row.get("notificationChannels", [])
        if not isinstance(channels, list) or not all(isinstance(c, str) for c in channels):
            return False
        row["notificationChannels"] = sorted(channels)
        if not _matches(row, expected):
            return False
        for condition in row["conditions"]:
            threshold = condition["conditionThreshold"]
            if threshold.get("denominatorFilter") or threshold.get("denominatorAggregations"):
                return False
            if threshold.get("forecastOptions") or threshold["trigger"].get("percent"):
                return False
            if any(aggregation.get("groupByFields") for aggregation in threshold["aggregations"]):
                return False
        return True
    if kind == "metrics":
        row["name"] = resource_id(kind, row)
        if row.get("disabled", False) is not False or row.get("bucketName"):
            return False
        for key in ("labelExtractors", "valueExtractor", "bucketOptions"):
            if row.get(key) and key not in expected:
                return False
        descriptor = row.get("metricDescriptor", {})
        if not isinstance(descriptor, dict) or descriptor.get("labels"):
            return False
        if descriptor and "metricDescriptor" not in expected:
            if not _matches(descriptor, {"metricKind": "DELTA", "valueType": "INT64"}):
                return False
    elif kind == "channels":
        if row.get("verificationStatus", "VERIFIED") not in {
            "VERIFIED", "VERIFICATION_STATUS_UNSPECIFIED",
        }:
            return False
    elif kind == "exclusions":
        row.setdefault("disabled", False)
    elif kind == "uptime":
        check = row.get("httpCheck")
        if not isinstance(check, dict) or check.get("requestMethod", "GET") != "GET":
            return False
        if row.get("contentMatchers") or check.get("authInfo") or check.get("body"):
            return False
    return _matches(row, expected)


def check_resources(actual: Inventory, expected: Inventory) -> list[str]:
    """Return bounded reason codes. Provider metadata and destinations remain private."""
    faults: list[str] = []
    managed = {
        "policies": POLICIES, "metrics": LOG_METRICS,
        "uptime": UPTIME_NAMES,
        "exclusions": {EXCLUSION_NAME, "productivity-health-success"},
    }
    for kind in KINDS:
        observed = actual.get(kind)
        if not isinstance(observed, list) or not all(isinstance(row, dict) for row in observed):
            faults.append(f"{kind}:invalid_inventory")
            continue
        targets = {resource_id(kind, row): row for row in expected[kind]}
        # Include only exact former names of known controls, including dispatch.
        # Treat them as conflicts, never as permission to update or remove them.
        known = set(managed.get(kind, ()))
        if kind == "policies":
            known.update(name.replace("PaceTrellis ", "Productivity Intelligence ", 1)
                         for name in POLICIES | targets.keys())
        elif kind == "metrics":
            known.update(name.replace("pacetrellis_", "productivity_", 1)
                         for name in LOG_METRICS | targets.keys())
        indexed: dict[str, list[Resource]] = {}
        for row in observed:
            try:
                key = resource_id(kind, row)
            except ValueError:
                faults.append(f"{kind}:invalid_identifier")
                continue
            if key in targets:
                indexed.setdefault(key, []).append(row)
            elif key in known or (
                kind == "policies" and conflicts_with_analytics_cpu(key)
            ):
                faults.append(f"{kind}:unexpected")
        for index, (key, wanted) in enumerate(targets.items()):
            found = indexed.get(key, [])
            if len(found) != 1:
                faults.append(f"{kind}:{index}:" + ("duplicate" if found else "missing"))
            elif not _equivalent(kind, found[0], wanted):
                faults.append(f"{kind}:{index}:drift")
    return sorted(set(faults))


def gcloud_json(arguments: list[str]) -> Any:
    try:
        result = subprocess.run(
            [shutil.which("gcloud.cmd") or "gcloud", *arguments, "--format=json"],
            check=True, capture_output=True, text=True, timeout=60,
            env={
                k: v for k, v in os.environ.items()
                if k not in {"SMOKE_ID_TOKEN", "ASSISTANT_INVOKER_TOKEN"}
            },
        )
        return json.loads(result.stdout)
    except (ValueError, OSError, subprocess.SubprocessError):
        raise RuntimeError("Failed to read deployed monitoring inventory") from None


def assistant_host(project: str) -> str:
    data = gcloud_json([
        "run", "services", "describe", os.environ["ASSISTANT_SERVICE_NAME"],
        "--region=" + os.environ["REGION"], "--project=" + project,
    ])
    url = data["status"]["url"]
    if not re.fullmatch(r"https://[a-z0-9.-]+\.run\.app", url):
        raise ValueError("Invalid deployed assistant URL")
    return str(url).removeprefix("https://")


def fetch_inventory(project: str) -> Inventory:
    def read(*command: str) -> Any:
        return gcloud_json([*command, "--project=" + project])

    sink = read("logging", "sinks", "describe", "_Default")
    if not isinstance(sink, dict) or sink.get("disabled", False) is not False:
        raise ValueError("Default log sink unavailable")
    inventory = {
        "policies": read("monitoring", "policies", "list"),
        "metrics": read("logging", "metrics", "list"),
        "uptime": read("monitoring", "uptime", "list-configs"),
        "channels": read("monitoring", "channels", "list"),
        "dashboards": read("monitoring", "dashboards", "list"),
        "exclusions": sink.get("exclusions", []),
    }
    for rows in inventory.values():
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid deployed inventory")
    return inventory


def main() -> None:
    project = os.getenv("GOOGLE_CLOUD_PROJECT", "")
    require_cloud_approval(project, "monitoring-validate")
    contract = from_environment()
    enabled = monitoring_enabled()
    host = assistant_host(project) if enabled and contract.uptime_enabled else ""
    expected = desired_resources(contract, host)
    issues = (
        check_resources(fetch_inventory(project), expected)
        if enabled else ["monitoring:disabled"]
    )
    print(json.dumps({
        "schema_version": 2,
        "evidence_type": "deployed_observability_inventory",
        "generated_at": datetime.now(UTC).isoformat(),
        "project": project, "status": "fail" if issues else "pass",
        "missing_controls": issues,
        "expected_counts": {key: len(rows) for key, rows in expected.items()},
    }, sort_keys=True))
    if issues:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
