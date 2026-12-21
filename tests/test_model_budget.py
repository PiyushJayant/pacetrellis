"""Model guardrails use provider metadata and synthetic agents, never a paid model."""

import asyncio
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

from productivity_intelligence import context_policy as policy
from productivity_intelligence.config import Settings
from productivity_intelligence.observability import request_observability_middleware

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
