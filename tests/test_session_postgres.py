"""Exercise the ADK services with one independent PostgreSQL transaction per command."""

import asyncio
import json
import os
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from functools import partial
from pathlib import Path
from uuid import UUID

import pytest
from google.adk.events import Event, EventActions
from google.adk.sessions import Session
from google.adk.sessions.base_session_service import GetSessionConfig
from google.genai import types
from test_release_postgres import OWNER, TENANT, connect, operational_database

from productivity_intelligence import artifact_store, identity, session_store
from productivity_intelligence.artifact_store import TenantArtifactService
from productivity_intelligence.session_store import TenantSessionService

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_HOST"), reason="requires disposable PostgreSQL"
)
ALICE = identity.RequestIdentity(UUID(TENANT), UUID(OWNER), "owner", "test", "owner")
OTHER_TENANT = replace(ALICE, tenant_id=UUID("33333333-3333-4333-8333-333333333333"))
BOB = replace(
    ALICE, subject_id=UUID("44444444-4444-4444-8444-444444444444"),
    external_subject="bob", role="member",
)
APP = "productivity_intelligence"


def scope(actor):
    return {"app_name": APP, "user_id": str(actor.subject_id), "session_id": "lesson-1"}


def turn(text):
    return Event(
        author="user",
        invocation_id="lesson",
        content=types.Content(role="user", parts=[types.Part(text=text)]),
        actions=EventActions(state_delta={"last": text, "temp:scratch": "transient"}),
    )


async def execute(database, op, payload):
    principal = identity.require_identity()
    with closing(connect(database)) as conn:
        cursor = conn.cursor()
        cursor.execute("SET LOCAL ROLE productivity_app")
        cursor.execute(
            "SELECT public.runtime_command(%s,%s,%s,%s::jsonb)",
            (str(principal.tenant_id), str(principal.subject_id), op, json.dumps(payload)),
        )
        result = cursor.fetchone()[0]
        conn.commit()
    if result.get("error") == "forbidden":
        raise PermissionError("Inactive membership")
    assert "error" not in result, (op, result["error"])
    return result


@pytest.fixture
def runtime(monkeypatch):
    with operational_database() as admin:
        cursor = admin.cursor()
        cursor.execute("SELECT current_database()")
        database = cursor.fetchone()[0]
        cursor.execute("INSERT INTO tenants(id,name) VALUES (%s,'second')",
                       (str(OTHER_TENANT.tenant_id),))
        cursor.execute(
            "INSERT INTO tenant_memberships(tenant_id,subject_id,role) VALUES (%s,%s,'owner')",
            (str(OTHER_TENANT.tenant_id), OWNER),
        )
        cursor.execute(
            "SELECT * FROM provision_tenant_member(%s,%s,%s,'test','bob','member')",
            (TENANT, OWNER, str(BOB.subject_id)),
        )
        admin.commit()
        for module in (session_store, artifact_store):
            monkeypatch.setattr(module, "execute", partial(execute, database))
        yield admin, database


def read_in_fresh_process(database):
    """An independent interpreter must recover the previously committed ADK data."""
    session_store.execute = artifact_store.execute = partial(execute, database)
    with identity.identity_scope(ALICE):
        recovered = asyncio.run(TenantSessionService().get_session(**scope(ALICE)))
        assert isinstance(recovered, Session)
        assert recovered.state["last"] == "one"
        assert "temp:scratch" not in recovered.state
        assert [e.content.parts[0].text for e in recovered.events] == ["one"]
        part = asyncio.run(
            TenantArtifactService().load_artifact(**scope(ALICE), filename="lesson.txt")
        )
        assert part.text == "one"


def test_restart_reused_ids_and_delete_are_scoped(runtime):
    _, database = runtime
    sessions = TenantSessionService()
    artifacts = TenantArtifactService()
    actors = [(ALICE, "one"), (OTHER_TENANT, "two"), (BOB, "three")]
    for actor, label in actors:
        with identity.identity_scope(actor):
            args = scope(actor)
            assert asyncio.run(sessions.get_session(**args)) is None
            assert not asyncio.run(sessions.list_sessions(app_name=APP)).sessions
            session = asyncio.run(sessions.create_session(**args))
            assert session.state == {}
            event = turn(label)
            event.actions.state_delta.update({"user:label": label, "app:label": label})
            asyncio.run(sessions.append_event(session, event))
            for filename in ("lesson.txt", "user:profile.txt"):
                assert asyncio.run(artifacts.save_artifact(
                    **args, filename=filename, artifact=types.Part(text=label)
                )) == 0
    subprocess.run(
        [sys.executable, "-c", "import sys, test_session_postgres as t; "
         "t.read_in_fresh_process(sys.argv[1])", database],
        cwd="tests", check=True, timeout=60,
        env={**os.environ, "PYTHONPATH": str(Path.cwd()), "PYTHON_DOTENV_DISABLED": "1"},
    )
    for actor, label in actors:
        with identity.identity_scope(actor):
            args = scope(actor)
            recovered = asyncio.run(sessions.get_session(**args))
            assert recovered.state["app:label"] == recovered.state["user:label"] == label
            assert recovered.events[0].content.parts[0].text == label
            artifact = asyncio.run(artifacts.load_artifact(**args, filename="lesson.txt"))
            assert artifact.text == label
            if actor == ALICE:
                asyncio.run(sessions.delete_session(**args))
                assert asyncio.run(sessions.get_session(**args)) is None
                fresh = asyncio.run(sessions.create_session(**args))
                assert not fresh.events and "last" not in fresh.state
                assert asyncio.run(artifacts.load_artifact(**args, filename="lesson.txt")) is None
            saved = asyncio.run(artifacts.load_artifact(**args, filename="user:profile.txt"))
            assert saved.text == label


def test_stale_writes_fail_even_after_recreating_the_same_session_id(runtime):
    sessions = TenantSessionService()
    args = scope(ALICE)
    with identity.identity_scope(ALICE):
        stale = asyncio.run(sessions.create_session(**args))
        current = asyncio.run(sessions.get_session(**args))
        asyncio.run(sessions.append_event(current, turn("committed")))
        with pytest.raises(ValueError, match="stale"):
            asyncio.run(sessions.append_event(stale, turn("lost race")))
        assert asyncio.run(sessions.get_session(**args)).state["last"] == "committed"
        asyncio.run(sessions.delete_session(**args))
        asyncio.run(sessions.create_session(**args))
        with pytest.raises(ValueError, match="stale"):
            asyncio.run(sessions.append_event(stale, turn("previous generation")))
        assert not asyncio.run(sessions.get_session(**args)).events
    with identity.identity_scope(OTHER_TENANT):
        asyncio.run(sessions.create_session(**args))
        with pytest.raises(PermissionError):
            asyncio.run(sessions.append_event(current, turn("wrong tenant")))


def test_revocation_denies_old_session_and_artifact_handles(runtime):
    admin, _ = runtime
    sessions = TenantSessionService()
    artifacts = TenantArtifactService()
    with identity.identity_scope(BOB):
        args = scope(BOB)
        session = asyncio.run(sessions.create_session(**args))
        file = dict(args, filename="lesson.txt")
        asyncio.run(artifacts.save_artifact(**file, artifact=types.Part(text="private")))
        admin.cursor().execute(
            "SELECT * FROM revoke_tenant_member(%s,%s,%s)", (TENANT, OWNER, str(BOB.subject_id))
        )
        admin.commit()
        with pytest.raises(PermissionError):
            asyncio.run(sessions.get_session(**args))
        with pytest.raises(PermissionError):
            asyncio.run(sessions.append_event(session, turn("revoked")))
        with pytest.raises(PermissionError):
            asyncio.run(artifacts.load_artifact(**file))
        with pytest.raises(PermissionError):
            asyncio.run(artifacts.delete_artifact(**file))


def test_sql_event_windows_filter_before_limiting_and_preserve_append_order(runtime, monkeypatch):
    _, database = runtime
    sessions = TenantSessionService()
    args = scope(ALICE)
    with identity.identity_scope(ALICE):
        session = asyncio.run(sessions.create_session(**args, state={"user:key": "value"}))
        # Repeated, nonmonotonic timestamps ensure pagination uses a unique cursor.
        for i in range(36):
            event = turn(str(i))
            event.timestamp = i % 4 + 0.5
            asyncio.run(sessions.append_event(session, event))

        # A compatible rollback still sees the original unpaged read contract.
        legacy = asyncio.run(execute(database, "session_get", {"session_id": session.id}))
        assert len(legacy["events"]) == 36
        assert legacy["state"] == {"user:key": "value", "last": "35"}
        sizes = []

        async def record_page(op, payload):
            result = await execute(database, op, payload)
            if op == "session_page":
                sizes.append(len(result["events"]))
            return result

        monkeypatch.setattr(session_store, "execute", record_page)
        for config, indices, expected_sizes in (
            (None, list(range(36)), [16, 16, 4]),
            (GetSessionConfig(num_recent_events=0), [], [0]),
            (GetSessionConfig(after_timestamp=4), [], [0]),
            (GetSessionConfig(num_recent_events=16), list(range(20, 36)), [16]),
            (GetSessionConfig(num_recent_events=17, after_timestamp=2.5),
             [i for i in range(36) if i % 4 >= 2][-17:], [16, 1]),
        ):
            sizes.clear()
            window = asyncio.run(sessions.get_session(**args, config=config))
            assert [e.content.parts[0].text for e in window.events] == list(map(str, indices))
            assert sizes == expected_sizes
            assert window.state == {"user:key": "value", "last": "35"}
        asyncio.run(sessions.append_event(window, turn("new")))
        assert len(asyncio.run(sessions.get_session(**args)).events) == 37


def test_sparse_history_over_thousands_of_nonconsecutive_revisions(runtime):
    admin, _ = runtime
    service = TenantSessionService()
    with identity.identity_scope(ALICE):
        args = scope(ALICE)
        asyncio.run(service.create_session(**args))
        cursor = admin.cursor()
        # Simulate interleaved writes to other sessions and tied timestamps.
        cursor.execute(
            "INSERT INTO chat_events SELECT tenant_id,owner_id,session_id,version+3*i,"
            "jsonb_build_object('id',i::text,'author','user','timestamp',"
            "CASE WHEN mod(i,101)=0 THEN 5 ELSE 1 END) "
            "FROM chat_sessions CROSS JOIN generate_series(1,4096) i"
        )
        cursor.execute("UPDATE chat_sessions SET version=version+3*4096")
        cursor.execute("SELECT setval('runtime_revision',max(version)) FROM chat_sessions")
        admin.commit()
        config = GetSessionConfig(num_recent_events=33, after_timestamp=5)
        session = asyncio.run(service.get_session(**args, config=config))
        assert [event.id for event in session.events] == [
            str(i) for i in list(range(101, 4097, 101))[-33:]
        ]
        asyncio.run(service.append_event(session, turn("last")))
        latest = asyncio.run(service.get_session(
            **args, config=GetSessionConfig(num_recent_events=1),
        ))
        assert latest.events[0].content.parts[0].text == "last"


def test_read_rejects_mid_page_change_and_checks_new_membership(runtime, monkeypatch):
    admin, database = runtime
    service = TenantSessionService()
    args = scope(BOB)
    with identity.identity_scope(BOB):
        session = asyncio.run(service.create_session(**args))
        for i in range(17):
            asyncio.run(service.append_event(session, turn(str(i))))

        async def interleave(op, payload):
            if "before_version" in payload:
                if revoke:
                    admin.cursor().execute(
                        "SELECT * FROM revoke_tenant_member(%s,%s,%s)",
                        (TENANT, OWNER, str(BOB.subject_id)),
                    )
                    admin.commit()
                else:
                    await service.append_event(session, turn("concurrent"))
            return await execute(database, op, payload)

        monkeypatch.setattr(session_store, "execute", interleave)
        revoke = False
        with pytest.raises(ValueError, match="changed"):
            asyncio.run(service.get_session(**args))
        revoke = True
        with pytest.raises(PermissionError):
            asyncio.run(service.get_session(**args))


def test_page_boundary_rejects_invalid_cursors_and_scope_and_hides_expired_data(runtime):
    admin, _ = runtime
    cursor = admin.cursor()
    with identity.identity_scope(ALICE):
        service = TenantSessionService()
        session = asyncio.run(service.create_session(**scope(ALICE)))
        asyncio.run(service.append_event(session, turn("expired")))
        cursor.execute("UPDATE chat_sessions SET updated_at=now()-interval '31 days'")
        admin.commit()
        assert asyncio.run(service.get_session(**scope(ALICE))) is None
    cursor.execute("SET LOCAL ROLE productivity_app")
    cursor.execute(
        "SELECT has_function_privilege(current_user,"
        "'public.runtime_storage_command(uuid,uuid,text,jsonb)', 'EXECUTE')"
    )
    assert not cursor.fetchone()[0]
    for invalid in [
        {"num_recent_events": 17}, {"num_recent_events": -1}, {"num_recent_events": 1.9},
        {"num_recent_events": "2"}, {"before_version": 7}, {"version": 12},
        {"after_timestamp": "nan"}, {"tenant_id": TENANT}, {"owner_id": OWNER},
        {"version": 12, "before_version": 9999999999999999999},
    ]:
        payload = {"session_id": "lesson-1", "num_recent_events": 1, **invalid}
        cursor.execute(
            "SELECT public.runtime_command(%s,%s,'session_page',%s::jsonb)",
            (TENANT, OWNER, json.dumps(payload)),
        )
        assert cursor.fetchone()[0] == {"error": "invalid"}


def test_bounded_history_and_summary_projection_at_volume(runtime, monkeypatch):
    import tracemalloc
    from time import perf_counter

    admin, database = runtime
    with identity.identity_scope(ALICE):
        args = scope(ALICE)
        service = TenantSessionService()
        asyncio.run(service.create_session(**args))
        cursor = admin.cursor()
        cursor.execute(
            "INSERT INTO chat_events SELECT tenant_id,owner_id,session_id,version+2*i,"
            "jsonb_build_object('id',i::text,'author','user','timestamp',1,"
            "'content',jsonb_build_object('role','user','parts',jsonb_build_array("
            "jsonb_build_object('text',repeat('a',2048))))) "
            "FROM chat_sessions CROSS JOIN generate_series(1,4096) i"
        )
        cursor.execute("UPDATE chat_sessions SET version=version+2*4096")
        cursor.execute("SELECT setval('runtime_revision',max(version)) FROM chat_sessions")
        admin.commit()
        sizes = []

        async def measured(op, payload):
            result = await execute(database, op, payload)
            if op == "session_page":
                sizes.append(len(result["events"]))
            if op == "session_summaries":
                for row in result["sessions"]:
                    assert set(row) == {"session_id", "version", "updated_at"}
            return result

        monkeypatch.setattr(session_store, "execute", measured)
        timings = []
        tracemalloc.start()
        try:
            for _ in range(3):
                sizes.clear()
                start = perf_counter()
                window = asyncio.run(service.get_session(**args))
                timings.append(round((perf_counter() - start) * 1000, 2))
                assert [event.id for event in window.events] == [str(i) for i in range(4033, 4097)]
                assert sizes == [16] * 4
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        print(json.dumps({
            "history_rows": 4096, "text_bytes": 2048, "pages": len(sizes),
            "events": sum(sizes), "elapsed_ms": timings, "python_peak_bytes": peak,
        }))
        asyncio.run(service.append_event(window, turn("latest")))
        cursor.execute("SELECT count(*) FROM chat_events")
        assert cursor.fetchone()[0] == 4097
        cursor.execute(
            "INSERT INTO chat_sessions(tenant_id,owner_id,session_id,updated_at,state) "
            "SELECT %s,%s,'item-'||i,now()-i*interval '1 second','{\"private\":1}' "
            "FROM generate_series(1,125) i", (TENANT, OWNER),
        )
        admin.commit()
        summaries = asyncio.run(service.list_sessions(app_name=APP)).sessions
        expected = ["lesson-1", *[f"item-{i}" for i in range(1, 100)]]
        assert [item.id for item in summaries] == expected
        assert all(not item.state and not item.events for item in summaries)
        # Older sessions remain addressable by ID.
        args["session_id"] = "item-125"
        assert asyncio.run(service.get_session(**args)).state == {"private": 1}


def test_expired_session_younger_artifact_and_cross_account_isolation(runtime):
    admin, _ = runtime
    sessions = TenantSessionService()
    artifacts = TenantArtifactService()
    cursor = admin.cursor()

    with identity.identity_scope(ALICE):
        alice_args = scope(ALICE)
        alice_session = asyncio.run(sessions.create_session(**alice_args))
        asyncio.run(artifacts.save_artifact(
            **alice_args, filename="keep.txt", artifact=types.Part(text="younger")
        ))
        asyncio.run(artifacts.save_artifact(
            **alice_args, filename="user:shared.txt", artifact=types.Part(text="alice-user")
        ))
        alice_versions = asyncio.run(artifacts.list_artifact_versions(
            **alice_args, filename="user:shared.txt"
        ))
        cursor.execute(
            "UPDATE chat_sessions SET updated_at=now()-interval '721 hours' "
            "WHERE tenant_id=%s AND owner_id=%s AND session_id=%s",
            (TENANT, OWNER, "lesson-1"),
        )
        admin.commit()
        assert asyncio.run(sessions.get_session(**alice_args)) is None
        with pytest.raises(ValueError, match="stale or expired"):
            asyncio.run(sessions.append_event(alice_session, turn("revive")))
        with pytest.raises(Exception, match="already exists"):
            asyncio.run(sessions.create_session(**alice_args))
        with pytest.raises(PermissionError):
            asyncio.run(artifacts.save_artifact(
                **alice_args, filename="blocked.txt", artifact=types.Part(text="no")
            ))
        assert asyncio.run(artifacts.load_artifact(
            **alice_args, filename="keep.txt"
        )).text == "younger"
        assert asyncio.run(artifacts.list_artifact_keys(**alice_args)) == [
            "keep.txt", "user:shared.txt"
        ]
        assert len(asyncio.run(artifacts.list_artifact_versions(
            **alice_args, filename="keep.txt"
        ))) == 1

    # Same subject in another tenant and peer in same tenant remain isolated.
    for actor in (OTHER_TENANT, BOB):
        with identity.identity_scope(actor):
            other_args = scope(actor)
            asyncio.run(sessions.create_session(**other_args))
            assert asyncio.run(artifacts.load_artifact(
                **other_args, filename="keep.txt"
            )) is None
            assert asyncio.run(artifacts.load_artifact(
                **other_args, filename="user:shared.txt"
            )) is None
            assert asyncio.run(artifacts.list_artifact_keys(**other_args)) == []
            assert asyncio.run(artifacts.list_artifact_versions(
                **other_args, filename="user:shared.txt"
            )) == []
            asyncio.run(artifacts.delete_artifact(**other_args, filename="keep.txt"))
            asyncio.run(artifacts.delete_artifact(**other_args, filename="user:shared.txt"))
            if actor == OTHER_TENANT:
                asyncio.run(artifacts.save_artifact(
                    **other_args, filename="user:shared.txt",
                    artifact=types.Part(text="other-tenant"),
                ))
                other_versions = asyncio.run(artifacts.list_artifact_versions(
                    **other_args, filename="user:shared.txt"
                ))
                assert other_versions[0].canonical_uri != alice_versions[0].canonical_uri

    # Live session hides expired artifacts while keeping younger ones readable.
    with identity.identity_scope(ALICE):
        live_args = {"app_name": APP, "user_id": str(ALICE.subject_id), "session_id": "live-1"}
        asyncio.run(sessions.create_session(**live_args))
        asyncio.run(artifacts.save_artifact(
            **live_args, filename="old.txt", artifact=types.Part(text="stale")
        ))
        asyncio.run(artifacts.save_artifact(
            **live_args, filename="fresh.txt", artifact=types.Part(text="live")
        ))
        cursor.execute(
            "UPDATE chat_artifacts SET created_at=now()-interval '721 hours' "
            "WHERE tenant_id=%s AND owner_id=%s AND scope='live-1' AND filename='old.txt'",
            (TENANT, OWNER),
        )
        admin.commit()
        assert asyncio.run(artifacts.load_artifact(**live_args, filename="old.txt")) is None
        assert asyncio.run(artifacts.load_artifact(
            **live_args, filename="fresh.txt"
        )).text == "live"
        assert asyncio.run(artifacts.list_artifact_keys(**live_args)) == [
            "fresh.txt", "user:shared.txt"
        ]
        assert asyncio.run(artifacts.list_artifact_versions(
            **live_args, filename="old.txt"
        )) == []
        # Deleting the younger artifact on the expired session still succeeds.
        asyncio.run(artifacts.delete_artifact(**alice_args, filename="keep.txt"))
        assert asyncio.run(artifacts.load_artifact(**alice_args, filename="keep.txt")) is None
        assert asyncio.run(artifacts.load_artifact(
            **alice_args, filename="user:shared.txt"
        )).text == "alice-user"


def test_two_connection_append_race_and_256_event_ceiling(runtime, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    admin, database = runtime
    sessions = TenantSessionService()
    args = scope(ALICE)
    with identity.identity_scope(ALICE):
        first_handle = asyncio.run(sessions.create_session(**args))
        second_handle = asyncio.run(sessions.get_session(**args))
        gate = Barrier(2, timeout=20)

        def compete(handle, text):
            with identity.identity_scope(ALICE):
                gate.wait()
                try:
                    asyncio.run(sessions.append_event(handle, turn(text)))
                    return "ok"
                except ValueError as error:
                    assert "stale" in str(error)
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            left = pool.submit(compete, first_handle, "left")
            right = pool.submit(compete, second_handle, "right")
            outcomes = {left.result(), right.result()}
        assert outcomes == {"ok", "conflict"}
        assert len(asyncio.run(sessions.get_session(**args)).events) == 1

        # Verify the 256-event ceiling against real 16-event PostgreSQL pages.
        cursor = admin.cursor()
        cursor.execute(
            "INSERT INTO chat_events SELECT tenant_id,owner_id,session_id,version+i,"
            "jsonb_build_object('id',i::text,'author','user','timestamp',1) "
            "FROM chat_sessions CROSS JOIN generate_series(1,260) i"
        )
        cursor.execute("UPDATE chat_sessions SET version=version+260")
        cursor.execute("SELECT setval('runtime_revision',max(version)) FROM chat_sessions")
        admin.commit()
        pages = []

        async def record(op, payload):
            result = await execute(database, op, payload)
            if op == "session_page":
                pages.append(len(result["events"]))
            return result

        monkeypatch.setattr(session_store, "execute", record)
        capped = asyncio.run(sessions.get_session(
            **args, config=GetSessionConfig(num_recent_events=256)
        ))
        assert [e.id for e in capped.events] == [str(i) for i in range(5, 261)]
        assert pages == [16] * 16
        pages.clear()
        with pytest.raises(ValueError, match="256"):
            asyncio.run(sessions.get_session(
                **args, config=GetSessionConfig(num_recent_events=257)
            ))
        assert pages == []
