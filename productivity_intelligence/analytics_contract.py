"""Shared personal reporting contract for the assistant and CDC reconciliation."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

EVENT_COUNTS = ("tasks_created", "tasks_completed", "notes_created", "events_scheduled")
COHORT_COUNTS = ("total_tasks", "completed_tasks", "pending_tasks", "in_progress_tasks")
MAX_QUERY_BYTES = 10 * 1024**3


def parse_scan_bytes_per_day(value: str | None) -> int | None:
    """An optional operator allowance. Never assume an unknown scan costs zero."""
    if value is None or value == "":
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,10}", value):
        raise ValueError("ANALYTICS_SCAN_BYTES_PER_DAY must be a positive integer")
    return int(value)


def require_query_budget(
    days: int, *, max_days: int, timeout_seconds: int, max_bytes: int,
    scan_bytes_per_day: int | None = None,
) -> None:
    """Enforce the existing load contract bounds before creating any client."""
    for name, value, maximum in (
        ("ANALYTICS_MAX_RANGE_DAYS", max_days, 730),
        ("ANALYTICS_QUERY_TIMEOUT_SECONDS", timeout_seconds, 300),
        ("ANALYTICS_MAX_BYTES_BILLED", max_bytes, MAX_QUERY_BYTES),
    ):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f"{name} must be between 1 and {maximum}")
    if type(days) is not int or not 1 <= days <= max_days:
        raise ValueError(f"Requested period exceeds the configured maximum of {max_days} days")
    if scan_bytes_per_day is not None:
        if type(scan_bytes_per_day) is not int or scan_bytes_per_day < 1:
            raise ValueError("ANALYTICS_SCAN_BYTES_PER_DAY must be a positive integer")
        if days * scan_bytes_per_day > max_bytes:
            raise ValueError("Requested period exceeds the configured analytics byte budget")


def require_retained_start(start: date, timezone: str, retention_days: int) -> None:
    """Exclude even a partial first day at the rolling raw-ledger cutoff."""
    if not 1 <= retention_days <= 3650:
        raise ValueError("PRIVACY_RETENTION_DAYS must be between 1 and 3650")
    midnight = datetime.combine(start, time.min, ZoneInfo(timezone))
    if midnight < datetime.now(UTC) - timedelta(days=retention_days):
        raise ValueError(
            f"Requested start predates the {retention_days}-day raw activity retention "
            f"window in {timezone}. Choose a later start date."
        )


def validate_rows(
    rows: Iterable[Any], start: date, end: date, grain: str, *, backend: str, timezone: str
) -> list[dict[str, Any]]:
    """Reject old schemas, duplicate periods, invalid counts and unapproved columns."""
    if backend not in {"federated", "native"} or grain not in {"day", "month"}:
        raise ValueError("Unsupported analytics contract")
    cohort = backend == "federated"
    counts = EVENT_COUNTS + COHORT_COUNTS if cohort else EVENT_COUNTS
    fields = {"period", *counts}
    if cohort:
        fields.add("completion_rate")
    width = 10 if grain == "day" else 7
    lower, upper = start.isoformat()[:width], end.isoformat()[:width]
    by_period: dict[str, dict[str, Any]] = {}
    for source in rows:
        row = dict(source.items())
        # Older v2 routines had identical metrics but aggregated the entire
        # tenant. Reject those rows during a staggered application rollout.
        if row.pop("reporting_contract", None) != f"personal_v1:{timezone}":
            raise ValueError("Unverified personal scope or reporting timezone")
        if set(row) != fields:
            raise ValueError("Unexpected analytics columns")
        period = row["period"]
        if (
            not isinstance(period, str)
            or len(period) != width
            or not lower <= period <= upper
            or period in by_period
        ):
            raise ValueError("Invalid or duplicate analytics period")
        iso = period if grain == "day" else period + "-01"
        if date.fromisoformat(iso).isoformat() != iso:
            raise ValueError("Noncanonical analytics period")
        if any(type(row[k]) is not int or not 0 <= row[k] < 2**63 for k in counts):
            raise ValueError("Invalid analytics count")
        if not any(row[k] for k in EVENT_COUNTS):
            raise ValueError("Empty activity bucket")
        if cohort:
            total = row["total_tasks"]
            rate = row["completion_rate"]
            if total != row["tasks_created"] or total != sum(row[k] for k in COHORT_COUNTS[1:]):
                raise ValueError("Inconsistent task cohort")
            if total == 0:
                if rate is not None:
                    raise ValueError("Unexpected rate for empty task cohort")
            elif type(rate) not in (int, float) or not math.isclose(
                rate, row["completed_tasks"] / total
            ):
                raise ValueError("Inconsistent task completion rate")
            else:
                row["completion_rate"] = round(rate, 4)
        by_period[period] = row
    return [by_period[period] for period in sorted(by_period)]
