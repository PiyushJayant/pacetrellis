"""Owner-scoped synthetic load plan and independently measured seed inventory."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

from productivity_intelligence.analytics_contract import EVENT_COUNTS
from setup.runtime_release import _exact_fields, _load, _require


def fixture_plan(run: str, tenant: str, subject: str, start: date, end: date, size: int) -> dict:
    """Generate a deterministic, bounded seed specification without database access."""
    _require(size in (1_000_000, 10_000_000) and type(size) is int and start <= end)
    _require(len({run, tenant, subject}) == 3)
    reserved = {os.getenv(k, "").lower() for k in (
        "DEFAULT_TENANT_ID", "DEMO_SUBJECT_ID", "BOOTSTRAP_IDP_SUBJECT",
    )}
    _require(reserved.isdisjoint({tenant, subject}))
    for identifier in (run, tenant, subject):
        _require(str(UUID(identifier)) == identifier and UUID(identifier).int > 0)
    return {
        "run": run, "tenant": tenant, "subject": subject,
        "start": start.isoformat(), "end": end.isoformat(),
        "expected": dict.fromkeys(EVENT_COUNTS, size // 4),
    }


def validate_counts(counts: dict, size: int) -> None:
    _exact_fields(counts, set(EVENT_COUNTS))
    _require(all(type(n) is int and n == size // 4 for n in counts.values()))


def seed_inventory(
    project: str, region: str, tenant: str, subject: str, release: str | None,
    start: date, end: date, timezone: str, size: int, *, at: datetime | None = None,
) -> tuple[str, dict, str]:
    """The approved inventory is produced by a separate base-table readback."""
    path = Path(os.environ["LOAD_INVENTORY_PATH"])
    _require(path.is_absolute() and path.is_file() and not path.is_symlink())
    _require(path.resolve() == path)
    _require(not path.is_relative_to(Path(__file__).resolve().parents[1]))
    with path.open("rb") as handle:
        raw = handle.read(65537)
    digest = hashlib.sha256(raw).hexdigest()
    _require(os.environ["LOAD_INVENTORY_SHA256"] == digest)
    record = _load(raw, "base_table_inventory", at or datetime.now(UTC), timedelta(hours=1), 1, {
        "project", "region", "release_sha", "timezone", "plan", "observed", "seed_sha256",
        "before_rows", "isolated_owner",
    })
    _require(bool(release) and record["release_sha"] == release)
    _require(record["project"] == project and record["region"] == region)
    _require(record["timezone"] == timezone and record["isolated_owner"] is True)
    _require(type(record["before_rows"]) is int and record["before_rows"] == 0)
    plan = fixture_plan(record["plan"]["run"], tenant, subject, start, end, size)
    validate_counts(record["plan"]["expected"], size)
    _require(record["plan"] == plan)
    seed = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    _require(record["seed_sha256"] == hashlib.sha256(seed).hexdigest())
    validate_counts(record["observed"], size)
    return digest, record["observed"], plan["run"]


def require_cleanup(raw: bytes, load: dict, load_digest: str, approved_at: datetime) -> None:
    """Recheck the independently pinned owner, seed and cleanup at every traffic stage."""
    receipt = _load(raw, "load_cleanup", approved_at, timedelta(hours=1), 1, {
        "inventory_sha256", "load_sha256", "run", "removed", "remaining",
        "open_jobs", "temporary_paths_remaining",
    })
    size = int(os.environ["LOAD_TEST_FIXTURE_EVENTS"])
    _require(load["fixture_events_observed"] == size)
    _require(load["contract"]["range_days"] == int(os.environ["LOAD_TEST_RANGE_DAYS"]))
    measured = datetime.fromisoformat(load["generated_at"])
    _require(measured <= datetime.fromisoformat(receipt["generated_at"]))
    digest, counts, run = seed_inventory(
        load["project"], load["region"], os.environ["LOAD_TEST_TENANT_ID"],
        os.environ["LOAD_TEST_SUBJECT_ID"], load["release_sha"],
        date.fromisoformat(load["start_date"]), date.fromisoformat(load["end_date"]),
        load["reporting_timezone"], size, at=measured,
    )
    _require(receipt["run"] == run)
    _require(receipt["inventory_sha256"] == load["inventory_sha256"] == digest)
    _require(receipt["load_sha256"] == load_digest)
    validate_counts(load["observed_counts"], size)
    _require(load["observed_counts"] == counts)
    removed = dict(tasks=counts["tasks_created"], notes=counts["notes_created"],
                   events=counts["events_scheduled"], activity_events=sum(counts.values()))
    _require(receipt["removed"] == removed)
    _require(all(type(n) is int for n in receipt["removed"].values()))
    _exact_fields(receipt["remaining"], set(removed))
    for n in (*receipt["remaining"].values(), receipt["open_jobs"],
              receipt["temporary_paths_remaining"]):
        _require(type(n) is int and n == 0)
