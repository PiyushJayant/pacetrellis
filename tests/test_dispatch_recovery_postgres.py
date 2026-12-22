"""Exercise a backed-up dispatch queue with real HTTP handlers and disposable PostgreSQL."""

import base64
import json
import os
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.adk.models.google_llm import Gemini
from test_dispatch import QUEUE, SCAN, SCHEDULER, WORK, harness  # noqa: F401
from test_dispatch_postgres import dispatch as dispatch_sql
from test_dispatch_postgres import target
from test_release_postgres import connect, operational_database
from test_task_goal_postgres import scalar, task

from productivity_intelligence import dispatch

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)
LIMIT = 4
GOALS = 2 * LIMIT + 1


def test_partial_enqueue_and_worker_ack_loss_drain_once(harness, monkeypatch):  # noqa: F811
    model = MagicMock(side_effect=AssertionError("dispatch attempted a model call"))
    monkeypatch.setattr(Gemini, "generate_content_async", model)
    batches = []
    receipts = []
    accepted = {}
    failures = []

    def toolbox(name):
        assert name == "dispatch_command"

        def command(operation, payload):
            # Each HTTP attempt uses a fresh transaction and the real private role.
            with closing(connect(database)) as conn:
                result = dispatch_sql(conn, operation, json.loads(payload))
            if operation == "scan":
                batches.append({job["job_id"] for job in result["jobs"]})
            else:
                receipts.append(result["status"])
                if len(receipts) == 1:
                    raise TimeoutError("worker committed but reply was lost")
            return json.dumps([{"result": json.dumps(result)}])

        return command

    def enqueue(url, **kwargs):
        envelope = kwargs["json"]["task"]
        payload = json.loads(base64.b64decode(envelope["httpRequest"]["body"], validate=True))
        job_id = payload["job_id"]
        assert payload == {"job_id": job_id}
        queue_path = url.removeprefix("https://cloudtasks.googleapis.com/v2/")
        assert envelope["name"] == f"{queue_path}/{job_id}"
        if job_id in accepted:
            return SimpleNamespace(
                status_code=409, json=lambda: {"error": {"status": "ALREADY_EXISTS"}}
            )
        if len(accepted) == 1 and not failures:
            failures.append("saturated")
            return SimpleNamespace(status_code=429)
        accepted[job_id] = payload
        if len(accepted) == 2:
            failures.append("uncertain")
            raise TimeoutError("queue accepted but reply was lost")
        return SimpleNamespace(status_code=200)

    def scan():
        return harness.client.post(SCAN, headers=SCHEDULER, json={"limit": LIMIT})

    monkeypatch.setattr(dispatch.runtime_store, "_tool", toolbox)
    harness.post.side_effect = enqueue
    with operational_database() as db:
        database = scalar(db, "SELECT current_database()")
        for _ in range(GOALS):
            target(db, task(db))
        db.cursor().execute("UPDATE tasks SET status='done'")
        db.commit()

        for attempt in (1, 2):
            interrupted = scan()
            assert interrupted.status_code == 503 and interrupted.headers["Retry-After"] == "5"
            assert len(accepted) == attempt
            assert len(batches[-1]) == LIMIT and batches[-1] == batches[0]
            assert scalar(db, "SELECT sum(checks_used) FROM task_goals") == 0
            # Advance only the interrupted wave. New outbox rows remain behind it.
            db.cursor().execute(
                "UPDATE dispatch_jobs SET available_at=now()-interval '1 minute' "
                "WHERE state='queued' AND attempts>0"
            )
            db.commit()
        assert failures == ["saturated", "uncertain"]

        pending = "SELECT count(*) FROM dispatch_jobs WHERE state='queued'"
        for wave, size in enumerate((LIMIT, LIMIT, 1)):
            recovered = scan()
            assert recovered.status_code == 200
            duplicates = 2 if wave == 0 else 0
            assert recovered.json() == {"enqueued": size - duplicates, "duplicates": duplicates}
            jobs = batches[-1]
            assert len(jobs) == size and jobs <= accepted.keys()
            if wave == 0:
                assert jobs == batches[0]
                assert scalar(db, pending) == GOALS
            for job_id in sorted(jobs):
                result = harness.client.post(WORK, headers=QUEUE, json=accepted[job_id])
                if len(receipts) == 1:
                    assert result.status_code == 503 and result.headers["Retry-After"] == "5"
                    replay = harness.client.post(WORK, headers=QUEUE, json=accepted[job_id])
                    assert replay.status_code == 200 and replay.json() == {"status": "duplicate"}
                else:
                    assert result.status_code == 200 and result.json() == {"status": "completed"}

        assert len(accepted) == GOALS
        assert receipts == ["completed", "duplicate"] + ["completed"] * (GOALS - 1)
        assert scalar(db, "SELECT count(*) FROM dispatch_jobs WHERE attempts=3") == LIMIT
        assert scalar(db, "SELECT count(*) FROM dispatch_jobs WHERE state='completed'") == GOALS
        assert scalar(db, pending) == 0
        assert scalar(db, """
            SELECT count(*) FROM task_goals g
            WHERE g.state='completed' AND g.checks_used=1 AND g.next_check_at IS NULL
              AND (SELECT count(*) FROM task_goal_notifications n
                   WHERE n.goal_id=g.goal_id AND n.kind='completed')=1
        """) == GOALS

        posts = harness.post.call_count
        for _ in range(3):
            assert scan().json() == {"enqueued": 0, "duplicates": 0}
        assert harness.post.call_count == posts
        model.assert_not_called()
