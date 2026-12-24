"""Least-privilege retention, pseudonymization, and erasure Cloud Run Job."""

from __future__ import annotations

import argparse
import json
import os
import uuid
from contextlib import closing
from typing import Any, Never, cast

from google.cloud.alloydb.connector import Connector, IPTypes

from productivity_intelligence.tokenization import subject_token, tenant_token
from setup.job_guard import approved_instance_uri

STATE_TABLES = frozenset({
    "create_receipts", "calendar_bookings", "action_approvals", "membership_invitations",
    "quota_receipts", "quota_days", "scoped_memories", "watch_inbox", "chat_state",
    "chat_artifacts", "chat_events", "chat_sessions",
})


def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"{name} is required")
    return value


def bounded_integer(name: str, minimum: int, maximum: int) -> int:
    try:
        value = int(required(name))
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _connect(connector: Connector, target: str):
    return connector.connect(
        target,
        "pg8000",
        user=required("PRIVACY_DB_USER"),
        password=required("PRIVACY_DB_PASSWORD"),
        db=required("ALLOYDB_DATABASE"),
        ip_type=IPTypes.PRIVATE,
    )


def run_retention(connection: Any) -> dict[str, int]:
    """Give activity purge, export and expired state their own batch budgets."""
    batch_size = bounded_integer("PRIVACY_BATCH_SIZE", 1, 10_000)
    max_batches = bounded_integer("PRIVACY_MAX_BATCHES", 1, 1_000)
    retention_days = bounded_integer("PRIVACY_RETENTION_DAYS", 1, 3_650)
    key = required("PSEUDONYMIZATION_KEY")
    purged = 0
    exported = 0
    batches = 0
    expired_state = 0
    state_batches = 0
    saturated = False
    cursor = connection.cursor()
    try:
        for _ in range(max_batches):
            cursor.execute(
                "SELECT rollup_and_purge_activity(%s, %s)", (retention_days, batch_size)
            )
            deleted = cursor.fetchone()[0]
            if type(deleted) is not int or not 0 <= deleted <= batch_size:
                raise RuntimeError("invalid activity cleanup result")
            connection.commit()
            purged += deleted
            if deleted < batch_size:
                break

        for _ in range(max_batches):
            cursor.execute(
                "SELECT * FROM list_pending_analytics_export(%s, %s)",
                (batch_size, retention_days),
            )
            rows = cursor.fetchall()
            if not rows:
                connection.commit()
                break
            if len(rows) > batch_size:
                raise RuntimeError("invalid export batch size")
            updates = [
                {
                    "event_id": event_id,
                    "tenant_token": tenant_token(key, tenant_id),
                    "subject_token": subject_token(key, tenant_id, subject_id),
                }
                for event_id, tenant_id, subject_id in rows
            ]
            cursor.execute(
                "SELECT apply_activity_export_tokens(%s::jsonb)",
                (json.dumps(updates, separators=(",", ":")),),
            )
            updated = cursor.fetchone()[0]
            # list_pending_analytics_export locks every selected row until commit.
            if type(updated) is not int or updated != len(rows):
                raise RuntimeError("incomplete activity export")
            connection.commit()
            exported += updated
            batches += 1
            if len(rows) < batch_size:
                break

        for _ in range(max_batches):
            cursor.execute("SELECT purge_expired_state(%s)", (batch_size,))
            counts = cursor.fetchone()[0]
            if not isinstance(counts, dict) or set(counts) != STATE_TABLES or any(
                type(n) is not int or not 0 <= n <= batch_size for n in counts.values()
            ):
                raise RuntimeError("invalid state cleanup result")
            connection.commit()
            expired_state += sum(counts.values())
            state_batches += 1
            saturated = max(counts.values()) == batch_size
            if not saturated:
                break
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
    return {
        "exported": exported, "purged": purged, "batches": batches,
        "expired_state": expired_state, "state_batches": state_batches,
        "state_limit_reached": int(saturated),
    }


def run_erasure(connection: Any, request_id: str) -> dict[str, str]:
    normalized_id = str(uuid.UUID(request_id))
    try:
        with closing(connection.cursor()) as cursor:
            cursor.execute("SELECT erase_subject_data(%s)", (normalized_id,))
        connection.commit()
    except Exception as error:
        connection.rollback()
        try:
            with closing(connection.cursor()) as cursor:
                cursor.execute(
                    "SELECT mark_erasure_request_failed(%s, %s)",
                    (normalized_id, "execution_failed"),
                )
            connection.commit()
        except Exception:
            connection.rollback()
        if isinstance(error, TimeoutError):
            raise TimeoutError("subject erasure timed out") from None
        raise RuntimeError("subject erasure failed safely") from None
    return {"status": "completed"}


def run(operation: str, request_id: str | None) -> dict[str, object]:
    if operation == "erase" and request_id:
        request = uuid.UUID(request_id)
        if str(request) != request_id.lower() or request.version not in range(1, 6):
            raise ValueError("erase requires a canonical request UUID")
        action = f"erase/{request_id}"
    elif operation == "retention" and request_id is None:
        action = "retention"
    else:
        raise ValueError("only erase requires --request-id")
    target = approved_instance_uri(action)
    connector = Connector()
    try:
        with closing(_connect(connector, target)) as connection:
            connection.autocommit = False
            if request_id is None:
                result = cast(dict[str, object], run_retention(connection))
            else:
                result = cast(dict[str, object], run_erasure(connection, request_id))
            return {"operation": operation, "status": "ok", **result}
    finally:
        connector.close()


class _JobParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        # Argparse normally repeats the invalid input in the job log.
        super().error("invalid privacy job arguments")


def main() -> None:
    parser = _JobParser(allow_abbrev=False)
    parser.add_argument("operation", choices=("retention", "erase"))
    parser.add_argument("--request-id")
    args = parser.parse_args()
    try:
        result = run(args.operation, args.request_id)
    except Exception as error:
        # A failed exit still triggers the provider's job-failure alert.
        status = "timeout" if isinstance(error, TimeoutError) else "failed"
        print(json.dumps({"operation": args.operation, "status": status}, sort_keys=True))
        raise SystemExit(1) from None
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
