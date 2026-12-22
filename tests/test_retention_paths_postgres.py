"""Exercise chat expiry across the application, scheduler and privacy roles."""

import json
import os

import pytest
from test_dispatch_postgres import scan
from test_privacy_maintenance_postgres import sweep
from test_release_postgres import OWNER, TENANT, operational_database
from test_task_goal_postgres import scalar

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)
HISTORY = 101


def runtime(db, operation, **payload):
    db.cursor().execute("SET LOCAL ROLE productivity_app")
    result = scalar(
        db, "SELECT runtime_command(%s,%s,%s,%s::jsonb)",
        (TENANT, OWNER, operation, json.dumps(payload)),
    )
    db.commit()
    return result


@pytest.fixture
def db():
    with operational_database() as connection:
        cursor = connection.cursor()
        cursor.execute(
            "INSERT INTO chat_sessions(tenant_id,owner_id,session_id,state) "
            "VALUES (%s,%s,'old','{}'),(%s,%s,'live','{\"local\":1}')",
            (TENANT, OWNER, TENANT, OWNER),
        )
        cursor.execute(
            "INSERT INTO chat_events SELECT %s,%s,'old',nextval('runtime_revision'),"
            "jsonb_build_object('id',i) FROM generate_series(1,%s) i",
            (TENANT, OWNER, HISTORY),
        )
        cursor.execute(
            "UPDATE chat_sessions SET updated_at=now()-interval '31 days',"
            "version=(SELECT max(version) FROM chat_events) WHERE session_id='old'"
        )
        cursor.execute(
            "INSERT INTO chat_state(tenant_id,owner_id,state,updated_at) "
            "VALUES (%s,%s,'{\"user:expired\":true}',now()-interval '31 days')",
            (TENANT, OWNER),
        )
        cursor.execute(
            """INSERT INTO chat_artifacts
               (tenant_id,owner_id,scope,filename,version,part,metadata,created_at)
               SELECT %s,%s,scope,filename,v,jsonb_build_object('text',body),'{}',written
               FROM (VALUES
                 ('old','recent',0,'retained',now()),
                 ('live','file',0,'expired',now()-interval '31 days'),
                 ('live','file',1,'visible',now()),
                 ('live','gone',0,'expired',now()-interval '31 days'),
                 ('','user:gone',0,'expired',now()-interval '31 days'),
                 ('','user:visible',0,'shared',now())
               ) AS versions(scope,filename,v,body,written)""",
            (TENANT, OWNER),
        )
        connection.commit()
        yield connection


def old_events(db):
    return scalar(db, "SELECT count(*) FROM chat_events WHERE session_id='old'")


def test_runtime_filters_expired_data_without_purging_or_reviving_it(db):
    old_version = scalar(db, "SELECT version FROM chat_sessions WHERE session_id='old'")
    live, = runtime(db, "session_list")["sessions"]
    assert live["session_id"] == "live" and live["state"] == {"local": 1}
    assert runtime(db, "session_get", session_id="old") == {}
    assert runtime(db, "session_page", session_id="old", num_recent_events=2) == {}
    assert runtime(
        db, "session_append", session_id="old", version=old_version, event={"id": "bad"}
    ) == {"conflict": True}
    assert runtime(db, "session_create", session_id="old") == {"conflict": True}
    assert old_events(db) == HISTORY
    assert scalar(db, "SELECT state FROM chat_state") == {"user:expired": True}

    fresh = {"user:lang": "en", "app:theme": "light"}
    appended = runtime(
        db, "session_append", session_id="live", version=live["version"],
        state={**fresh, "local": 2, "temp:hidden": 3}, event={"id": "ok"},
    )
    assert appended["state"] == {**fresh, "local": 2}
    assert runtime(db, "session_create", session_id="other")["state"] == fresh
    assert scalar(db, "SELECT state FROM chat_state") == fresh
    assert old_events(db) == HISTORY

    assert runtime(db, "artifact_keys", session_id="live") == {"keys": ["file", "user:visible"]}
    for scope, name in (("live", "gone"), ("", "user:gone")):
        assert runtime(db, "artifact_load", session_id=scope, filename=name) == {}
        assert runtime(db, "artifact_versions", session_id=scope, filename=name) == {"versions": []}
    file = {"session_id": "live", "filename": "file"}
    assert runtime(db, "artifact_load", **file, version=0) == {}
    assert runtime(db, "artifact_load", **file)["part"] == {"text": "visible"}
    assert [v["version"] for v in runtime(db, "artifact_versions", **file)["versions"]] == [1]
    assert scalar(db, "SELECT count(*) FROM chat_artifacts") == 6


def test_idle_dispatch_leaves_chat_cleanup_to_bounded_privacy_batches(db):
    assert scan(db, limit=2) == []
    assert old_events(db) == HISTORY
    assert scalar(db, "SELECT count(*) FROM chat_artifacts") == 6
    assert scalar(db, "SELECT count(*) FROM chat_state") == 1

    for remaining in (61, 21, 0):
        before = old_events(db)
        removed = sweep(db, 40)
        assert removed["chat_events"] == before - remaining
        assert removed["chat_sessions"] == 0
        assert old_events(db) == remaining
        db.commit()

    assert scalar(db, "SELECT count(*) FROM chat_state") == 0
    assert scalar(db, "SELECT count(*) FROM chat_artifacts") == 3
    recent = {"session_id": "old", "filename": "recent"}
    assert runtime(db, "artifact_load", **recent)["part"] == {"text": "retained"}
    assert runtime(db, "artifact_save", **recent, part={"text": "new"}) == {"error": "forbidden"}
    assert runtime(db, "session_get", session_id="old") == {}

    db.cursor().execute(
        "UPDATE chat_artifacts SET created_at=now()-interval '31 days' WHERE scope='old'"
    )
    assert runtime(db, "artifact_load", **recent) == {}
    final = sweep(db, 40)
    assert final["chat_artifacts"] == final["chat_sessions"] == 1
    assert scalar(db, "SELECT session_id FROM chat_sessions") == "live"
    assert scalar(db, "SELECT count(*) FROM chat_artifacts") == 2
    assert sum(sweep(db, 40).values()) == 0
