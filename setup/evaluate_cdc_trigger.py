"""Create and verify non-mutating evidence for the CDC migration decision."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 4
MINIMUM_SAMPLES = 100
SUSTAINED_DAYS = 7
MAX_EVIDENCE_AGE_HOURS = 24
_ACTOR_RE = re.compile(r"[A-Za-z0-9._:@/-]{3,200}")
_SOURCE_RE = re.compile(r"[A-Za-z0-9._:/-]{3,200}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _parse_strict_json(raw: str) -> dict[str, Any]:
    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON field: {key}")
            result[key] = value
        return result

    def no_constants(token: str) -> Any:
        raise ValueError(f"non-finite JSON constant: {token}")

    parsed = json.loads(raw, object_pairs_hook=no_duplicates, parse_constant=no_constants)
    if not isinstance(parsed, dict):
        raise ValueError("CDC JSON payload must be an object")
    return parsed


def _parse_timestamp(raw: Any, label: str) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} must be an ISO-8601 timestamp string")
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        raise ValueError(f"{label} must include a timezone")
    return parsed.astimezone(UTC)


def _require_identifier(value: Any, pattern: re.Pattern[str], label: str) -> str:
    if (
        not isinstance(value, str)
        or not pattern.fullmatch(value)
        or value.lower().startswith("replace-")
    ):
        raise ValueError(f"{label} is invalid or placeholder")
    return value


@dataclass(frozen=True)
class Metrics:
    p95_seconds: float
    p99_seconds: float
    read_pool_cpu_percent: float
    crud_degradation_percent: float
    concurrent_users: int
    sustained_days: int
    sample_count: int

    def validate(self) -> None:
        floats = (
            ("p95_seconds", self.p95_seconds),
            ("p99_seconds", self.p99_seconds),
            ("read_pool_cpu_percent", self.read_pool_cpu_percent),
            ("crud_degradation_percent", self.crud_degradation_percent),
        )
        for name, value in floats:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
            if value < 0:
                raise ValueError("CDC metrics cannot be negative")
        if self.p99_seconds < self.p95_seconds:
            raise ValueError("p99_seconds must not be less than p95_seconds")
        if not 0 <= self.read_pool_cpu_percent <= 100:
            raise ValueError("read_pool_cpu_percent must be between 0 and 100")
        for name, value in (
            ("concurrent_users", self.concurrent_users),
            ("sustained_days", self.sustained_days),
            ("sample_count", self.sample_count),
        ):
            if type(value) is not int:
                raise ValueError(f"{name} must be an integer")
            if value < 0:
                raise ValueError("CDC counts cannot be negative")
        if self.sample_count < MINIMUM_SAMPLES:
            raise ValueError(f"sample_count must be at least {MINIMUM_SAMPLES}")


def _breaches(metrics: Metrics) -> dict[str, bool]:
    return {
        "p95_sustained": metrics.p95_seconds > 5,
        "p99_sustained": metrics.p99_seconds > 10,
        "read_pool_cpu_sustained": metrics.read_pool_cpu_percent > 70,
        "crud_degradation_sustained": metrics.crud_degradation_percent > 10,
        "concurrency_sustained": metrics.concurrent_users >= 10,
    }


def decision(metrics: Metrics) -> dict[str, object]:
    metrics.validate()
    sustained = metrics.sustained_days >= SUSTAINED_DAYS
    warnings = {
        "p95": metrics.p95_seconds > 3,
        "p99": metrics.p99_seconds > 7,
        "read_pool_cpu": metrics.read_pool_cpu_percent > 40,
        "crud_degradation": metrics.crud_degradation_percent > 5,
        "concurrency": metrics.concurrent_users >= 5,
    }
    hard = {key: value and sustained for key, value in _breaches(metrics).items()}
    return {
        "recommendation": (
            "migrate_to_native"
            if any(hard.values())
            else "investigate"
            if any(warnings.values())
            else "remain_federated"
        ),
        "warnings": warnings,
        "hard_triggers": hard,
        "automatic_change_performed": False,
    }


def _check_days(metrics: Metrics, days: Any, start: datetime, end: datetime) -> None:
    if not isinstance(days, list) or len(days) != metrics.sustained_days:
        raise ValueError("daily_metrics must document every sustained day")
    if end - start != timedelta(days=len(days)):
        raise ValueError("daily_metrics must cover the exact measurement window")
    fields = (set(asdict(metrics)) - {"sustained_days"}) | {"window_start"}
    triggers = {key for key, value in _breaches(metrics).items() if value}
    samples = 0
    for index, row in enumerate(days):
        if not isinstance(row, dict) or set(row) != fields:
            raise ValueError("invalid daily_metrics fields")
        values = row.copy()
        timestamp = _parse_timestamp(values.pop("window_start"), "daily window_start")
        if timestamp != start + timedelta(days=index):
            raise ValueError("daily_metrics must cover consecutive 24-hour periods")
        daily = Metrics(**values, sustained_days=1)
        daily.validate()
        samples += daily.sample_count
        breaches = _breaches(daily)
        if any(not breaches[key] for key in triggers):
            raise ValueError("each claimed hard trigger must be sustained every day")
    if samples != metrics.sample_count:
        raise ValueError("aggregate sample_count does not match daily_metrics")


def _check_freshness(end: datetime, measured: datetime, current: datetime) -> None:
    if measured < end:
        raise ValueError("measured_at must not precede window_end")
    if measured > current:
        raise ValueError("CDC evidence timestamp is in the future")
    if current - end > timedelta(hours=MAX_EVIDENCE_AGE_HOURS):
        raise ValueError("CDC evidence measurement window is stale")


def build_evidence(
    metrics: Metrics,
    *,
    source: str,
    window_start: datetime,
    window_end: datetime,
    producer: str,
    reviewer: str | None = None,
    reviewed_at: datetime | None = None,
    measured_at: datetime | None = None,
    daily_metrics: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    metrics.validate()
    validated_source = _require_identifier(source, _SOURCE_RE, "source")
    validated_producer = _require_identifier(producer, _ACTOR_RE, "producer")
    start = _parse_timestamp(window_start.isoformat(), "window_start")
    end = _parse_timestamp(window_end.isoformat(), "window_end")
    if end <= start:
        raise ValueError("window_end must be after window_start")
    if end - start < timedelta(days=metrics.sustained_days):
        raise ValueError("measurement window is shorter than sustained_days")
    current = now or datetime.now(UTC)
    measured = _parse_timestamp((measured_at or current).isoformat(), "measured_at")
    _check_freshness(end, measured, current)
    _check_days(metrics, daily_metrics, start, end)
    if (reviewer is None) != (reviewed_at is None):
        raise ValueError("reviewer and reviewed_at must be provided together")
    review: dict[str, str | None]
    if reviewer is not None and reviewed_at is not None:
        validated_reviewer = _require_identifier(reviewer, _ACTOR_RE, "reviewer")
        if validated_reviewer.casefold() == validated_producer.casefold():
            raise ValueError("independent reviewer must differ from producer")
        review_ts = _parse_timestamp(reviewed_at.isoformat(), "reviewed_at")
        if not measured <= review_ts <= current:
            raise ValueError("CDC evidence review timestamp is invalid")
        review = {
            "status": "approved",
            "producer": validated_producer,
            "reviewer": validated_reviewer,
            "reviewed_at": review_ts.isoformat(),
        }
    else:
        review = {
            "status": "pending",
            "producer": validated_producer,
            "reviewer": None,
            "reviewed_at": None,
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "evidence_type": "cdc_migration_trigger",
        "source": validated_source,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "measured_at": measured.isoformat(),
        "review": review,
        "metrics": asdict(metrics),
        "daily_metrics": daily_metrics,
        **decision(metrics),
    }


def canonical_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload, separators=(",", ":"), sort_keys=True, allow_nan=False
    ).encode("utf-8")


def evidence_sha256(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(payload)).hexdigest()


def verify_evidence(
    payload: dict[str, Any],
    expected_sha256: str,
    *,
    now: datetime | None = None,
    expected_source: str | None = None,
) -> None:
    if not isinstance(payload, dict):
        raise ValueError("CDC evidence payload must be an object")
    version = payload.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise ValueError("unsupported CDC evidence schema")
    if payload.get("evidence_type") != "cdc_migration_trigger":
        raise ValueError("invalid CDC evidence type")
    if not isinstance(expected_sha256, str) or not _SHA256_RE.fullmatch(expected_sha256.lower()):
        raise ValueError("CDC evidence checksum mismatch")
    if evidence_sha256(payload) != expected_sha256.lower():
        raise ValueError("CDC evidence checksum mismatch")
    source = _require_identifier(payload.get("source"), _SOURCE_RE, "source")
    if source != expected_source:
        raise ValueError("CDC evidence source mismatch")
    window_start = _parse_timestamp(payload.get("window_start"), "window_start")
    window_end = _parse_timestamp(payload.get("window_end"), "window_end")
    measured_at = _parse_timestamp(payload.get("measured_at"), "measured_at")
    if window_end <= window_start:
        raise ValueError("window_end must be after window_start")
    current = now or datetime.now(UTC)
    _check_freshness(window_end, measured_at, current)
    raw_metrics = payload.get("metrics")
    expected_metric_fields = {
        "p95_seconds", "p99_seconds", "read_pool_cpu_percent",
        "crud_degradation_percent", "concurrent_users", "sustained_days", "sample_count",
    }
    if not isinstance(raw_metrics, dict) or set(raw_metrics) != expected_metric_fields:
        raise ValueError("CDC evidence metrics fields are invalid")
    metrics = Metrics(**raw_metrics)
    metrics.validate()
    expected_decision = decision(metrics)
    if set(payload) != {
        "schema_version", "evidence_type", "source", "window_start", "window_end",
        "measured_at", "metrics", "daily_metrics", "review", *expected_decision,
    }:
        raise ValueError("invalid CDC evidence fields")
    recorded_decision = {key: payload[key] for key in expected_decision}
    if canonical_bytes(recorded_decision) != canonical_bytes(expected_decision):
        raise ValueError("CDC evidence decision does not match its metrics")
    review = payload.get("review")
    if not isinstance(review, dict) or set(review) != {
        "status", "producer", "reviewer", "reviewed_at"
    }:
        raise ValueError("CDC evidence review metadata is invalid")
    producer = _require_identifier(review.get("producer"), _ACTOR_RE, "producer")
    reviewer = _require_identifier(review.get("reviewer"), _ACTOR_RE, "reviewer")
    if review.get("status") != "approved" or reviewer.casefold() == producer.casefold():
        raise ValueError("CDC evidence requires independent review approval")
    reviewed_at = _parse_timestamp(review.get("reviewed_at"), "reviewed_at")
    if reviewed_at < measured_at or reviewed_at > current:
        raise ValueError("CDC evidence review timestamp is invalid")
    if payload["recommendation"] != "migrate_to_native":
        raise ValueError("measured thresholds do not justify CDC activation")
    _check_days(metrics, payload["daily_metrics"], window_start, window_end)


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    evaluate = subparsers.add_parser("evaluate")
    evaluate.add_argument("metrics_json", type=Path)
    evaluate.add_argument("--source", required=True)
    evaluate.add_argument("--window-start", required=True)
    evaluate.add_argument("--window-end", required=True)
    evaluate.add_argument("--measured-at")
    evaluate.add_argument("--producer", required=True)
    evaluate.add_argument("--reviewer")
    evaluate.add_argument("--reviewed-at")
    evaluate.add_argument("--output", type=Path)
    verify = subparsers.add_parser("verify")
    verify.add_argument("evidence_json", type=Path)
    verify.add_argument("--expected-sha256", required=True)
    verify.add_argument("--expected-source", required=True)
    args = parser.parse_args()

    source_path = args.metrics_json if args.command == "evaluate" else args.evidence_json
    payload = _parse_strict_json(source_path.read_text(encoding="utf-8"))
    if args.command == "evaluate":
        daily_metrics = payload.pop("daily_metrics", None)
        evidence = build_evidence(
            Metrics(**payload),
            daily_metrics=daily_metrics,
            measured_at=_parse_timestamp(args.measured_at or args.window_end, "measured_at"),
            source=args.source,
            window_start=_parse_timestamp(args.window_start, "window_start"),
            window_end=_parse_timestamp(args.window_end, "window_end"),
            producer=args.producer,
            reviewer=args.reviewer,
            reviewed_at=(
                _parse_timestamp(args.reviewed_at, "reviewed_at")
                if args.reviewed_at is not None
                else None
            ),
        )
        rendered = json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.output:
            args.output.write_text(rendered, encoding="utf-8")
        print(rendered, end="")
        print(f"sha256={evidence_sha256(evidence)}")
        return
    verify_evidence(payload, args.expected_sha256, expected_source=args.expected_source)
    print("[OK] CDC activation evidence is current, consistent, and above threshold")


if __name__ == "__main__":
    main()
