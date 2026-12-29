import json
import runpy
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.adk.agents.run_config import StreamingMode
from google.adk.cli.adk_web_server import AdkWebServer
from google.adk.events.event import Event
from google.genai import types

from pacetrellis import (
    chat_session_store,
    config,
    console_api,
    identity,
    observability,
)
from pacetrellis.response_validation import REPLY_FAILURE


@pytest.fixture
def client(monkeypatch):
    settings = replace(identity.settings, app_mode="full", auth_mode="identity_platform")
    actor = identity.RequestIdentity(uuid4(), uuid4(), "user", "issuer", "member")
    for module in (identity, console_api):
        monkeypatch.setattr(module, "settings", settings)
    monkeypatch.setattr(identity._verifier, "verify", lambda _token: actor)
    monkeypatch.setattr(identity.membership_store, "authorize", lambda **_kwargs: "member")
    app = FastAPI()
    app.middleware("http")(identity.identity_middleware)
    app.include_router(console_api.router)
    return TestClient(app)


def test_untrusted_requests_can_only_read_the_static_shell(client):
    for path in ("/console", "/console/console.css", "/console/console.js"):
        result = client.get(path)
        assert result.status_code == 200
        policy = result.headers["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in policy and "unsafe-inline" not in policy
        assert "connect-src 'self'" in policy
        assert (
            result.headers["Permissions-Policy"]
            == "camera=(), microphone=(self), geolocation=()"
        )
        assert "no-store" in result.headers["Cache-Control"]
        assert client.post(path).status_code == 401
    for path in (
        "/console/private", "/console/config.py", "/api/console/overview", "/api/console/tasks",
    ):
        assert client.get(path).status_code == 401


def _authenticated_chat_actor(monkeypatch):
    actor = identity.RequestIdentity(uuid4(), uuid4(), "member", "fixture", "member")
    settings = replace(identity.settings, app_mode="full", auth_mode="identity_platform")
    for module in (identity, config, console_api):
        monkeypatch.setattr(module, "settings", settings)
    monkeypatch.setattr(identity._verifier, "verify", lambda _token: actor)
    monkeypatch.setattr(identity.membership_store, "authorize", lambda **_kwargs: "member")
    monkeypatch.setattr(observability, "configure_logging", lambda: None)
    return actor


def test_console_conversation_uses_authenticated_adk_session_and_stream(monkeypatch):
    """Run the installed ADK HTTP routes, replacing only provider, database and runner."""
    actor = _authenticated_chat_actor(monkeypatch)
    user = str(actor.subject_id)
    key = uuid4()
    row = {"version": 1, "updated_at": 1, "events": [], "state": {}}

    async def store(operation, payload):
        assert identity.require_identity().subject_id == actor.subject_id
        if operation == "session_create":
            row["session_id"] = payload["session_id"]
        else:
            assert operation == "session_page" and payload["session_id"] == row["session_id"]
        return row

    class Runner:
        auto_create_session = False

        async def run_async(self, **kwargs):
            assert identity.require_identity().creation_key == key
            assert kwargs["user_id"] == user and kwargs["session_id"] == row["session_id"]
            assert kwargs["run_config"].streaming_mode == StreamingMode.SSE
            assert kwargs["new_message"].parts[0].text == "Plan a slot"
            for partial, text in [(True, "One"), (False, "One slot available")]:
                yield Event(
                    author="assistant", partial=partial,
                    content=types.Content(role="model", parts=[types.Part(text=text)]),
                )

    async def runner(self, app_name):
        assert app_name == "pacetrellis"
        return Runner()

    monkeypatch.setattr(chat_session_store, "execute", store)
    monkeypatch.setattr(AdkWebServer, "get_runner_async", runner)
    app = runpy.run_path("main.py")["app"]
    with TestClient(app, headers={"Authorization": "Bearer synthetic"}) as client:
        path = f"/apps/pacetrellis/users/{user}/sessions"
        result = client.post(path, json={})
        assert result.status_code == 200 and result.json()["id"] == row["session_id"]
        turn = {
            "appName": "pacetrellis", "userId": user,
            "sessionId": result.json()["id"], "streaming": True,
            "newMessage": {"role": "user", "parts": [{"text": "Plan a slot"}]},
        }
        result = client.post("/run_sse", json=turn, headers={"Idempotency-Key": str(key)})
        assert result.status_code == 200
        assert result.headers["content-type"].startswith("text/event-stream")
        assert "no-store" in result.headers["cache-control"]
        events = [json.loads(line[6:]) for line in result.text.splitlines() if line]
        assert events[0] == {"partial": True}
        assert events[-1]["partial"] is False
        assert events[-1]["content"] == {
            "role": "model", "parts": [{"text": "One slot available"}],
        }
        assert client.post("/run_sse", json=dict(turn, userId=str(uuid4()))).status_code == 403


def unsafe_chat_responses(monkeypatch):
    """Run synthetic unsafe model replies through both authenticated ADK transports."""
    actor = _authenticated_chat_actor(monkeypatch)

    class Runner:
        auto_create_session = True

        async def run_async(self, **kwargs):
            if kwargs.get("run_config"):
                yield Event(author="assistant", partial=True, content=types.Content(
                    role="model", parts=[types.Part(text="partial canary")],
                ))
            yield Event(author="assistant", partial=False, content=types.Content(
                role="model", parts=[types.Part(text=part) for part in _parts],
            ))

    async def runner(self, app_name):
        return Runner()

    monkeypatch.setattr(AdkWebServer, "get_runner_async", runner)
    app = runpy.run_path("main.py")["app"]
    responses = []
    with TestClient(app, headers={"Authorization": "Bearer synthetic"}) as client:
        for path in ("/run", "/run_sse"):
            turn = {
                "appName": "pacetrellis", "userId": str(actor.subject_id),
                "sessionId": "chat", "streaming": path.endswith("_sse"),
                "newMessage": {"role": "user", "parts": [{"text": "List tasks"}]},
            }
            for _parts in (
                ["Authoriz", "ation: Bearer canary"], ["trace_id: canary"], ["SQLSTATE canary"],
            ):
                result = client.post(path, json=turn)
                assert result.status_code == 200 and "canary" not in result.text
                if turn["streaming"]:
                    events = [json.loads(line[6:]) for line in result.text.splitlines() if line]
                    assert events[:-1] == [{"partial": True}]
                    responses.append(result.text)
                else:
                    events = result.json()
                assert events[-1] == {
                    "errorCode": "REPLY_UNAVAILABLE", "errorMessage": REPLY_FAILURE,
                }
    return responses


def test_chat_rejects_unsafe_final_model_text(monkeypatch):
    assert len(unsafe_chat_responses(monkeypatch)) == 3


def test_authenticated_stream_publishes_only_the_last_complete_model_answer():
    import asyncio

    from pacetrellis.chat_output import _checked_body

    async def read(*events, console=True):
        async def body():
            for event in events:
                yield b"data: " + json.dumps(event).encode() + b"\n\n"

        return [
            json.loads(chunk[6:])
            async for chunk in _checked_body(body(), True, console=console)
        ]

    previous = {"content": {"role": "model", "parts": [{"text": "premature canary"}]}}
    tool = {"content": {"role": "model", "parts": [
        {"functionCall": {"name": "canary"}}, {"text": "tool canary"},
    ]}}
    final = {
        "invocationId": "canary", "actions": {"stateDelta": {"private": "canary"}},
        "partial": False, "finishReason": "STOP", "content": {"role": "model", "parts": [
            {"text": "answer", "thoughtSignature": "canary"},
        ]},
    }
    assert asyncio.run(read(previous, tool, final)) == [
        {"partial": True},
        {"partial": False, "content": {"role": "model", "parts": [{"text": "answer"}]}},
    ]
    # Local ADK development still consumes its native tool envelopes.
    assert asyncio.run(read(tool, console=False)) == [tool]
    for last in (
        {"partial": True}, tool, {"error_code": "canary"}, {"error_message": "canary"},
        previous | {"finish_reason": "MAX_TOKENS"}, previous | {"finishReason": "SAFETY"},
        {"content": {"role": "model", "parts": [{"thought": True, "text": "canary"}]}},
    ):
        events = asyncio.run(read(previous, last))
        assert events[-1] == {"errorCode": "REPLY_UNAVAILABLE", "errorMessage": REPLY_FAILURE}
        assert "canary" not in str(events)


def test_chat_filter_handles_arbitrary_sse_chunks_and_invalid_or_oversized_input():
    import asyncio

    from pacetrellis.chat_output import _checked_body

    async def read(chunks, stream=True):
        async def body():
            for chunk in chunks:
                yield chunk
        return b"".join([chunk async for chunk in _checked_body(body(), stream)])

    event = {"content": {"role": "model", "parts": [{"text": "Available 🌏"}]}}
    frame = b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\r\n\r\n"
    checked = asyncio.run(read(bytes([byte]) for byte in frame))
    assert json.loads(checked[6:]) == event
    assert json.loads(asyncio.run(read([b"[", frame[6:].strip(), b"]"], False))) == [event]
    for bad in (frame[:-2], b"data: {canary}\n\n", b"x" * (1024 * 1024 + 1)):
        result = asyncio.run(read([bad]))
        assert json.loads(result[6:])["errorMessage"] == REPLY_FAILURE
        assert b"canary" not in result


def test_overview_validates_projection_and_requires_current_membership(client, monkeypatch):
    headers = {"Authorization": "Bearer valid"}
    stamp = "2030-01-02T15:00:00Z"
    row = dict(
        goal_id=str(uuid4()), run_id=None, version=1, outcome="Learn SQL", state="active",
        deadline=stamp, done_count=1, total=3, blocker=None, checks_left=5,
    )
    path = "/api/console/overview"

    async def execute(op, params):
        assert op == "console_overview" and params == {}
        return {"updated_at": stamp, "goals": [row]}

    monkeypatch.setattr(console_api, "execute", execute)
    result = client.get(path, headers=headers)
    assert result.status_code == 200 and result.json()["goals"][0]["done_count"] == 1
    assert "no-store" in result.headers["Cache-Control"]
    row["source_request"] = "do not echo this text"
    rejected = client.get(path, headers=headers)
    assert rejected.status_code == 503 and "echo" not in rejected.text
    monkeypatch.setattr(identity.membership_store, "authorize", lambda **_kwargs: "viewer")
    assert client.get(path, headers=headers).status_code == 403


def test_open_tasks_rejects_scope_overrides_and_validates_cursor(client, monkeypatch):
    path = "/api/console/tasks"
    headers = {"Authorization": "Bearer valid"}
    rows = [
        {"task_id": i, "title": f"Task {i}", "status": "pending"} for i in range(21, 0, -1)
    ]
    calls = []

    async def execute(op, params):
        calls.append((op, params))
        if params == {"before_id": 2}:
            return {"tasks": rows[-1:], "next_before_id": None}
        return {"tasks": rows[:20], "next_before_id": 2}

    monkeypatch.setattr(console_api, "execute", execute)
    first = client.get(path, headers=headers)
    assert first.status_code == 200 and first.json() == {"tasks": rows[:20], "next_before_id": 2}
    assert "no-store" in first.headers["Cache-Control"]
    assert client.get(path + "?before_id=2", headers=headers).json() == {
        "tasks": rows[-1:], "next_before_id": None,
    }
    for key in ("tenant_id", "subject_id", "owner_id", "limit"):
        assert client.get(path, headers=headers, params={key: 1}).status_code == 422
    for invalid in (0, -1, 2**53, "not-a-number"):
        assert client.get(path, headers=headers, params={"before_id": invalid}).status_code == 422
    monkeypatch.setattr(identity.membership_store, "authorize", lambda **_kwargs: "viewer")
    assert client.get(path, headers=headers).status_code == 403
    assert calls == [("console_tasks", {}), ("console_tasks", {"before_id": 2})]


def test_open_tasks_fails_closed_on_unexpected_storage_results(client, monkeypatch):
    path = "/api/console/tasks?before_id=10"
    headers = {"Authorization": "Bearer valid"}
    row = {"task_id": 9, "title": "Sensitive title", "status": "pending"}
    payload = {}

    async def execute(op, params):
        return payload

    monkeypatch.setattr(console_api, "execute", execute)
    for rows, cursor in (
        ([dict(row, owner_id="private")], None), ([dict(row, status="done")], None),
        ([dict(row, task_id=10)], None), ([row, row], None),
        ([dict(row, task_id=8), row], None), ([row], 9), ([], 7),
    ):
        payload.update(tasks=rows, next_before_id=cursor)
        rejected = client.get(path, headers=headers)
        assert rejected.status_code == 503 and "Sensitive" not in rejected.text

    async def revoked(op, params):
        raise PermissionError

    monkeypatch.setattr(console_api, "execute", revoked)
    assert client.get(path, headers=headers).status_code == 403


def test_favicon_routes_serve_without_auth(client):
    svg = client.get("/console/favicon.svg")
    assert svg.status_code == 200
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in svg.text
    ico = client.get("/favicon.ico")
    assert ico.status_code == 204
    assert client.post("/console/favicon.svg").status_code == 401
    assert client.post("/favicon.ico").status_code == 401


def test_goal_tasks_and_note_detail_enforce_scope_and_validation(client, monkeypatch):
    from uuid import uuid4

    gid = str(uuid4())
    other_gid = str(uuid4())
    headers = {"Authorization": "Bearer valid"}
    calls = []
    mode = {"tasks": "ok", "note": "ok"}

    async def execute(op, params):
        calls.append((op, params))
        if op == "console_goal_tasks":
            if mode["tasks"] == "forbidden":
                raise PermissionError("denied")
            if mode["tasks"] == "mismatch":
                return {"goal_id": other_gid, "tasks": []}
            if mode["tasks"] == "bad":
                return {"goal_id": gid, "tasks": [{"task_id": 0, "title": "x", "status": "bad"}]}
            if mode["tasks"] == "conflict":
                return {"error": "conflict"}
            if params["goal_id"] == gid:
                return {
                    "goal_id": gid,
                    "tasks": [
                        {"task_id": 10, "title": "First", "status": "done"},
                        {"task_id": 11, "title": None, "status": "missing"},
                    ],
                }
            return {"error": "not_found"}
        if op == "console_note_get":
            if mode["note"] == "forbidden":
                raise PermissionError("denied")
            if mode["note"] == "mismatch":
                return {
                    "note_id": 8, "title": "Wrong", "content": "x", "tags": "",
                    "created_at": "2030-01-01T10:00:00Z",
                }
            if mode["note"] == "bad":
                return {
                    "note_id": 7, "title": "x" * 257, "content": "x", "tags": "",
                    "created_at": "2030-01-01T10:00:00Z",
                }
            if mode["note"] == "error":
                return {"error": "unavailable"}
            if params["note_id"] == 7:
                return {
                    "note_id": 7,
                    "title": "Study note",
                    "content": "Safe text",
                    "tags": "sql",
                    "created_at": "2030-01-01T10:00:00Z",
                }
            return {"error": "not_found"}
        return {"error": "invalid"}

    monkeypatch.setattr(console_api, "execute", execute)
    tasks_res = client.get(f"/api/console/goals/{gid}/tasks", headers=headers)
    assert tasks_res.status_code == 200
    assert "no-store" in tasks_res.headers.get("cache-control", "")
    assert tasks_res.json()["tasks"][1] == {"task_id": 11, "title": None, "status": "missing"}
    assert client.get(f"/api/console/goals/{uuid4()}/tasks", headers=headers).status_code == 404
    assert client.get("/api/console/goals/not-a-uuid/tasks", headers=headers).status_code == 422

    note_res = client.get("/api/console/notes/7", headers=headers)
    assert note_res.status_code == 200
    assert "no-store" in note_res.headers.get("cache-control", "")
    assert note_res.json()["title"] == "Study note"
    assert client.get("/api/console/notes/99", headers=headers).status_code == 404
    assert client.get("/api/console/notes/0", headers=headers).status_code == 422
    assert client.get(f"/api/console/notes/{2**53}", headers=headers).status_code == 422
    assert calls[0] == ("console_goal_tasks", {"goal_id": gid})
    assert calls[2] == ("console_note_get", {"note_id": 7})

    for bad_mode, expected in (
        ("forbidden", 403), ("mismatch", 503), ("bad", 503), ("conflict", 503),
    ):
        mode["tasks"] = bad_mode
        res = client.get(f"/api/console/goals/{gid}/tasks", headers=headers)
        assert res.status_code == expected
    mode["tasks"] = "ok"
    for bad_mode, expected in (
        ("forbidden", 403), ("mismatch", 503), ("bad", 503), ("error", 503),
    ):
        mode["note"] = bad_mode
        assert client.get("/api/console/notes/7", headers=headers).status_code == expected
