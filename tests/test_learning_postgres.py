"""Assert the learning planner reads a bounded snapshot under the real application role."""

import json
import os
from datetime import UTC, datetime, timedelta

import pytest
from test_memory_postgres import SAVE, command
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goal_postgres import call, key, plan, scalar, task

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)


@pytest.fixture
def db():
    with operational_database() as connection:
        yield connection


def inputs(db, goal, owner=OWNER, tenant=TENANT, **extra):
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    value = scalar(
        db, "SELECT learning_command(%s,%s,'learning_inputs',%s::jsonb)",
        (tenant, owner, json.dumps({"goal_id": goal["goal_id"], **extra})),
    )
    db.commit()
    return value


def events(db, start, minutes, owner=OWNER, count=1):
    db.cursor().execute(
        "INSERT INTO events(tenant_id,created_by_subject_id,title,date,time,duration_minutes,"
        "description) SELECT %s,%s,'smoke-personal',%s,%s,%s,'private details' "
        "FROM generate_series(1,%s)",
        (TENANT, owner, start.date(), start.time(), minutes, count),
    )


def test_only_unfinished_owned_tasks_in_plan_order_and_calendar_intersections(db):
    other = key()
    cursor = db.cursor()
    cursor.execute(
        "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','student','member')",
        (TENANT, OWNER, other),
    )
    a, b, c, d = task(db), task(db), task(db), task(db, title="x" * 200)
    goal = call(db, "create", dict(plan(d, c, b, a), key=key()))
    cursor.execute("DELETE FROM tasks WHERE id=%s", (c,))
    cursor.execute("UPDATE tasks SET status='done' WHERE id=%s", (b,))
    now = scalar(db, "SELECT clock_timestamp()").astimezone(UTC).replace(tzinfo=None)
    events(db, now - timedelta(hours=3), 60)
    events(db, now - timedelta(minutes=15), 60)
    events(db, now + timedelta(days=1), 60, owner=other)
    events(db, now + timedelta(days=30, hours=23), 120)
    events(db, now + timedelta(days=31, hours=1), 120)
    result = inputs(db, goal)
    assert [row["task_id"] for row in result["tasks"]] == [d, a]
    assert result["tasks"][0]["title"] == "x" * 180 and result["missing_ids"] == [c]
    assert result["checks_left"] == 8 and result["version"] == 1
    assert result["timezone"] == "UTC" and result["work_hours"] == "09:00-18:00"
    assert datetime.fromisoformat(result["now"]).utcoffset() == timedelta(0)
    assert len(result["busy"]) == 2
    assert set(result["busy"][0]) == {"start", "end"}
    assert result["busy"][0]["start"] < result["now"] < result["busy"][0]["end"]
    assert "private details" not in str(result) and "smoke-personal" not in str(result)
    assert inputs(db, goal, owner=other) == {"error": "not_found"}
    assert inputs(db, goal, tenant=key()) == {"error": "forbidden"}
    assert inputs(db, goal, owner_id=other) == {"error": "invalid"}
    assert scalar(db, "SELECT count(*) FROM events") == 5
    assert scalar(db, "SELECT checks_used FROM task_goals") == 0
    call(db, "cancel", {"goal_id": goal["goal_id"], "key": key(), "version": 1})
    assert inputs(db, goal) == {"error": "conflict"}


def test_only_confirmed_current_preferences_and_no_truncation(db):
    goal = call(db, "create", dict(plan(task(db)), key=key()))
    wall = scalar(db, "SELECT clock_timestamp() AT TIME ZONE 'Asia/Kolkata'") + timedelta(days=2)
    events(db, wall, 30)
    command(db, "memory_save", dict(SAVE, topic="timezone", value="Asia/Kolkata"))
    command(db, "memory_save", dict(SAVE, value="10:00-16:00"))
    configured = inputs(db, goal)
    assert configured["timezone"] == "Asia/Kolkata" and configured["work_hours"] == "10:00-16:00"
    actual = datetime.fromisoformat(configured["busy"][0]["start"])
    assert actual.replace(tzinfo=None) == wall - timedelta(hours=5, minutes=30)
    db.cursor().execute("UPDATE scoped_memories SET expires_at=now()-interval '1 second'")
    command(db, "memory_save", dict(SAVE, value="08:00-09:00", confirmation="RECORD_OBSERVATION"))
    events(db, wall, 30, count=499)
    fallback = inputs(db, goal)
    assert fallback["timezone"] == "UTC" and fallback["work_hours"] == "09:00-18:00"
    assert len(fallback["busy"]) == 500
    events(db, wall, 30)
    assert inputs(db, goal) == {"error": "conflict"}


def test_unresolved_legacy_event_flags_only_overlapping_window_read_only(db):
    now = scalar(db, "SELECT clock_timestamp()").astimezone(UTC).replace(tzinfo=None)
    deadline = (now + timedelta(days=5)).replace(tzinfo=UTC)
    goal = call(db, "create", dict(plan(task(db)), key=key(), deadline=deadline.isoformat()))

    # Legacy event far outside the conservative +/-24h window does not block preview.
    events(db, now + timedelta(days=10), 30)
    clear = inputs(db, goal)
    assert clear.get("unresolved_calendar") is not True
    assert scalar(db, "SELECT count(*) FROM calendar_bookings") == 0
    assert scalar(db, "SELECT checks_used FROM task_goals") == 0

    # Legacy event inside the window flags unresolved_calendar without mutating state.
    events(db, now + timedelta(days=2), 30)
    flagged = inputs(db, goal)
    assert flagged["unresolved_calendar"] is True
    assert scalar(db, "SELECT count(*) FROM calendar_bookings") == 0
    assert scalar(db, "SELECT checks_used FROM task_goals") == 0
    assert scalar(db, "SELECT count(*) FROM events WHERE starts_at IS NOT NULL") == 0
