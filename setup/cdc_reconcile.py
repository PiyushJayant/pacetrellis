"""Compare private daily event counts. Native CDC cannot verify task cohorts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from google.cloud import bigquery

# Both cloud_operations.sh and common.sh invoke this file directly by absolute path.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from productivity_intelligence.analytics_contract import (  # noqa: E402
    EVENT_COUNTS,
    parse_scan_bytes_per_day,
    require_query_budget,
    require_retained_start,
    validate_rows,
)
from productivity_intelligence.config_values import boolean, pseudonymization_key  # noqa: E402
from productivity_intelligence.tokenization import subject_token, tenant_token  # noqa: E402
from setup.cloud_guard import require_cloud_approval  # noqa: E402

SCHEMA_VERSION = 2
MAX_AGE_HOURS = 24


def _rows(result: Any, start: date, end: date, backend: str) -> list[dict[str, object]]:
    rows = validate_rows(
        result, start, end, "day", backend=backend, timezone=os.environ["DEFAULT_TIMEZONE"]
    )
    return [{key: row[key] for key in ("period", *EVENT_COUNTS)} for row in rows]


def _scope() -> dict[str, object]:
    """Bind the measurement to its deployment and subject without exporting identifiers."""
    for name in ("LOAD_TEST_TENANT_ID", "LOAD_TEST_SUBJECT_ID"):
        actor = UUID(os.environ[name])
        if str(actor) != os.environ[name] or actor.version not in {1, 2, 3, 4, 5}:
            raise ValueError(f"{name} must be a canonical UUID")
    binding: dict[str, object] = {
        key: os.environ[key] for key in (
            "GOOGLE_CLOUD_PROJECT", "REGION", "BIGQUERY_DATASET", "BIGQUERY_ANALYTICS_PROCEDURE",
            "BIGQUERY_NATIVE_TVF", "BIGQUERY_NATIVE_TABLE", "PRIVACY_RETENTION_DAYS",
            "ANALYTICS_MAX_RANGE_DAYS", "ANALYTICS_QUERY_TIMEOUT_SECONDS",
            "ANALYTICS_MAX_BYTES_BILLED",
        )
    }
    binding["scan_bytes_per_day"] = parse_scan_bytes_per_day(
        os.getenv("ANALYTICS_SCAN_BYTES_PER_DAY")
    )
    binding["actor"] = subject_token(
        pseudonymization_key(os.getenv("PSEUDONYMIZATION_KEY", "")),
        os.environ["LOAD_TEST_TENANT_ID"],
        os.environ["LOAD_TEST_SUBJECT_ID"],
    )
    return {
        "scope": "personal_daily_event_counts",
        "event_counts": list(EVENT_COUNTS),
        "task_cohorts_compared": False,
        "reporting_timezone": os.environ["DEFAULT_TIMEZONE"],
        "binding_sha256": evidence_sha256(binding),
    }


def _range_days(start: date, end: date) -> int:
    days = (end - start).days + 1
    require_query_budget(
        days, max_days=int(os.environ["ANALYTICS_MAX_RANGE_DAYS"]),
        timeout_seconds=int(os.environ["ANALYTICS_QUERY_TIMEOUT_SECONDS"]),
        max_bytes=int(os.environ["ANALYTICS_MAX_BYTES_BILLED"]),
        scan_bytes_per_day=parse_scan_bytes_per_day(os.getenv("ANALYTICS_SCAN_BYTES_PER_DAY")),
    )
    require_retained_start(
        start, os.environ["DEFAULT_TIMEZONE"], int(os.environ["PRIVACY_RETENTION_DAYS"])
    )
    return days


def reconcile(start: date, end: date) -> dict[str, object]:
    days = _range_days(start, end)
    scope = _scope()
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    dataset = os.environ["BIGQUERY_DATASET"]
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project):
        raise ValueError("Invalid project identifier")
    for name in ("BIGQUERY_DATASET", "BIGQUERY_ANALYTICS_PROCEDURE", "BIGQUERY_NATIVE_TVF"):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", os.environ[name]):
            raise ValueError(f"Invalid identifier for {name}")
    require_cloud_approval(project, "cdc-reconcile")
    if os.getenv("CLOUD_OPERATION_TARGET") != f"{start}/{end}":
        raise RuntimeError("CDC reconciliation dates differ from the approved dates")
    if not boolean("ENABLE_DATASTREAM", os.getenv("ENABLE_DATASTREAM", "false")):
        raise RuntimeError("CDC reconciliation requires cloud approval and an enabled stream")
    client = bigquery.Client(project=project)
    shared = [
        bigquery.ScalarQueryParameter("start", "DATE", start),
        bigquery.ScalarQueryParameter("end", "DATE", end),
        bigquery.ScalarQueryParameter("grain", "STRING", "day"),
    ]
    tenant_id = os.environ["LOAD_TEST_TENANT_ID"]
    subject_id = os.environ["LOAD_TEST_SUBJECT_ID"]
    v2_config = bigquery.QueryJobConfig(
        query_parameters=shared
        + [
            bigquery.ScalarQueryParameter("tenant", "STRING", tenant_id),
            bigquery.ScalarQueryParameter("subject", "STRING", subject_id),
        ],
        labels={"component": "cdc-reconciliation", "contract": "v2"},
    )
    key = pseudonymization_key(os.getenv("PSEUDONYMIZATION_KEY", ""))
    v3_config = bigquery.QueryJobConfig(
        query_parameters=shared
        + [
            bigquery.ScalarQueryParameter(
                "tenant_token", "STRING", tenant_token(key, tenant_id)
            ),
            bigquery.ScalarQueryParameter(
                "subject_token", "STRING", subject_token(key, tenant_id, subject_id)
            ),
        ],
        labels={"component": "cdc-reconciliation", "contract": "v3"},
    )
    maximum_bytes = int(os.environ["ANALYTICS_MAX_BYTES_BILLED"])
    timeout = int(os.environ["ANALYTICS_QUERY_TIMEOUT_SECONDS"])
    for config in (v2_config, v3_config):
        config.maximum_bytes_billed = maximum_bytes
        config.use_query_cache = False
        config.job_timeout_ms = timeout * 1000
    v2 = _rows(
        client.query(
            f"CALL `{project}.{dataset}.{os.environ['BIGQUERY_ANALYTICS_PROCEDURE']}`"
            "(@start, @end, @grain, @tenant, @subject)",
            job_config=v2_config,
            job_retry=None,
            location=os.environ["REGION"],
        ).result(timeout=timeout, max_results=days + 1),
        start, end, "federated",
    )
    v3 = _rows(
        client.query(
            f"SELECT * FROM `{project}.{dataset}.{os.environ['BIGQUERY_NATIVE_TVF']}`"
            "(@start, @end, @grain, @tenant_token, @subject_token)",
            job_config=v3_config,
            job_retry=None,
            location=os.environ["REGION"],
        ).result(timeout=timeout, max_results=days + 1),
        start, end, "native",
    )
    return {
        **scope,
        "schema_version": SCHEMA_VERSION,
        "evidence_type": "cdc_reconciliation",
        "measured_at": datetime.now(UTC).isoformat(),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "federated_row_count": len(v2),
        "native_row_count": len(v3),
        "federated_digest": evidence_sha256(v2),
        "native_digest": evidence_sha256(v3),
        "matched": bool(v2) and v2 == v3,
    }


def evidence_sha256(payload: object) -> str:
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(canonical).hexdigest()


def verify(payload: dict[str, object], expected_sha256: str) -> None:
    if evidence_sha256(payload) != expected_sha256.lower():
        raise ValueError("CDC reconciliation evidence checksum mismatch")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported CDC reconciliation evidence schema")
    if payload.get("evidence_type") != "cdc_reconciliation":
        raise ValueError("invalid CDC reconciliation evidence type")
    if any(payload.get(key) != value for key, value in _scope().items()):
        raise ValueError("CDC reconciliation scope or deployment mismatch")
    days = _range_days(
        date.fromisoformat(str(payload.get("start_date"))),
        date.fromisoformat(str(payload.get("end_date"))),
    )
    measured = datetime.fromisoformat(str(payload.get("measured_at")))
    now = datetime.now(UTC)
    if measured.tzinfo is None or measured > now + timedelta(minutes=5):
        raise ValueError("CDC reconciliation timestamp is invalid")
    if now - measured > timedelta(hours=MAX_AGE_HOURS):
        raise ValueError("CDC reconciliation evidence is stale")
    native_count = payload.get("native_row_count")
    if (
        payload.get("matched") is not True
        or type(native_count) is not int
        or not 1 <= native_count <= days
        or type(payload.get("federated_row_count")) is not int
        or native_count != payload.get("federated_row_count")
    ):
        raise ValueError("CDC reconciliation did not produce a non-empty exact match")
    if (
        not re.fullmatch("[0-9a-f]{64}", str(payload.get("native_digest")))
        or payload.get("native_digest") == evidence_sha256([])
        or payload.get("federated_digest") != payload.get("native_digest")
    ):
        raise ValueError("CDC reconciliation digests differ")
    if os.getenv("CDC_ACCEPT_COUNTS_ONLY") != "true":
        raise ValueError("Native cutover requires explicit CDC_ACCEPT_COUNTS_ONLY=true")


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run")
    run.add_argument("start", type=date.fromisoformat)
    run.add_argument("end", type=date.fromisoformat)
    run.add_argument("--output", required=True, type=Path)
    check = sub.add_parser("verify")
    check.add_argument("evidence", type=Path)
    check.add_argument("--expected-sha256", required=True)
    args = parser.parse_args()
    if args.action == "run":
        require_cloud_approval(os.getenv("GOOGLE_CLOUD_PROJECT", ""), "cdc-reconcile")
        if not boolean("ENABLE_DATASTREAM", os.getenv("ENABLE_DATASTREAM", "false")):
            raise RuntimeError("CDC reconciliation requires cloud approval and an enabled stream")
        evidence = reconcile(args.start, args.end)
        args.output.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        print(f"sha256={evidence_sha256(evidence)}")
    else:
        payload = json.loads(args.evidence.read_text(encoding="utf-8"))
        verify(payload, args.expected_sha256)
        print("[OK] Reconciled personal daily event counts only. Task cohorts are unavailable.")


if __name__ == "__main__":
    main()
