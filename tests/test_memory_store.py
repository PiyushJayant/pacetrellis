"""Separate memory reads and authorization from artifacts and conversation history."""

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from google.adk.sessions import Session

from productivity_intelligence import memory_store as store
from productivity_intelligence.identity import RequestIdentity, identity_scope

ACTOR = RequestIdentity(uuid.uuid4(), uuid.uuid4(), "test", "issuer", "member")
USER = {"app_name": "productivity_intelligence", "user_id": str(ACTOR.subject_id)}
ROW = {
    "topic": "language",
    "value": "hi",
    "version": 2,
    "kind": "preference",
    "source": "user_confirmed",
    "evidence_days": [],
    "updated_at": "2026-01-01T00:00:00Z",
    "expires_at": "2100-01-01T00:00:00Z",
}


@pytest.fixture
def transport(monkeypatch):
    execute = AsyncMock()
    monkeypatch.setattr(store, "execute", execute)
    with identity_scope(ACTOR):
        yield execute


@pytest.mark.parametrize("wrong", [{"user_id": str(uuid.uuid4())}, {"app_name": "other"}])
def test_memory_access_is_scoped(transport, wrong):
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


def test_search_filters_by_approval_expiry_and_relevance(transport):
    transport.return_value = {"memories": [ROW]}
    service = store.ScopedMemoryService()

    def search(text):
        return asyncio.run(service.search_memory(**USER, query=text)).memories

    assert search("unrelated") == []
    transport.assert_not_called()
    assert len(search("Translate a private document")) == 1
    transport.assert_awaited_once_with("memory_search", {"topics": ["language"]})
    assert search("schedule") == []
    for change in (
        {"kind": "inference", "source": "user_observations"},
        {"expires_at": "2000-01-01T00:00:00Z"},
    ):
        transport.return_value = {"memories": [{**ROW, **change}]}
        assert search("language") == []
