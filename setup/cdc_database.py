"""Prepare or remove PostgreSQL logical-decoding objects for approved CDC."""

from __future__ import annotations

import argparse
import os
import re
from contextlib import closing

from google.cloud.alloydb.connector import Connector, IPTypes

from setup.cdc_contract import database_scope
from setup.job_guard import approved_instance_uri

IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def _identifier(name: str) -> str:
    if not IDENTIFIER.fullmatch(name):
        raise ValueError(f"invalid PostgreSQL identifier: {name!r}")
    return name


def _connect(action: str):
    target = approved_instance_uri(f"cdc-{action}")
    if os.getenv("CDC_SCOPE_SHA256") != database_scope(os.environ, target):
        raise RuntimeError("CDC job configuration differs from the approved scope")
    connector = Connector()
    connection = connector.connect(
        target,
        "pg8000",
        user=os.environ["ADMIN_DB_USER"],
        password=os.environ["ADMIN_DB_PASSWORD"],
        db=os.environ["ALLOYDB_DATABASE"],
        ip_type=IPTypes.PRIVATE,
    )
    return connector, connection


def _settings() -> tuple[str, str, str]:
    publication = _identifier(os.environ["DATASTREAM_PUBLICATION"])
    slot = _identifier(os.environ["DATASTREAM_REPLICATION_SLOT"])
    if (os.environ["DATASTREAM_SOURCE_SCHEMA"], os.environ["DATASTREAM_SOURCE_TABLE"]) != (
        "public", "analytics_export_events"
    ):
        raise ValueError("CDC is restricted to the sanitized export table")
    run_id = os.environ.get("CDC_RUN_ID", "")
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("invalid CDC activation run ID")
    return publication, slot, run_id


def _inventory(cursor, publication: str, slot: str) -> tuple[str | None, str | None]:
    # Serialize cooperating preparation and recovery jobs for this pair.
    cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s),hashtext(%s))", (publication, slot))
    cursor.execute(
        "SELECT obj_description(p.oid, 'pg_publication'), "
        "p.puballtables OR NOT (p.pubinsert AND p.pubupdate AND p.pubdelete AND p.pubtruncate) "
        "OR EXISTS (SELECT FROM pg_publication_namespace WHERE pnpubid = p.oid) "
        "OR EXISTS (SELECT FROM pg_publication_rel WHERE prpubid = p.oid "
        "AND (prqual IS NOT NULL OR prattrs IS NOT NULL)) "
        "FROM pg_publication p WHERE pubname = %s", (publication,),
    )
    pub = cursor.fetchone()
    if pub:
        cursor.execute(
            "SELECT schemaname, tablename FROM pg_publication_tables WHERE pubname = %s",
            (publication,),
        )
        if pub[1] or [tuple(row) for row in cursor.fetchall()] != [
            ("public", "analytics_export_events")
        ]:
            raise RuntimeError("CDC publication scope drift detected")
    cursor.execute(
        "SELECT plugin, active, database = current_database(), confirmed_flush_lsn::text "
        "FROM pg_replication_slots WHERE slot_name = %s", (slot,),
    )
    row = cursor.fetchone()
    if row and (row[0] != "pgoutput" or row[1] or not row[2] or not row[3]):
        raise RuntimeError("refusing active, foreign or unverified CDC slot")
    return (pub[0] or "") if pub else None, row[3] if row else None


def _marker(run_id: str, slot: str, lsn: str) -> str:
    _position(lsn)
    return f"cdc:{run_id}:{slot}:{lsn}"


def _position(lsn: str) -> int:
    if not re.fullmatch(r"[0-9A-F]{1,8}/[0-9A-F]{1,8}", lsn):
        raise RuntimeError("invalid CDC slot position")
    high, low = lsn.split("/")
    return (int(high, 16) << 32) | int(low, 16)


def prepare(connection) -> None:
    publication, slot, run_id = _settings()
    mode = os.environ.get("CDC_PREPARE_MODE")
    try:
        with closing(connection.cursor()) as cursor:
            cursor.execute("SHOW alloydb.logical_decoding")
            if str(cursor.fetchone()[0]).lower() not in {"on", "true", "1"}:
                raise RuntimeError("alloydb.logical_decoding is disabled")
            marker, lsn = _inventory(cursor, publication, slot)
            if mode == "existing":
                initial = (marker or "").rsplit(":", 1)[-1]
                if (
                    not lsn or lsn != os.environ.get("CDC_RESUME_LSN")
                    or marker != _marker(run_id, slot, initial)
                    or _position(lsn) < _position(initial)
                ):
                    raise RuntimeError("unverified CDC ownership or slot position")
                connection.commit()
                return
            if mode != "fresh" or marker is not None or lsn is not None:
                raise RuntimeError("refusing to adopt existing CDC objects")
            # Logical slot creation cannot follow a write in the same transaction.
            # It survives rollback. Never guess ownership when readback fails.
            cursor.execute(
                "SELECT lsn::text FROM pg_create_logical_replication_slot(%s, 'pgoutput')",
                (slot,),
            )
            expected = _marker(run_id, slot, cursor.fetchone()[0])
            cursor.execute(
                f'CREATE PUBLICATION "{publication}" FOR TABLE "public"."analytics_export_events"'
            )
            cursor.execute(f"""COMMENT ON PUBLICATION "{publication}" IS '{expected}'""")
            connection.commit()
            marker, lsn = _inventory(cursor, publication, slot)
            if not lsn or marker != expected or _marker(run_id, slot, lsn) != expected:
                raise RuntimeError("unconfirmed CDC preparation")
            connection.commit()
    except Exception:
        connection.rollback()
        raise


def cleanup(connection) -> None:
    publication, slot, run_id = _settings()
    with closing(connection.cursor()) as cursor:
        marker, lsn = _inventory(cursor, publication, slot)
        if not lsn or marker != _marker(run_id, slot, lsn):
            raise RuntimeError("refusing unowned or changed CDC objects")
        cursor.execute("SELECT pg_drop_replication_slot(%s)", (slot,))
        cursor.execute(f'DROP PUBLICATION "{publication}"')
        connection.commit()
        if _inventory(cursor, publication, slot) != (None, None):
            raise RuntimeError("CDC cleanup could not be confirmed")
        connection.commit()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "cleanup"))
    args = parser.parse_args()
    connector, connection = _connect(args.action)
    try:
        (prepare if args.action == "prepare" else cleanup)(connection)
    finally:
        connection.close()
        connector.close()


if __name__ == "__main__":
    main()
