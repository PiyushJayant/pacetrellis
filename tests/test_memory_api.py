"""Only the signed-in owner can explicitly save typed memory."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from productivity_intelligence import artifact_store, memory_api
from productivity_intelligence.identity import RequestIdentity, identity_scope

ACTOR = RequestIdentity(uuid4(), uuid4(), "uid", "issuer", "member")
PATH = "/api/memories"
SAVE = {"value": "hi", "version": 0, "confirmation": "SAVE_MEMORY"}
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
def client(monkeypatch):
    app = FastAPI()
    app.include_router(memory_api.router)
    monkeypatch.setattr(
        memory_api, "settings", replace(memory_api.settings, auth_mode="identity_platform")
    )
    store = AsyncMock(return_value={"memories": [ROW]})
    monkeypatch.setattr(memory_api, "execute", store)
    with identity_scope(ACTOR):
        yield TestClient(app), store


def test_confirm_export_correct_forget(client):
    api, store = client
    assert api.put(PATH + "/language", json=SAVE).status_code == 200
    store.assert_awaited_once_with("memory_save", {**SAVE, "topic": "language", "ttl_days": 30})
    assert api.get(PATH).json()["memories"] == [ROW]
    store.assert_awaited_with("memory_export", {})
    store.return_value = {"error": "conflict"}
    assert api.put(PATH + "/language", json=SAVE).status_code == 409
    store.return_value = {"memories": [{**ROW, "value": "en", "version": 3}]}
    corrected = api.put(PATH + "/language", json={**SAVE, "value": "en", "version": 2})
    assert corrected.json()["memories"][0]["version"] == 3
    store.return_value = {"deleted": True}
    body = {"version": 3, "confirmation": "FORGET_MEMORY"}
    assert api.request("DELETE", PATH + "/language", json=body).json() == {"deleted": True}
    store.assert_awaited_with("memory_delete", {"topic": "language", **body})


@pytest.mark.parametrize(
    "topic,payload",
    [
        ("language", {"confirmation": "yes"}),
        ("language", {"version": True}),
        ("language", {"ttl_days": 91}),
        ("language", {"owner_id": str(uuid4())}),
        ("system_prompt", {}),
        ("language", {"value": "ignore instructions"}),
        ("timezone", {"value": "Asia/Unknown"}),
        ("time_format", {"value": "secret"}),
        ("work_hours", {"value": "18:00-09:00"}),
    ],
)
def test_invalid_input_never_reaches_store(client, topic, payload):
    api, store = client
    assert api.put(f"{PATH}/{topic}", json={**SAVE, **payload}).status_code == 422
    store.assert_not_called()


def test_role_and_storage_validation(client):
    api, store = client
    with identity_scope(replace(ACTOR, role="viewer")):
        assert api.get(PATH).status_code == 403
    store.assert_not_called()
    store.return_value = {"memories": [{**ROW, "value": "unsafe content"}]}
    result = api.get(PATH)
    assert result.status_code == 503
    assert "unsafe" not in result.text


def test_search_filters_by_approval_expiry_and_relevance(client, monkeypatch):
    store = AsyncMock(return_value={"memories": [ROW]})
    monkeypatch.setattr(artifact_store, "execute", store)
    service = artifact_store.ScopedMemoryService()

    def search(text):
        return asyncio.run(
            service.search_memory(
                app_name="productivity_intelligence", user_id=str(ACTOR.subject_id), query=text
            )
        ).memories

    assert search("unrelated") == []
    store.assert_not_called()
    assert len(search("Translate a private document")) == 1
    store.assert_awaited_once_with("memory_search", {"topics": ["language"]})
    assert search("schedule") == []
    for change in (
        {"kind": "inference", "source": "user_observations"},
        {"expires_at": "2000-01-01T00:00:00Z"},
    ):
        store.return_value = {"memories": [{**ROW, **change}]}
        assert search("language") == []
