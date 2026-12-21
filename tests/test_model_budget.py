"""Model guardrails use provider metadata and synthetic agents, never a paid model."""

import asyncio
import json
import runpy
import sys
from dataclasses import replace
from decimal import Decimal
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

from productivity_intelligence import action_api, config, status, tools
from productivity_intelligence import context_policy as policy
from productivity_intelligence.config import Settings
from productivity_intelligence.identity import RequestIdentity, identity_scope
from productivity_intelligence.observability import (
    JsonLogFormatter,
    request_observability_middleware,
)

ROOT = SimpleNamespace(agent_name="root", invocation_id="turn")
SPECIALIST = SimpleNamespace(agent_name="notes_agent", invocation_id="turn")


@pytest.fixture(autouse=True)
def clean_budget(monkeypatch):
    token = policy.request_budget.set(None)
    monkeypatch.setattr(
        policy,
        "settings",
        replace(
            policy.settings,
            agent_max_model_calls=3,
            agent_max_elapsed_seconds=30,
            agent_max_total_tokens=100,
            model_input_usd_per_million=None,
            model_output_usd_per_million=None,
            agent_max_cost_usd=None,
        ),
    )
    try:
        yield
    finally:
        policy.request_budget.reset(token)


def usage(agent, partial=False, **counts):
    response = LlmResponse(
        partial=partial, usage_metadata=types.GenerateContentResponseUsageMetadata(**counts)
    )
    policy.record_model_usage(agent, response)


def test_token_limit_counts_partial_deltas_and_includes_thoughts_and_tools():
    assert policy.check_model_budget(ROOT, None) is None
    usage(ROOT, partial=True, prompt_token_count=30, candidates_token_count=5)
    usage(ROOT, prompt_token_count=30, candidates_token_count=10, cached_content_token_count=12)
    usage(ROOT, total_token_count=40)
    assert policy.request_budget.get().tokens == 40
    assert policy.compact_specialist_history(SPECIALIST, None) is None
    usage(
        SPECIALIST,
        prompt_token_count=20,
        tool_use_prompt_token_count=25,
        candidates_token_count=10,
        thoughts_token_count=5,
    )
    assert policy.request_budget.get().tokens == 100
    assert policy.check_model_budget(ROOT, None).turn_complete
    assert policy.request_budget.get().cost == 0
    assert (
        policy.check_model_budget(SimpleNamespace(agent_name="root", invocation_id="next"), None)
        is None
    )


def test_cost_estimate_stops_next_agent(monkeypatch):
    monkeypatch.setattr(
        policy,
        "settings",
        replace(
            policy.settings,
            agent_max_cost_usd=Decimal("0.00008"),
            model_input_usd_per_million=Decimal(1),
            model_output_usd_per_million=Decimal(3),
        ),
    )
    policy.check_model_budget(ROOT, None)
    usage(
        ROOT,
        partial=True,
        prompt_token_count=20,
        candidates_token_count=10,
        thoughts_token_count=10,
    )
    usage(ROOT, total_token_count=40)
    assert policy.request_budget.get().cost == Decimal("0.00008")
    assert policy.compact_specialist_history(SPECIALIST, None).turn_complete


def test_elapsed_limit_applies_even_without_usage(monkeypatch):
    monkeypatch.setattr(policy, "time", SimpleNamespace(monotonic=lambda: 1))
    policy.check_model_budget(ROOT, None)
    policy.record_model_usage(ROOT, LlmResponse())
    monkeypatch.setattr(policy, "time", SimpleNamespace(monotonic=lambda: 31))
    assert policy.compact_specialist_history(SPECIALIST, None).turn_complete


def test_http_budget_is_shared_across_transfers_and_reset_between_requests():
    app = FastAPI()
    app.middleware("http")(request_observability_middleware)

    @app.get("/")
    async def run():
        policy.check_model_budget(ROOT, None)
        policy.compact_specialist_history(SPECIALIST, None)
        policy.check_model_budget(
            SimpleNamespace(agent_name="router", invocation_id="second"), None
        )
        return {
            "calls": policy.request_budget.get().calls,
            "blocked": bool(policy.check_model_budget(ROOT, None)),
        }

    client = TestClient(app)
    for _ in range(2):
        assert client.get("/").json() == {"calls": 3, "blocked": True}


def test_real_adk_stops_before_another_model_call(monkeypatch):
    monkeypatch.setattr(policy, "settings", replace(policy.settings, agent_max_model_calls=1))
    attempts = []

    class FakeModel(BaseLlm):
        async def generate_content_async(self, llm_request, stream=False):
            attempts.append(1)
            assert len(attempts) == 1
            yield LlmResponse(
                content=types.Content(
                    role="model", parts=[types.Part.from_function_call(name="ping", args={})]
                )
            )

    def ping() -> str:
        """Return a short test result."""
        return "ok"

    async def run():
        runner = InMemoryRunner(
            app_name="budget_test",
            agent=LlmAgent(
                name="root",
                model=FakeModel(model="local"),
                tools=[ping],
                before_model_callback=policy.check_model_budget,
                after_model_callback=policy.record_model_usage,
            ),
        )
        session = await runner.session_service.create_session(app_name="budget_test", user_id="me")
        events = [
            event
            async for event in runner.run_async(
                user_id="me",
                session_id=session.id,
                new_message=types.Content(role="user", parts=[types.Part(text="ping")]),
            )
        ]
        assert "Request limit reached" in events[-1].content.parts[0].text
        assert attempts == [1]
        await runner.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "name,value",
    [
        ("AGENT_MAX_MODEL_CALLS", "0"),
        ("AGENT_MAX_ELAPSED_SECONDS", "-1"),
        ("AGENT_MAX_TOTAL_TOKENS", "2.5"),
        ("AGENT_MAX_COST_USD", "NaN"),
        ("MODEL_INPUT_USD_PER_MILLION", "inf"),
        ("MODEL_OUTPUT_USD_PER_MILLION", "0"),
        ("AGENT_MAX_COST_USD", "0.05"),
        ("MODEL_INPUT_USD_PER_MILLION", "1"),
    ],
)
def test_invalid_or_incomplete_operator_limits(monkeypatch, name, value):
    for key in (
        "AGENT_MAX_COST_USD",
        "MODEL_INPUT_USD_PER_MILLION",
        "MODEL_OUTPUT_USD_PER_MILLION",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        Settings.from_env()


def tool(name, args=None, context=ROOT):
    return policy.check_tool_budget(
        tool=SimpleNamespace(name=name), args=args or {}, tool_context=context
    )


def test_third_identical_read_stops_the_turn_and_redacts_arguments(caplog):
    policy.check_model_budget(ROOT, None)
    args = {"start_date": "private-boundary", "grain": "day"}
    assert tool("get_productivity_trends", args) is None
    assert tool("get_productivity_trends", {**args, "grain": "week"}) is None
    assert tool("get_productivity_trends", dict(reversed(args.items())), SPECIALIST) is None
    result = tool("get_productivity_trends", args)
    assert result["status"] == "blocked"
    assert tool("create_note")["status"] == "blocked"
    budget = policy.request_budget.get()
    assert budget.tool_calls == 3 and len(budget.reads) == 2
    record = json.loads(JsonLogFormatter().format(caplog.records[-1]))
    assert record["budget_limit"] == "repeated_read"
    assert record["tool_calls"] == 3
    assert "private-boundary" not in str((record, result, budget))
    assert policy.check_model_budget(SPECIALIST, None).turn_complete


def test_tool_budget_rejects_missing_or_stale_context_and_non_json_reads():
    assert tool("delete_note")["status"] == "blocked"
    policy.check_model_budget(ROOT, None)
    stale = SimpleNamespace(invocation_id="different")
    assert tool("list_tasks", context=stale)["status"] == "blocked"
    assert tool("list_tasks", {"status": object()})["status"] == "blocked"
    assert policy.request_budget.get().tool_calls == 0


def test_model_usage_can_stop_tools_before_the_next_model_call():
    policy.check_model_budget(ROOT, None)
    usage(ROOT, total_token_count=100)
    assert tool("create_task")["status"] == "blocked"
    assert policy.request_budget.get().tool_stop == "tokens"


def test_shared_http_tool_budget_has_one_winner_for_the_last_slot():
    app = FastAPI()
    app.middleware("http")(request_observability_middleware)

    @app.get("/")
    async def run():
        # Different invocations inside one HTTP request still share reservations.
        for _ in range(policy.MAX_TOOL_CALLS - 1):
            assert tool("transfer_to_agent") is None

        async def attempt(i):
            await asyncio.sleep(0)
            return tool("create_task", context=SimpleNamespace(invocation_id=str(i))) is None

        admitted = await asyncio.gather(*(attempt(i) for i in range(12)))
        return {"winners": sum(admitted), "calls": policy.request_budget.get().tool_calls}

    with TestClient(app) as client:
        for _ in range(2):
            assert client.get("/").json() == {"winners": 1, "calls": policy.MAX_TOOL_CALLS}


def test_every_agent_budgets_before_any_approval_callback(monkeypatch):
    from productivity_intelligence import tenant_quota
    from productivity_intelligence.booking_api import propose_event

    monkeypatch.setattr(status, "capabilities", status.CapabilityRegistry())
    monkeypatch.setattr(config, "settings", replace(config.settings, app_mode="full"))
    monkeypatch.setattr(tools, "load_toolset", lambda name: [])
    for name in ("analytics_agent", "task_agent", "notes_agent", "calendar_agent"):
        agent = runpy.run_path(f"productivity_intelligence/sub_agents/{name}.py")[name]
        expected = [policy.check_tool_budget, tenant_quota.reserve_tool]
        assert agent.canonical_before_model_callbacks == [
            policy.compact_specialist_history, tenant_quota.reserve_model
        ]
        assert agent.canonical_after_model_callbacks == [
            policy.record_model_usage, tenant_quota.settle_model
        ]
        if name == "calendar_agent":
            expected.append(propose_event)
        if name != "analytics_agent":
            expected.append(action_api.intercept_mutations)
        assert agent.canonical_before_tool_callbacks == expected
        monkeypatch.setitem(
            sys.modules, f"productivity_intelligence.sub_agents.{name}",
            SimpleNamespace(**{name: agent}),
        )
    root = runpy.run_path("productivity_intelligence/agent.py")["root_agent"]
    assert root.canonical_before_tool_callbacks == [
        policy.check_tool_budget, tenant_quota.reserve_tool
    ]
    assert root.canonical_before_model_callbacks == [
        policy.check_model_budget, tenant_quota.reserve_model
    ]
    assert root.canonical_after_model_callbacks == [
        policy.record_model_usage, tenant_quota.settle_model
    ]


def test_real_adk_parallel_reads_stop_later_proposals_and_raw_mutations(monkeypatch):
    actor = RequestIdentity(uuid4(), uuid4(), "subject", "issuer", "member")
    monkeypatch.setattr(
        action_api, "settings", replace(action_api.settings, auth_mode="identity_platform")
    )
    proposal = {
        "approval_id": str(uuid4()), "operation": "delete_task", "ids": [9],
        "status": None, "state": "pending", "expires_at": "2100-01-01T00:00:00Z",
    }
    store = AsyncMock(return_value=proposal)
    monkeypatch.setattr(action_api, "execute", store)
    reads, mutations, attempts = [], [], []

    def list_tasks() -> str:
        """Read tasks."""
        reads.append(1)
        return "ok"

    def delete_task(task_id: int) -> str:
        """Track any raw delete."""
        mutations.append(task_id)
        return "unexpected"

    class FakeModel(BaseLlm):
        async def generate_content_async(self, llm_request, stream=False):
            attempts.append(1)
            assert len(attempts) == 1
            call = types.Part.from_function_call
            parts = [
                call(name="delete_task", args={"task_id": 9}),
                *[call(name="list_tasks", args={}) for _ in range(3)],
                call(name="delete_task", args={"task_id": 10}),
            ]
            yield LlmResponse(content=types.Content(role="model", parts=parts))

    async def run():
        runner = InMemoryRunner(
            app_name="tool_budget",
            agent=LlmAgent(
                name="task_agent", model=FakeModel(model="offline"),
                tools=[list_tasks, delete_task],
                before_model_callback=policy.compact_specialist_history,
                before_tool_callback=[policy.check_tool_budget, action_api.intercept_mutations],
            ),
        )
        try:
            user = str(actor.subject_id)
            session = await runner.session_service.create_session(
                app_name="tool_budget", user_id=user
            )
            events = [
                event async for event in runner.run_async(
                    user_id=user, session_id=session.id,
                    new_message=types.Content(role="user", parts=[types.Part(text="check tasks")]),
                )
            ]
            responses = [
                result.response for event in events for result in event.get_function_responses()
            ]
            assert sum(r.get("status") == "blocked" for r in responses) == 2
            assert any(r.get("status") == "approval_required" for r in responses)
            assert "Request limit reached" in events[-1].content.parts[0].text
        finally:
            await runner.close()

    with identity_scope(actor):
        asyncio.run(run())
    assert not mutations and len(reads) == 2
    store.assert_awaited_once_with("action_propose", {"operation": "delete_task", "ids": [9]})
