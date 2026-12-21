"""Replay synthetic task facts and score the persisted progress and inbox after every step."""

import json
import os
import uuid
from pathlib import Path

import pytest
from test_release_postgres import OWNER, TENANT, operational_database

CASES = json.loads(Path(__file__).with_name("task_goal_cases.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def database():
    if not os.getenv("TEST_POSTGRES_HOST"):
        pytest.skip("requires disposable PostgreSQL")
    with operational_database() as connection:
        yield connection


@pytest.fixture
def cursor(database):
    try:
        yield database.cursor()
    finally:
        database.rollback()


def command(cursor, operation, **body):
    cursor.execute("SET LOCAL ROLE productivity_app")
    cursor.execute(
        "SELECT task_goal_command(%s, %s, %s, %s::jsonb)::text",
        (TENANT, OWNER, operation, json.dumps(body)),
    )
    result = json.loads(cursor.fetchone()[0])
    assert "error" not in result, (operation, result)
    return result


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_goal_checkpoint_and_inbox_match_task_facts(cursor, case):
    tasks = {}
    for name in ("lesson", "quiz"):
        cursor.execute(
            "INSERT INTO tasks(title, tenant_id, created_by_subject_id) "
            "VALUES (%s, %s, %s) RETURNING id",
            (name, TENANT, OWNER),
        )
        tasks[name] = cursor.fetchone()[0]
    goal = command(
        cursor,
        "create",
        key=str(uuid.uuid4()),
        task_ids=list(tasks.values()),
        source_request="Help me complete the learning plan.",
        outcome="Finish both tasks",
        deadline="2000-01-01T00:00:00Z" if case.get("overdue") else "2100-01-01T00:00:00Z",
        max_checks=case.get("max_checks", 10),
        check_interval_seconds=60,
    )
    goal_id = goal["goal_id"]
    expected_notices = []
    for step in case["steps"]:
        action = step["input"]
        if action == "cancel":
            command(
                cursor, "cancel", key=str(uuid.uuid4()), goal_id=goal_id, version=goal["version"]
            )
        else:
            if action.startswith("finish_"):
                task_id = tasks[action.removeprefix("finish_")]
                cursor.execute("UPDATE tasks SET status = 'done' WHERE id = %s", (task_id,))
            elif action == "delete_lesson":
                cursor.execute("DELETE FROM tasks WHERE id = %s", (tasks["lesson"],))
            else:
                assert action == "check"
            # Advance only the test schedule, leaving the worker's policy and clock intact.
            cursor.execute("RESET ROLE")
            cursor.execute(
                "UPDATE task_goals SET next_check_at = now() WHERE goal_id = %s", (goal_id,)
            )
            claim = command(cursor, "claim")
            assert claim["goal_id"] == goal_id
            command(cursor, "checkpoint", **claim)
        goal = command(cursor, "get", goal_id=goal_id)
        assert goal["done_ids"] == [tasks[name] for name in step["done"]]
        assert goal["done_count"] == len(step["done"])
        assert goal["state"] == step.get("state", "active")
        assert goal["failure_reason"] == step.get("failure_reason")
        if goal["state"] != "cancelled":
            assert goal["blocker"] == step.get("blocker")
        if step["notify"]:
            expected_notices.insert(0, (step["notify"], len(step["done"])))
        assert [(n["kind"], n["done_count"]) for n in goal["notifications"]] == expected_notices
        if goal["state"] != "active":
            assert goal["next_check_at"] is None
            assert command(cursor, "claim") == {"idle": True}
