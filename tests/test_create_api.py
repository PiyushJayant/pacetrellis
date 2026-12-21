"""Authenticated chat create callbacks, request identity and private transport."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types
from test_identity import _turn

from productivity_intelligence import action_api, identity, runtime_store

USER = identity.RequestIdentity(uuid4(), uuid4(), "account", "issuer", "member")
TASK = {
    "title": "Learn SQL", "description": "", "priority": "medium",
    "due_date": "", "due_at": "2027-12-31T23:30:00Z",
}
NOTE = {"title": "Design notes", "content": "First note", "tags": ""}


@pytest.fixture
def authenticated(monkeypatch):
    config = replace(
        identity.settings, auth_mode="identity_platform", app_mode="full",
        default_timezone="Asia/Kolkata",
    )
    monkeypatch.setattr(action_api, "settings", config)
    monkeypatch.setattr(identity, "settings", config)
    monkeypatch.setattr(identity._verifier, "verify", lambda token: USER)
    monkeypatch.setattr(identity.membership_store, "authorize", lambda **kwargs: "member")


async def invoke(operation, args):
    return await action_api.intercept_mutations(SimpleNamespace(name=operation), args, None)


@pytest.mark.parametrize("path", ["/run", "/run_sse"])
def test_uuid_header_scopes_create_across_requests_and_hides_server_fields(
    monkeypatch, authenticated, path
):
    requests = []

    def transport(tenant_id, subject_id, operation, payload):
        assert tenant_id == str(USER.tenant_id) and subject_id == str(USER.subject_id)
        data = json.loads(payload)
        assert data["tenant_token"] == identity.current_tenant_token()
        assert data["subject_token"] == identity.current_subject_token()
        requests.append(data)
        row = {"id": 9, "operation": operation, "key": data["key"], "replayed": False}
        return json.dumps([{"result": json.dumps(row)}])

    monkeypatch.setattr(runtime_store, "_tools", {"create_command": transport})
    app = FastAPI()
    app.middleware("http")(identity.identity_middleware)

    @app.post(path)
    async def simulate_chat():
        return [
            await invoke("create_task", TASK),
            await invoke("create_task", dict(TASK, due_at="2028-01-01T05:00:00+05:30")),
            await invoke("create_note", NOTE),
        ]

    key = str(uuid4())
    body = _turn(str(USER.subject_id))
    with TestClient(app, headers={"Authorization": "Bearer signed"}) as client:
        for bad in ("bad", " ", key.replace("-", "")):
            assert client.post(path, json=body, headers={"Idempotency-Key": bad}).status_code == 400
        assert not requests
        for _ in range(2):
            response = client.post(path, json=body, headers={"Idempotency-Key": key})
            assert response.status_code == 200
            assert key not in response.text and "token" not in response.text
            task, duplicate, note = response.json()
            assert task == duplicate
            assert task["due_at_local"] == "2028-01-01 05:00"
            assert task["due_timezone"] == "Asia/Kolkata"
            assert note == dict(id=9, title=NOTE["title"], content_preview="First note",
                                tags="No tags")
        assert {data["key"] for data in requests} == {key}
        assert requests[0]["args"] == dict(TASK, due_date="2028-01-01")
        requests.clear()
        for _ in range(2):
            assert client.post(path, json=body).status_code == 200
        keys = [data["key"] for data in requests]
        assert keys[0] == keys[1] and keys[3] == keys[4] and len(set(keys)) == 4


def test_untrusted_arguments_viewers_and_missing_scope_do_not_execute(monkeypatch, authenticated):
    store = AsyncMock()
    monkeypatch.setattr(action_api, "execute", store)
    actor = replace(USER, creation_namespace=uuid4())
    with identity.identity_scope(actor):
        for bad in (
            {"key": str(uuid4())}, {"due_date": "2027-12-31"}, {"due_at": "tomorrow"},
            {"due_at": "2026-05-01T00:00:00"}, {"priority": "unknown"},
            {"due_at": "2026-05-01T00:00:00+00:99"},
            {"title": "  "}, {"description": "a" * 4097}, {"description": "\x00"},
            {"due_date": "2026-02-31"}, {"tenant_id": str(USER.tenant_id)},
        ):
            assert asyncio.run(invoke("create_task", TASK | bad))["status"] == "blocked"
        for bad in (
            {"subject_token": "bad"}, {"content": " "}, {"content": "x" * 65537},
            {"title": "x" * 257}, {"tags": 1},
        ):
            assert asyncio.run(invoke("create_note", NOTE | bad))["status"] == "blocked"
    for missing in (USER, replace(actor, role="viewer")):
        with identity.identity_scope(missing):
            assert asyncio.run(invoke("create_task", TASK))["status"] == "blocked"
    store.assert_not_awaited()
    monkeypatch.setattr(
        action_api, "settings", replace(action_api.settings, auth_mode="disabled")
    )
    assert asyncio.run(invoke("create_task", TASK)) is None


def test_wrong_operation_malformed_or_lost_receipt_never_falls_through(monkeypatch, authenticated):
    key = uuid4()
    valid = {"key": str(key), "operation": "create_note", "id": 7, "replayed": True}
    store = AsyncMock(side_effect=[
        valid, dict(valid, operation="create_task"), dict(valid, key=str(uuid4())),
        dict(valid, id=True), dict(valid, replayed=1), dict(valid, token="private"),
        {"error": "conflict"}, PermissionError("private"), RuntimeError("private"),
    ])
    monkeypatch.setattr(action_api, "execute", store)
    with identity.identity_scope(replace(USER, creation_key=key, creation_namespace=uuid4())):
        result = asyncio.run(invoke("create_note", NOTE))
        assert result["id"] == 7 and result["replayed"] is True
        assert str(key) not in str(result)
        for _ in range(8):
            result = asyncio.run(invoke("create_note", NOTE))
            assert result["status"] == "blocked" and "private" not in str(result)


def test_installed_adk_never_falls_back_to_raw_create(monkeypatch, authenticated):
    writes, calls = [], []
    store = AsyncMock(side_effect=RuntimeError("receipt service unreachable"))
    monkeypatch.setattr(action_api, "execute", store)

    def create_note(title: str, content: str, tags: str) -> str:
        """Simulate a direct creation."""
        writes.append(title)
        return "created"

    class Fake(BaseLlm):
        async def generate_content_async(self, llm_request, stream=False):
            calls.append(1)
            assert len(calls) <= 2
            part = (
                types.Part.from_function_call(name="create_note", args=NOTE)
                if len(calls) == 1 else types.Part(text="Check your notes.")
            )
            yield LlmResponse(content=types.Content(role="model", parts=[part]))

    async def run():
        runner = InMemoryRunner(
            app_name="create_test",
            agent=LlmAgent(
                name="specialist", model=Fake(model="offline"), tools=[create_note],
                before_tool_callback=action_api.intercept_mutations,
            ),
        )
        try:
            user = str(USER.subject_id)
            session = await runner.session_service.create_session(
                app_name="create_test", user_id=user
            )
            events = [
                event async for event in runner.run_async(
                    user_id=user, session_id=session.id,
                    new_message=types.Content(role="user", parts=[types.Part(text="Add a note")]),
                )
            ]
            result, = [r.response for event in events for r in event.get_function_responses()]
            assert result["status"] == "blocked"
        finally:
            await runner.close()

    with identity.identity_scope(replace(USER, creation_namespace=uuid4())):
        asyncio.run(run())
    store.assert_awaited_once()
    assert not writes
