"""A small replay workload on disposable PostgreSQL. Use pytest -s for timing."""

import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from math import ceil
from threading import Barrier
from time import perf_counter

import pytest
from test_dispatch_postgres import dispatch, scan
from test_release_postgres import connect, operational_database
from test_task_goal_postgres import scalar, task
from test_workflow_postgres import definition, workflow

GOALS = 8
WORKERS = 4


def deliver_wave(database, jobs):
    # Two independent goals race at a time. Two connections deliver each job.
    start = Barrier(WORKERS, timeout=30)

    def deliver(worker):
        samples = []
        with closing(connect(database)) as conn:
            for job in jobs[worker // 2::WORKERS // 2]:
                start.wait()
                before = perf_counter()
                response = dispatch(conn, "work", job)
                elapsed_ms = (perf_counter() - before) * 1000
                samples.append((job["job_id"], response["status"], elapsed_ms))
        return samples

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        samples = [s for batch in pool.map(deliver, range(WORKERS)) for s in batch]
    for job in jobs:
        observed = Counter(status for jid, status, _ in samples if jid == job["job_id"])
        assert observed == {"completed": 1, "duplicate": 1}
    return [elapsed for _, _, elapsed in samples]


@pytest.mark.skipif(not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL")
def test_concurrent_redelivery_preserves_workflow_and_notification_counts():
    with operational_database() as db:
        database = scalar(db, "SELECT current_database()")
        for _ in range(GOALS):
            first, second = task(db), task(db)
            workflow(db, "start", definition(db, {first: [], second: [first]}))
        db.cursor().execute("UPDATE tasks SET status='done'")
        db.commit()
        timings = []
        for _ in range(2):
            jobs = scan(db)
            assert len(jobs) == GOALS
            timings.extend(deliver_wave(database, jobs))
        assert scan(db) == []
        assert scalar(db, """
            SELECT count(*) FROM workflow_runs r JOIN task_goals g USING(goal_id)
            WHERE r.batches_used=2 AND r.state='completed' AND g.state='completed'
              AND g.next_check_at IS NULL
              AND (SELECT count(*) FROM task_goal_notifications n
                   WHERE n.goal_id=g.goal_id AND n.kind='completed')=1
        """) == GOALS
        assert scalar(db, "SELECT count(*) FROM dispatch_jobs WHERE state='completed'") == 2 * GOALS
        timings.sort()
        print(json.dumps({
            "workload": "local_dispatch_redelivery", "workers": WORKERS, "goals": GOALS,
            "samples": len(timings), "duplicates": GOALS * 2,
            "p50_ms": round(timings[ceil(len(timings) * 0.50) - 1], 3),
            "p95_ms": round(timings[ceil(len(timings) * 0.95) - 1], 3),
        }, sort_keys=True))
