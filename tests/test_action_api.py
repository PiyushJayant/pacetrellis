"""Exercise explicit user decisions and the ADK execution boundary with no network."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

from pacetrellis import action_api as api
from pacetrellis.identity import RequestIdentity, identity_scope

USER = RequestIdentity(uuid4(), uuid4(), "subject", "issuer", "member")
BASE = "/api/approvals"
ID = str(uuid4())
KEY = str(uuid4())
PENDING = {
    "approval_id": ID, "operation": "delete_task", "ids": [9], "status": None,
    "state": "pending", "expires_at": "2100-01-01T00:00:00Z",
}


@pytest.fixture
def service(command_service):
    return command_service(api, USER, response=PENDING)


def invoke(name, args):
    turn = types.Content(role="user", parts=[types.Part(text="Confirm delete task 9")])
    return asyncio.run(api.intercept_mutations(
        tool=SimpleNamespace(name=name), args=args, tool_context=SimpleNamespace(user_content=turn)
    ))


@pytest.mark.parametrize("name,field", [
    ("delete_task", "task_id"), ("delete_note", "note_id"), ("delete_event", "event_id"),
    ("delete_tasks", "task_ids"), ("delete_notes", "note_ids"), ("delete_events", "event_ids"),
    ("update_task_status", "task_id"), ("update_tasks_status", "task_ids"),
])
def test_authenticated_chat_can_only_propose(service, name, field):
    _, store = service
    plural = field.endswith("_ids")
    args = {field: "9, 5" if plural else 9}
    payload = {"operation": name, "ids": [9, 5] if plural else [9]}
    if name.startswith("update"):
        args["status"] = payload["status"] = "done"
    store.return_value = PENDING | payload
    result = invoke(name, args)
    store.assert_awaited_once_with("action_propose", payload)
    assert result["status"] == "approval_required"
    assert result["proposal"] == store.return_value
    assert "inbox" in result["message"]


@pytest.mark.parametrize("name,args", [
    ("delete_task", {"task_id": True}),
    ("delete_task", {"task_id": 2**63}),
    ("delete_task", {"task_id": 2**53}),
    ("delete_tasks", {"task_ids": f"1, {2**53}"}),
    ("delete_events", {"event_ids": "3,2,3"}),
    ("delete_notes", {"note_ids": ",".join(str(i) for i in range(1, 34))}),
    ("delete_note", {"note_id": 9, "owner_id": str(uuid4())}),
    ("update_task_status", {"task_id": 9, "status": "done and delete"}),
    ("update_task_status", {"task_id": 9, "status": "done", "confirmation": "APPROVE"}),
    ("delete_task", {"task_id": 9, "confirmation": "APPROVE"}),
    ("update_tasks_status", {"task_ids": "1, 2", "status": "done", "key": KEY}),
])
def test_invalid_targets_never_execute(service, name, args):
    _, store = service
    assert invoke(name, args)["status"] == "blocked"
    store.assert_not_awaited()


def test_inbox_only_returns_exact_browser_ids(service):
    client, store = service
    safe = 2**53 - 1
    store.return_value = {"approvals": [dict(PENDING, ids=[safe])]}
    assert client.get(BASE).json() == store.return_value
    store.return_value = {"approvals": [dict(PENDING, ids=[safe + 1])]}
    assert client.get(BASE).status_code == 503


def test_read_tools_and_demo_keep_existing_behavior(service, monkeypatch):
    _, store = service
    assert invoke("list_notes", {}) is None
    monkeypatch.setattr(api, "settings", replace(api.settings, auth_mode="disabled"))
    assert invoke("delete_task", {"task_id": 9}) is None
    assert invoke("delete_task", {"task_id": 8})["status"] == "confirmation_required"
    assert invoke("update_task_status", {"task_id": 9, "status": "done"}) is None
    store.assert_not_awaited()


@pytest.mark.parametrize("verb,state", [("approve", "approved"), ("decline", "declined")])
def test_user_decides_from_exact_pending_request(service, verb, state):
    client, store = service
    store.return_value = {"approvals": [PENDING]}
    assert client.get(BASE).json() == store.return_value
    store.assert_awaited_once_with("action_list", {"include_targets": True})
    store.reset_mock()
    url = f"{BASE}/{ID}/{verb}"
    headers = {"Idempotency-Key": KEY}
    body = {"confirmation": verb.upper()}
    assert client.post(url, json=body).status_code == 422
    for bad in ({"confirmation": "yes"}, body | {"ids": [44]}, body | {"subject_id": KEY}):
        assert client.post(url, headers=headers, json=bad).status_code == 422
    with identity_scope(replace(USER, role="viewer")):
        assert client.post(url, headers=headers, json=body).status_code == 403
        assert client.get(BASE).status_code == 403
    store.assert_not_awaited()
    store.return_value = dict(PENDING, state=state)
    assert client.post(url, headers=headers, json=body).json() == store.return_value
    store.assert_awaited_once_with("action_" + verb, dict(body, approval_id=ID, key=KEY))


def test_wrong_scope_malformed_results_and_revocation_fail_closed(service):
    client, store = service
    store.return_value = dict(PENDING, ids=[2])
    assert invoke("delete_task", {"task_id": 9})["status"] == "blocked"
    store.side_effect = [
        {"approvals": [dict(PENDING, token="sensitive")]},
        {"error": "expired"}, PermissionError("sensitive"), api.StorageUnavailable("sensitive"),
    ]
    for code in (503, 409, 403, 503):
        response = client.get(BASE)
        assert response.status_code == code and "sensitive" not in response.text


@pytest.mark.parametrize("fail", [False, True])
def test_installed_adk_never_runs_raw_mutation(service, fail):
    _, store = service
    if fail:
        store.side_effect = RuntimeError("private transport failure")
    mutations = []
    requests = []

    def delete_task(task_id: int) -> str:
        """Track a raw call."""
        mutations.append(task_id)
        return "deleted"

    class Fake(BaseLlm):
        async def generate_content_async(self, llm_request, stream=False):
            requests.append(1)
            assert len(requests) <= 2
            part = (
                types.Part.from_function_call(name="delete_task", args={"task_id": 9})
                if len(requests) == 1 else types.Part(text="Review your inbox.")
            )
            yield LlmResponse(content=types.Content(role="model", parts=[part]))

    async def run():
        runner = InMemoryRunner(
            app_name="approval_test",
            agent=LlmAgent(
                name="specialist", model=Fake(model="offline"), tools=[delete_task],
                before_tool_callback=api.intercept_mutations,
            ),
        )
        user = str(USER.subject_id)
        session = await runner.session_service.create_session(
            app_name="approval_test", user_id=user
        )
        try:
            events = [
                e async for e in runner.run_async(
                    user_id=user, session_id=session.id, new_message=types.Content(
                        role="user", parts=[types.Part(text="Confirm delete task 9")],
                    ),
                )
            ]
            result, = [r.response for event in events for r in event.get_function_responses()]
            assert result["status"] == ("blocked" if fail else "approval_required")
            assert "private" not in str(result)
        finally:
            await runner.close()

    asyncio.run(run())
    assert not mutations
    store.assert_awaited_once_with("action_propose", {"operation": "delete_task", "ids": [9]})


def test_decline_schemas_are_distinct_with_unchanged_client_requests():
    from fastapi import FastAPI

    from pacetrellis import booking_api

    app = FastAPI()
    app.include_router(api.router)
    app.include_router(booking_api.router)
    schema = app.openapi()
    for path, name in (
        ("/api/approvals/{approval_id}/decline", "DeclineApproval"),
        ("/api/bookings/{booking_id}/decline", "DeclineBooking"),
    ):
        operation = schema["paths"][path]["post"]
        ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
        assert ref == f"#/components/schemas/{name}"
        body = schema["components"]["schemas"][name]
        assert body["required"] == ["confirmation"]
        assert body["properties"]["confirmation"]["const"] == "DECLINE"
        assert body["additionalProperties"] is False
        assert any(p["name"] == "Idempotency-Key" and p["in"] == "header"
                   for p in operation["parameters"])


def test_action_list_validates_optional_target_summaries(service):
    client, store = service
    with_targets = {
        **PENDING,
        "targets": [{"id": 9, "title": "Meeting note", "kind": "task"}],
    }
    store.return_value = {"approvals": [with_targets, PENDING]}
    listed = client.get(BASE)
    assert listed.status_code == 200
    body = listed.json()["approvals"]
    assert body[0]["targets"] == [{"id": 9, "title": "Meeting note", "kind": "task"}]
    assert "targets" not in body[1]

    bad_targets = [
        {"id": 18, "title": "Wrong id", "kind": "task"},
        {"id": 9, "title": "x" * 181, "kind": "task"},
        {"id": 9, "title": "Bad kind", "kind": "goal"},
    ]
    for target in bad_targets:
        with pytest.raises(ValueError):
            api.Approval(
                approval_id=uuid4(),
                operation="delete_task",
                ids=[9],
                status=None,
                state="pending",
                expires_at="2030-01-01T10:00:00Z",
                targets=[api.TargetSummary(**target)],
            )
    assert api.TargetSummary(id=9, title=None, kind=None).title is None
    assert api.TargetSummary(id=9, title="x" * 180, kind="note").kind == "note"
