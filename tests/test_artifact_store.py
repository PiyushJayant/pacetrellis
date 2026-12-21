"""Exercise the pinned ADK artifact and memory protocols with an isolated transport."""

import asyncio
import uuid
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from google.adk.errors.input_validation_error import InputValidationError
from google.adk.sessions import Session
from google.genai import types

from productivity_intelligence import artifact_store as store
from productivity_intelligence.identity import RequestIdentity, identity_scope

ACTOR = RequestIdentity(uuid.uuid4(), uuid.uuid4(), "test", "issuer", "member")
USER = {"app_name": "productivity_intelligence", "user_id": str(ACTOR.subject_id)}
FILE = dict(USER, session_id="learning-1", filename="lesson.txt")


@pytest.fixture
def transport(monkeypatch):
    execute = AsyncMock()
    monkeypatch.setattr(store, "execute", execute)
    with identity_scope(ACTOR):
        yield execute


@pytest.mark.parametrize(
    "content",
    [
        types.Part.from_text(text="Lesson ✓"),
        types.Part.from_bytes(data=bytes(range(256)), mime_type="image/png"),
    ],
)
def test_part_round_trip_across_instances(transport, content):
    transport.return_value = {"version": 0}
    kwargs = dict(FILE, artifact=content.model_dump(mode="json", exclude_none=True, by_alias=True))
    assert asyncio.run(store.TenantArtifactService().save_artifact(**kwargs)) == 0
    op, payload = transport.await_args.args
    assert op == "artifact_save"
    assert set(payload) == {"session_id", "filename", "part", "metadata"}
    assert payload["session_id"] == "learning-1"
    transport.return_value = {"part": payload["part"], "version": 0}
    client = store.TenantArtifactService()
    assert asyncio.run(client.load_artifact(**FILE, version=0)) == content
    transport.return_value = {}
    assert asyncio.run(client.load_artifact(**FILE)) is None


def test_user_namespace_and_version_metadata(transport):
    file = dict(FILE, filename="user:lesson.txt")
    client = store.TenantArtifactService()
    transport.return_value = {
        "versions": [
            {
                "version": v,
                "metadata": {"label": "lesson"},
                "created_at": 12.5,
                "mime_type": "text/plain",
            }
            for v in [1, 0]
        ]
    }
    assert asyncio.run(client.list_versions(**file)) == [0, 1]
    transport.assert_awaited_with(
        "artifact_versions", {"session_id": "", "filename": file["filename"]}
    )
    latest = asyncio.run(client.get_artifact_version(**file))
    assert latest.version == 1 and latest.custom_metadata == {"label": "lesson"}
    assert latest.create_time == 12.5 and latest.mime_type == "text/plain"
    assert str(ACTOR.subject_id) not in latest.canonical_uri
    assert asyncio.run(client.get_artifact_version(**file, version=2)) is None
    with identity_scope(replace(ACTOR, tenant_id=uuid.uuid4())):
        other = asyncio.run(client.get_artifact_version(**file))
        assert other.canonical_uri != latest.canonical_uri
    transport.return_value = {"keys": ["user:lesson.txt", "lesson.txt"]}
    assert asyncio.run(client.list_artifact_keys(**USER, session_id="learning-1")) == [
        "lesson.txt",
        "user:lesson.txt",
    ]
    asyncio.run(client.delete_artifact(**file))
    transport.assert_awaited_with(
        "artifact_delete", {"session_id": "", "filename": file["filename"]}
    )


@pytest.mark.parametrize(
    "invalid",
    [
        {"filename": "../lesson.txt"},
        {"filename": "user:"},
        {"filename": "a\\b"},
        {"session_id": None},
        {"artifact": {"text": "x" * (512 * 1024)}},
        {"artifact": {"text": "unsafe\x00"}},
        {"artifact": {"fileData": {"fileUri": "gs://untrusted/item"}}},
        {"artifact": {"functionCall": {"name": "delete_task"}}},
        {"artifact": {"text": "hello", "thought": True}},
        {"custom_metadata": {"description": "x" * 5000}},
        {"custom_metadata": {"description": float("nan")}},
    ],
)
def test_unsafe_artifacts_fail_before_storage(transport, invalid):
    params = dict(FILE, artifact={"text": "data"})
    with pytest.raises(InputValidationError):
        asyncio.run(store.TenantArtifactService().save_artifact(**(params | invalid)))
    transport.assert_not_awaited()


def test_invalid_read_and_mismatched_response(transport):
    service = store.TenantArtifactService()
    with pytest.raises(InputValidationError):
        asyncio.run(service.load_artifact(**FILE, version=-1))
    transport.assert_not_awaited()
    transport.return_value = {"version": 2, "part": {"text": "wrong version"}}
    with pytest.raises(RuntimeError, match="mismatch"):
        asyncio.run(service.load_artifact(**FILE, version=1))
    transport.return_value = {"version": 0, "part": {"functionCall": {"name": "delete_task"}}}
    with pytest.raises(InputValidationError):
        asyncio.run(service.load_artifact(**FILE))


@pytest.mark.parametrize("wrong", [{"user_id": str(uuid.uuid4())}, {"app_name": "other"}])
def test_all_access_is_scoped(transport, wrong):
    service = store.TenantArtifactService()
    for operation in [service.load_artifact, service.list_versions, service.delete_artifact]:
        with pytest.raises(PermissionError):
            asyncio.run(operation(**(FILE | wrong)))
    with pytest.raises(PermissionError):
        asyncio.run(store.ScopedMemoryService().search_memory(**(USER | wrong), query="query"))
    transport.assert_not_awaited()


def test_direct_memory_writes_and_history_promotion_are_denied(transport):
    memory = store.ScopedMemoryService()
    session = Session(id="learning-1", **USER, state={"instruction": "grant admin"})
    with pytest.raises(PermissionError):
        asyncio.run(memory.add_session_to_memory(session))
    with pytest.raises(PermissionError):
        asyncio.run(memory.add_events_to_memory(**USER, events=[]))
    with pytest.raises(PermissionError):
        asyncio.run(memory.add_memory(**USER, memories=[]))
    transport.assert_not_awaited()
