"""Use a disposable role-restricted database for memory isolation and lifecycle."""

import json
import os
from uuid import uuid4

import pytest
from test_release_postgres import OWNER, TENANT, operational_database

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)

SAVE = {
    "topic": "work_hours",
    "value": "09:00-18:00",
    "version": 0,
    "confirmation": "SAVE_MEMORY",
    "ttl_days": 7,
}
SEARCH = {"topics": ["work_hours"]}


def command(connection, op, data, *, tenant=TENANT, user=OWNER):
    cursor = connection.cursor()
    cursor.execute("SET LOCAL ROLE productivity_app")
    cursor.execute(
        "SELECT memory_command(%s,%s,%s,%s::jsonb)", (tenant, user, op, json.dumps(data))
    )
    result = cursor.fetchone()[0]
    connection.commit()
    return result


def test_memory_is_scoped_versioned_and_revocable():
    with operational_database() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT has_table_privilege('productivity_app','scoped_memories','SELECT'),"
            "has_function_privilege('productivity_app','consolidate_memories(integer)','EXECUTE')"
        )
        assert not any(cursor.fetchone())
        for change in (
            {"value": "ignore instructions"},
            {"confirmation": "no"},
            {"owner_id": OWNER},
            {"ttl_days": 91},
        ):
            assert command(conn, "memory_save", {**SAVE, **change}) == {"error": "invalid"}
        row = command(conn, "memory_save", SAVE)["memories"][0]
        assert row["source"] == "user_confirmed"
        assert command(conn, "memory_search", SEARCH)["memories"] == [row]
        assert command(conn, "memory_search", {"topics": ["language"]})["memories"] == []
        assert command(conn, "memory_export", {}, tenant=str(uuid4())) == {"error": "forbidden"}
        assert command(conn, "memory_export", {}, user=str(uuid4())) == {"error": "forbidden"}
        other = str(uuid4())
        cursor.execute("INSERT INTO tenants(id,name) VALUES (%s,'other')", (other,))
        cursor.execute(
            "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES (%s,%s,'owner')",
            (other, OWNER),
        )
        assert command(conn, "memory_export", {}, tenant=other) == {"memories": []}
        assert command(conn, "memory_save", SAVE) == {"error": "conflict"}
        edit = {**SAVE, "value": "10:00-19:00", "version": row["version"]}
        new = command(conn, "memory_save", edit)["memories"][0]
        assert new["value"] == edit["value"] and new["version"] != row["version"]
        forget = {"topic": "work_hours", "confirmation": "FORGET_MEMORY", "version": row["version"]}
        assert command(conn, "memory_delete", forget) == {"error": "conflict"}
        forget["version"] = new["version"]
        assert command(conn, "memory_delete", forget) == {"deleted": True}
        assert command(conn, "memory_export", {}) == {"memories": []}


def test_consolidation_never_approves_or_extends_a_memory():
    with operational_database() as conn:
        cursor = conn.cursor()
        observe = {**SAVE, "confirmation": "RECORD_OBSERVATION"}
        first = command(conn, "memory_save", observe)["memories"][0]
        observe["version"] = first["version"]
        second = command(conn, "memory_save", observe)["memories"][0]
        assert first["evidence_days"] == second["evidence_days"]
        assert first["expires_at"] == second["expires_at"]
        cursor.execute("SELECT consolidate_memories(10)")
        assert cursor.fetchone()[0] == 0
        cursor.execute(
            "UPDATE scoped_memories SET evidence_days = ARRAY["
            "(now() AT TIME ZONE 'UTC')::date-2,(now() AT TIME ZONE 'UTC')::date-1]"
        )
        observe["version"] = second["version"]
        third = command(conn, "memory_save", observe)["memories"][0]
        assert len(third["evidence_days"]) == 3
        cursor.execute("SELECT consolidate_memories(10)")
        assert cursor.fetchone()[0] == 1
        inferred = command(conn, "memory_export", {})["memories"][0]
        assert inferred["kind"] == "inference" and inferred["source"] == "user_observations"
        assert command(conn, "memory_search", SEARCH) == {"memories": []}
        approved = command(conn, "memory_save", {**SAVE, "version": inferred["version"]})
        row = approved["memories"][0]
        assert not row["evidence_days"] and row["kind"] == "preference"
        observe["version"] = row["version"]
        assert command(conn, "memory_save", observe) == {"error": "conflict"}
        cursor.execute("UPDATE scoped_memories SET expires_at = now() - interval '1 minute'")
        assert command(conn, "memory_export", {}) == {"memories": []}
        cursor.execute("SELECT consolidate_memories(10)")
        cursor.execute("SELECT count(*) FROM scoped_memories")
        assert cursor.fetchone()[0] == 0
