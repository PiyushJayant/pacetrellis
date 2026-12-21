"""Privacy-conscious specialist history compaction and model-usage telemetry."""

from __future__ import annotations

import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from google.adk.models.llm_response import LlmResponse
from google.genai import types

from productivity_intelligence.config import settings

LOGGER = logging.getLogger("productivity.model")


@dataclass
class _StreamUsage:
    inputs: int = 0
    outputs: int = 0
    tokens: int = 0
    cost: Decimal = Decimal(0)


@dataclass
class ModelBudget:
    """Request-local counters, never persisted to session state or supplied by a client."""

    started: float
    invocation: str | None = None
    calls: int = 0
    tokens: int = 0
    cost: Decimal = Decimal(0)
    # ADK agents here run sequentially. Keep independent stream counters per agent.
    streams: dict[str, _StreamUsage] = field(default_factory=dict)

    def exhausted(self) -> str | None:
        if self.calls >= settings.agent_max_model_calls:
            return "calls"
        if time.monotonic() - self.started >= settings.agent_max_elapsed_seconds:
            return "elapsed"
        if self.tokens >= settings.agent_max_total_tokens:
            return "tokens"
        if settings.agent_max_cost_usd is not None and self.cost >= settings.agent_max_cost_usd:
            return "cost"
        return None

    def charge(self, agent: str, usage: Any) -> None:
        def count(name: str) -> int:
            return max(0, getattr(usage, name, None) or 0)

        # A final response may repeat a total but omit the stream's breakdown.
        # Cached prompt tokens are already included. Count thoughts as output.
        stream = self.streams[agent]
        inputs = max(
            stream.inputs, count("prompt_token_count") + count("tool_use_prompt_token_count")
        )
        outputs = max(
            stream.outputs, count("candidates_token_count") + count("thoughts_token_count")
        )
        tokens = max(stream.tokens, count("total_token_count"), inputs + outputs)
        cost = Decimal(0)
        input_rate = settings.model_input_usd_per_million
        output_rate = settings.model_output_usd_per_million
        if input_rate is not None and output_rate is not None:
            unclassified = tokens - inputs - outputs
            cost = (
                inputs * input_rate
                + outputs * output_rate
                + unclassified * max(input_rate, output_rate)
            ) / 1_000_000
        self.tokens += tokens - stream.tokens
        self.cost += cost - stream.cost
        self.streams[agent] = _StreamUsage(inputs, outputs, tokens, cost)

    def metrics(self) -> dict[str, object]:
        return {
            "model_calls": self.calls,
            "model_tokens": self.tokens,
            "estimated_cost_usd": (
                float(self.cost) if settings.model_input_usd_per_million is not None else None
            ),
        }


request_budget: ContextVar[ModelBudget | None] = ContextVar("model_budget", default=None)


def check_model_budget(callback_context: Any, llm_request: Any) -> LlmResponse | None:
    """Return a final text response before ADK invokes the model if a limit was reached."""
    del llm_request
    budget = request_budget.get()
    invocation = getattr(callback_context, "invocation_id", None)
    if budget is None or (budget.invocation is not None and budget.invocation != invocation):
        if not invocation:
            return None
        # Standalone ADK runners have no HTTP middleware. Scope those by invocation.
        budget = ModelBudget(time.monotonic(), invocation)
        request_budget.set(budget)
    reason = budget.exhausted()
    if reason:
        LOGGER.warning("model budget exhausted", extra={"budget_limit": reason, **budget.metrics()})
        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text="Request limit reached. Review actions before retrying.")],
            ),
            turn_complete=True,
        )
    budget.calls += 1
    budget.streams[callback_context.agent_name] = _StreamUsage()
    return None


def _part_value(part: Any, snake_name: str, camel_name: str) -> Any:
    return getattr(part, snake_name, None) or getattr(part, camel_name, None)


def _is_safe_user_boundary(content: Any) -> bool:
    if getattr(content, "role", None) != "user":
        return False
    parts = getattr(content, "parts", None) or []
    if any(
        _part_value(part, "function_response", "functionResponse") is not None for part in parts
    ):
        return False
    text = " ".join(str(getattr(part, "text", "") or "").strip() for part in parts).strip()
    lowered = text.lower()
    synthetic_agent_context = text.startswith("[") and any(
        marker in lowered for marker in ("] said:", "] called tool", "] `transfer_to_agent`")
    )
    return bool(text) and not lowered.startswith("for context:") and not synthetic_agent_context


def compact_specialist_history(callback_context: Any, llm_request: Any) -> LlmResponse | None:
    """Bound specialist history while retaining a complete current interaction.

    ADK converts prior transfers and results into synthetic context messages.
    Starting the retained window at a real user message prevents an orphaned
    function result and removes unrelated earlier intents without logging any
    prompt content.
    """

    blocked = check_model_budget(callback_context, llm_request)
    if blocked is not None:
        return blocked
    contents = list(getattr(llm_request, "contents", None) or [])
    maximum = settings.agent_context_max_events
    if len(contents) <= maximum:
        return None

    start = len(contents) - maximum
    while start < len(contents) - 1 and not _is_safe_user_boundary(contents[start]):
        start += 1
    retained = contents[start:]
    llm_request.contents = retained
    LOGGER.info(
        "specialist context compacted",
        extra={
            "context_events_before": len(contents),
            "context_events_after": len(retained),
        },
    )
    return None


def record_model_usage(callback_context: Any, llm_response: Any) -> None:
    """Log token counters and agent name without recording prompt content."""

    usage = getattr(llm_response, "usage_metadata", None)
    if usage is None:
        return
    budget = request_budget.get()
    agent = getattr(callback_context, "agent_name", None)
    if budget is not None and agent in budget.streams:
        budget.charge(agent, usage)
    if getattr(llm_response, "partial", False):
        return
    LOGGER.info(
        "model response completed",
        extra={
            "agent": agent,
            **(budget.metrics() if budget is not None else {}),
            "prompt_tokens": getattr(usage, "prompt_token_count", None),
            "output_tokens": getattr(usage, "candidates_token_count", None),
            "cached_tokens": getattr(usage, "cached_content_token_count", None),
        },
    )
