"""Offline observability contract and deployed-inventory validation."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup.monitoring_spec import LOG_METRICS as LOG_METRICS
from setup.monitoring_spec import LOG_POLICY_NAMES, PRIVACY_FAILURES

POLICIES = frozenset(
    {
        "Productivity Intelligence 5xx rate",
        "Productivity Intelligence p95 latency",
        "Productivity Intelligence AlloyDB connections",
        "Productivity Intelligence analytics read pool CPU",
        PRIVACY_FAILURES,
        *LOG_POLICY_NAMES,
    }
)


@dataclass(frozen=True)
class ObservabilityContract:
    alignment_seconds: int
    five_xx_rate_threshold: int
    p95_latency_ms: int
    alloydb_connection_threshold: int
    alloydb_cpu_threshold_percent: int
    uptime_enabled: bool
    log_metrics_enabled: bool
    notification_channels_required: bool

    def validate(self) -> None:
        if not 60 <= self.alignment_seconds <= 3600 or self.alignment_seconds % 60:
            raise ValueError("monitoring alignment must be 60..3600 seconds in minute steps")
        if self.five_xx_rate_threshold < 0:
            raise ValueError("5xx rate threshold must be non-negative")
        if not 1 <= self.p95_latency_ms <= 300_000:
            raise ValueError("p95 latency threshold must be 1..300000 ms")
        if self.alloydb_connection_threshold < 1:
            raise ValueError("AlloyDB connection threshold must be positive")
        if not 1 <= self.alloydb_cpu_threshold_percent <= 100:
            raise ValueError("AlloyDB CPU threshold must be 1..100 percent")

    def manifest(self) -> dict[str, object]:
        policies = POLICIES if self.log_metrics_enabled else POLICIES - LOG_POLICY_NAMES
        metrics = set(LOG_METRICS) if self.log_metrics_enabled else set()
        if _boolean("ENABLE_WORKFLOW_DISPATCH", "false"):
            from setup.runtime_monitoring import manifest

            runtime = manifest(
                os.getenv("WORKER_SERVICE_NAME", ""), os.getenv("DISPATCH_QUEUE", ""),
                os.getenv("REGION", ""), self,
                assistant_service=os.getenv("ASSISTANT_SERVICE_NAME", ""),
            )
            policies = policies.union(runtime["alert_signals"])
            metrics.update(m["name"] for m in runtime["log_metrics"])

        return {
            "schema_version": 2,
            "evidence_type": "observability_contract",
            "generated_at": datetime.now(UTC).isoformat(),
            "validated": True,
            "health_endpoint": "/health",
            "readiness_endpoint": "/readyz",
            "required_alert_policies": sorted(policies),
            "required_log_metrics": sorted(metrics),
            "thresholds": asdict(self),
        }


def _boolean(name: str, default: str) -> bool:
    value = os.getenv(name, default).lower()
    if value not in {"true", "false"}:
        raise ValueError(f"{name} must be true or false")
    return value == "true"


def from_environment() -> ObservabilityContract:
    contract = ObservabilityContract(
        alignment_seconds=int(os.getenv("MONITORING_ALIGNMENT_SECONDS", "300")),
        five_xx_rate_threshold=int(os.getenv("MONITORING_5XX_RATE_THRESHOLD", "0")),
        p95_latency_ms=int(os.getenv("MONITORING_P95_LATENCY_MS", "2000")),
        alloydb_connection_threshold=int(
            os.getenv("MONITORING_ALLOYDB_CONNECTION_THRESHOLD", "80")
        ),
        alloydb_cpu_threshold_percent=int(
            os.getenv("MONITORING_ALLOYDB_CPU_THRESHOLD", "70")
        ),
        uptime_enabled=_boolean("ENABLE_UPTIME_CHECK", "false"),
        log_metrics_enabled=_boolean("ENABLE_LOG_METRICS", "true"),
        notification_channels_required=_boolean(
            "MONITORING_REQUIRE_NOTIFICATION_CHANNELS", "false"
        ),
    )
    contract.validate()
    return contract


def validate_inventory(inventory: dict, contract: ObservabilityContract) -> list[str]:
    from setup.monitoring_spec import desired_resources
    from setup.observability_inventory import check_resources

    host = os.getenv("MONITORING_ASSISTANT_HOST", "") if contract.uptime_enabled else ""
    expected = desired_resources(contract, host)
    if not expected["policies"]:
        return ["monitoring:disabled"]
    return check_resources(inventory, expected)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--inventory", help="Canonical deployed inventory JSON")
    parser.add_argument("--evidence", default=os.getenv("OBSERVABILITY_EVIDENCE_PATH", ""))
    args = parser.parse_args()
    contract = from_environment()
    evidence = contract.manifest()
    if args.inventory:
        inventory = json.loads(Path(args.inventory).read_text(encoding="utf-8"))
        missing = validate_inventory(inventory, contract)
        evidence["inventory_validated"] = not missing
        evidence["missing_controls"] = missing
    rendered = json.dumps(evidence, indent=2, sort_keys=True) + "\n"
    if args.evidence:
        Path(args.evidence).write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    if evidence.get("inventory_validated") is False:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
