"""An explicit ordered batch is one owner-scoped effect across lost responses."""

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Barrier
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_create_receipts_postgres import NOTE, TASK, command, payload
from test_learning_journey import bind_tools
from test_release_postgres import OWNER, TENANT, connect, operational_database
from test_task_goal_postgres import key, scalar

from productivity_intelligence import action_api, identity

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)
BATCH = [
    {"operation": "create_task", "args": TASK},
    {"operation": "create_note", "args": NOTE},
    {"operation": "create_task", "args": TASK},
]


def test_batch_rollback_replay_and_single_key_namespace():
    with operational_database() as db:
        request = payload(BATCH)
        bad = [*BATCH, {"operation": "create_task", "args": dict(TASK, due_date="2030-02-31")}]
        for items in ([], bad, BATCH * 11, [*BATCH, {"operation": "delete_task"}]):
            assert command(db, dict(request, args=items), "create_batch") == {"error": "invalid"}
        for table in ("tasks", "notes", "activity_events", "create_receipts"):
            assert scalar(db, f"SELECT count(*) FROM {table}") == 0
        first = command(db, request, "create_batch")
        assert first["replayed"] is False
        missing = dict(request, subject_token=None)
        assert command(db, missing, "create_batch") == {"error": "invalid"}
        assert not scalar(
            db, "SELECT has_function_privilege('productivity_app',"
            "'create_one(uuid,uuid,text,jsonb)','EXECUTE')",
        )
        assert [r["operation"] for r in first["items"]] == [x["operation"] for x in BATCH]
        assert first["items"][0]["id"] != first["items"][2]["id"]
        assert scalar(db, "SELECT count(*) FROM activity_events") == 3
        db.cursor().execute("DELETE FROM notes")
        db.cursor().execute("DROP FUNCTION google_ml.embedding(text,text)")
        assert command(db, dict(request, tenant_token="d"*64), "create_batch") == dict(
            first, replayed=True,
        )
        assert scalar(db, "SELECT count(*) FROM notes") == 0
        assert scalar(db, "SELECT count(*) FROM tasks") == 2
        for changed in (BATCH[:-1], BATCH[1:] + BATCH[:1]):
            assert command(db, dict(request, args=changed), "create_batch") == {"error": "conflict"}
        assert command(db, dict(request, args=TASK)) == {"error": "conflict"}
        other = payload(TASK)
        assert command(db, other)["id"] > 0
        assert command(db, dict(other, args=BATCH), "create_batch") == {"error": "conflict"}


def test_batch_http_owner_and_retry_contract(monkeypatch):
    with operational_database() as db:
        bind_tools(monkeypatch, db)
        monkeypatch.setattr(action_api, "settings", replace(
            action_api.settings, auth_mode="identity_platform", app_mode="full",
        ))
        app = FastAPI()
        app.include_router(action_api.creation_router)
        url = "/api/creations"
        actor = identity.RequestIdentity(UUID(TENANT), UUID(OWNER), "owner", "test", "owner")
        headers = {"Idempotency-Key": key()}
        with TestClient(app) as client, identity.identity_scope(actor):
            for body in ({"items": []}, {"items": BATCH, "tenant_id": TENANT},
                         {"items": BATCH * 11}, {"items": [dict(BATCH[0], key=key())]}):
                assert client.post(url, json=body, headers=headers).status_code == 422
            body = {"items": BATCH}
            assert client.post(url, json=body).status_code == 422
            extreme = dict(TASK, due_date="", due_at="9999-12-31T23:59:59Z")
            bad = {"items": [dict(BATCH[0], args=extreme)]}
            assert client.post(url, json=bad, headers=headers).status_code == 422
            first = client.post(url, json=body, headers=headers)
            assert first.status_code == 200, first.text
            assert "token" not in first.text and headers["Idempotency-Key"] not in first.text
            assert client.post(url, json=body, headers=headers).json() == dict(
                first.json(), replayed=True,
            )
            assert client.post(url, json={"items": BATCH[:1]}, headers=headers).status_code == 409
            with identity.identity_scope(replace(actor, role="viewer")):
                assert client.post(url, json=body, headers=headers).status_code == 403
            assert scalar(db, "SELECT count(*) FROM tasks") == 2
            assert scalar(db, "SELECT count(*) FROM notes") == 1
            # An untrusted response cannot acknowledge a different key or batch.
            mock = AsyncMock(return_value=dict(first.json(), key=key()))
            monkeypatch.setattr(action_api, "execute", mock)
            assert client.post(url, json=body, headers=headers).status_code == 503
            mock.return_value = dict(first.json(), key=headers["Idempotency-Key"],
                                     items=first.json()["items"][:-1])
            assert client.post(url, json=body, headers=headers).status_code == 503


def test_concurrent_batch_delivery_commits_each_position_once():
    with operational_database() as db:
        request = payload(BATCH)
        database = scalar(db, "SELECT current_database()")
        sync = Barrier(2, timeout=20)

        def submit():
            with closing(connect(database)) as worker:
                worker.cursor().execute("SET LOCAL statement_timeout='10s'")
                sync.wait()
                return command(worker, request, "create_batch")

        with ThreadPoolExecutor(max_workers=2) as pool:
            submitted = [pool.submit(submit) for _ in range(2)]
            left, right = (future.result() for future in submitted)
        assert {left["replayed"], right["replayed"]} == {True, False}
        assert left["items"] == right["items"]
        assert scalar(db, "SELECT count(*) FROM create_receipts") == 1
        assert scalar(db, "SELECT count(*) FROM activity_events") == 3


def test_mid_batch_embedding_failure_and_revoked_replay(monkeypatch):
    with operational_database() as db:
        cursor = db.cursor()
        original_fn = scalar(
            db, "SELECT pg_get_functiondef('google_ml.embedding(text,text)'::regprocedure)"
        )
        cursor.execute(
            "CREATE OR REPLACE FUNCTION google_ml.embedding(text, text) "
            "RETURNS vector LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'embedding down'; END $$"
        )
        db.commit()
        request = payload(BATCH)
        with pytest.raises(Exception, match="embedding down"):
            command(db, request, "create_batch")
        db.rollback()
        for table in (
            "tasks", "notes", "activity_events", "analytics_export_events", "create_receipts",
        ):
            assert scalar(db, f"SELECT count(*) FROM {table}") == 0

        # Restore embedding function and verify revocation denies both SQL and HTTP batch replay.
        cursor.execute(original_fn)
        peer_id = key()
        cursor.execute(
            "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','peer','member')",
            (TENANT, OWNER, peer_id),
        )
        db.commit()
        committed = command(db, request, "create_batch", owner=peer_id)
        assert committed["replayed"] is False and len(committed["items"]) == 3
        cursor.execute("SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, peer_id))
        db.commit()
        assert command(db, request, "create_batch", owner=peer_id) == {"error": "forbidden"}

        bind_tools(monkeypatch, db)
        monkeypatch.setattr(action_api, "settings", replace(
            action_api.settings, auth_mode="identity_platform", app_mode="full",
        ))
        app = FastAPI()
        app.include_router(action_api.creation_router)
        revoked = identity.RequestIdentity(UUID(TENANT), UUID(peer_id), "peer", "test", "member")
        with TestClient(app) as client, identity.identity_scope(revoked):
            resp = client.post(
                "/api/creations",
                json={"items": BATCH},
                headers={"Idempotency-Key": request["key"]},
            )
            assert resp.status_code == 403
            for item in committed["items"]:
                assert str(item["id"]) not in resp.text


def test_batch_receipt_expiry_retains_source_records():
    with operational_database() as db:
        request = payload(BATCH)
        first = command(db, request, "create_batch")
        cursor = db.cursor()
        cursor.execute(
            "UPDATE create_receipts SET created_at=now()-interval '719 hours 59 minutes'"
        )
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        cursor.execute("SELECT purge_expired_state(100)")
        db.commit()
        assert scalar(db, "SELECT count(*) FROM create_receipts") == 1
        assert command(db, request, "create_batch") == dict(first, replayed=True)

        cursor.execute(
            "UPDATE create_receipts SET created_at=now()-interval '720 hours 1 minute'"
        )
        cursor.execute("SET LOCAL ROLE productivity_privacy")
        cursor.execute("SELECT purge_expired_state(100)")
        db.commit()
        assert scalar(db, "SELECT count(*) FROM create_receipts") == 0
        assert scalar(db, "SELECT count(*) FROM tasks") == 2
        assert scalar(db, "SELECT count(*) FROM notes") == 1
