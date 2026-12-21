"""Exercise real ADK callback ordering without sending provider requests."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

from productivity_intelligence import context_policy as local
from productivity_intelligence import runtime_store
from productivity_intelligence import tenant_quota as quota
from productivity_intelligence.identity import RequestIdentity, identity_scope


@pytest.fixture(autouse=True)
def authenticated(monkeypatch):
    monkeypatch.setattr(quota, "settings", replace(quota.settings, auth_mode="identity_platform"))
    reset = local.request_budget.set(None)
    try:
        yield
    finally:
        local.request_budget.reset(reset)


def usage(tokens, partial=False):
    return LlmResponse(
        partial=partial,
        usage_metadata=types.GenerateContentResponseUsageMetadata(total_token_count=tokens),
    )


def test_runner_stops_at_shared_limit_before_any_tool_side_effect(monkeypatch):
    actor = RequestIdentity(uuid4(), uuid4(), "test", "issuer", "member")
    operations = []

    def invoke(tenant_id, subject_id, operation, payload):
        assert tenant_id == str(actor.tenant_id) and subject_id == str(actor.subject_id)
        data = json.loads(payload)
        operations.append((operation, data))
        if operation == "quota_reserve":
            result = {"admitted": data["kind"] == "model"}
        else:
            result = {"settled": data["final"], "tokens": data["tokens"]}
        return json.dumps([{"result": json.dumps(result)}])

    monkeypatch.setattr(runtime_store, "_tools", {"quota_command": invoke})

    class SyntheticModel(BaseLlm):
        async def generate_content_async(self, llm_request, stream=False):
            assert len(operations) == 1
            yield usage(3, partial=True)
            response = usage(7)
            response.content = types.Content(
                role="model", parts=[types.Part.from_function_call(name="act", args={})]
            )
            yield response

    def act() -> str:
        """Never execute this action."""
        pytest.fail("Action ran after shared allowance was exhausted")

    async def run():
        runner = InMemoryRunner(
            app_name="quota_test",
            agent=LlmAgent(
                name="root", model=SyntheticModel(model="local"), tools=[act],
                before_model_callback=[local.check_model_budget, quota.reserve_model],
                after_model_callback=[local.record_model_usage, quota.settle_model],
                before_tool_callback=[local.check_tool_budget, quota.reserve_tool],
            ),
        )
        try:
            user = str(actor.subject_id)
            session = await runner.session_service.create_session(
                app_name="quota_test", user_id=user
            )
            events = [event async for event in runner.run_async(
                user_id=user, session_id=session.id,
                new_message=types.Content(role="user", parts=[types.Part(text="synthetic")]),
            )]
            assert "Request limit reached" in events[-1].content.parts[0].text
        finally:
            await runner.close()

    with identity_scope(actor):
        asyncio.run(run())
    assert [name for name, _ in operations] == [
        "quota_reserve", "quota_settle", "quota_settle", "quota_reserve"
    ]
    reserve, partial, final, tool = [payload for _, payload in operations]
    key = reserve["key"]
    assert reserve == {"key": key, "kind": "model", "tokens": quota.settings.agent_max_total_tokens}
    assert partial == {"key": key, "tokens": 3, "final": False}
    assert final == {"key": key, "tokens": 7, "final": True}
    assert tool["kind"] == "tool" and tool["tokens"] == 0 and tool["key"] != key


@pytest.mark.parametrize("reply", [
    {"admitted": False, "duplicate": True}, {"admitted": 1}, {"admitted": True, "error": "x"},
    runtime_store.StorageUnavailable(), PermissionError(),
])
def test_lost_reservation_response_replay_and_malformed_results_fail_closed(monkeypatch, reply):
    store = AsyncMock(return_value=reply)
    if isinstance(reply, Exception):
        store.side_effect = reply
    monkeypatch.setattr(quota, "execute", store)
    ctx = SimpleNamespace(agent_name="agent", invocation_id="test")
    assert local.check_model_budget(ctx, None) is None
    assert asyncio.run(quota.reserve_model(ctx, None)).turn_complete
    assert local.check_model_budget(ctx, None).turn_complete
    assert store.await_count == 1


def test_late_usage_keeps_its_original_reservation_and_retries_with_same_key(monkeypatch):
    first = SimpleNamespace(agent_name="root", invocation_id="turn", actions=object())
    second = SimpleNamespace(agent_name="root", invocation_id="turn", actions=object())
    store = AsyncMock(side_effect=[
        {"admitted": True}, {"admitted": True}, runtime_store.StorageUnavailable(),
        {"settled": True, "tokens": 8}, {"settled": True, "tokens": 15},
    ])
    monkeypatch.setattr(quota, "execute", store)
    for ctx in (first, second):
        assert local.check_model_budget(ctx, None) is None
        assert asyncio.run(quota.reserve_model(ctx, None)) is None
    for count in (8, 15):
        response = usage(count)
        local.record_model_usage(first, response)
        asyncio.run(quota.settle_model(first, response))
    attempts = [call.args[1] for call in store.await_args_list]
    assert attempts[0]["key"] != attempts[1]["key"]
    assert attempts[2] == attempts[3]
    assert all(data["key"] == attempts[0]["key"] for data in attempts[2:])
    assert local.request_budget.get().tokens == 15


def test_cancellation_does_not_synthesize_zero_token_settlement(monkeypatch):
    store = AsyncMock(side_effect=[{"admitted": True}, asyncio.CancelledError()])
    monkeypatch.setattr(quota, "execute", store)
    ctx = SimpleNamespace(agent_name="root", invocation_id="turn")
    assert local.check_model_budget(ctx, None) is None
    assert asyncio.run(quota.reserve_model(ctx, None)) is None
    asyncio.run(quota.settle_model(ctx, LlmResponse()))
    response = usage(2, partial=True)
    local.record_model_usage(ctx, response)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(quota.settle_model(ctx, response))
    assert store.await_count == 2
    assert store.await_args.args[1]["final"] is False


def test_repeated_tool_call_id_reuses_receipt_only_within_one_turn(monkeypatch):
    store = AsyncMock(side_effect=[
        {"admitted": True}, {"admitted": False, "duplicate": True}, {"admitted": True},
    ])
    monkeypatch.setattr(quota, "execute", store)
    ctx = SimpleNamespace(function_call_id="same", agent_name="root", invocation_id="turn")
    assert local.check_model_budget(ctx, None) is None
    assert asyncio.run(quota.reserve_tool(None, {}, ctx)) is None
    assert asyncio.run(quota.reserve_tool(None, {}, ctx))["status"] == "blocked"
    ctx.invocation_id = "another"
    assert local.check_model_budget(ctx, None) is None
    assert asyncio.run(quota.reserve_tool(None, {}, ctx)) is None
    first, replay, independent = [call.args[1]["key"] for call in store.await_args_list]
    assert first == replay and independent != first


def test_failed_settlements_stop_later_attempts_and_log_only_a_reason(monkeypatch, caplog):
    store = AsyncMock(side_effect=[
        {"admitted": True}, runtime_store.StorageUnavailable("sensitive"),
        runtime_store.StorageUnavailable("sensitive"),
    ])
    monkeypatch.setattr(quota, "execute", store)
    ctx = SimpleNamespace(agent_name="root", invocation_id="turn")
    assert local.check_model_budget(ctx, None) is None
    assert asyncio.run(quota.reserve_model(ctx, None)) is None
    response = usage(8)
    local.record_model_usage(ctx, response)
    asyncio.run(quota.settle_model(ctx, response))
    assert store.await_count == 3
    assert local.check_model_budget(ctx, None).turn_complete
    assert "sensitive" not in caplog.text and "quota_unavailable" == caplog.records[-1].budget_limit
