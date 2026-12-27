"""Request-scoped model and tool budgets, history compaction and usage telemetry."""

from __future__ import annotations

import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from google.adk.models.llm_response import LlmResponse
from google.genai import types

from pacetrellis.config import settings
from pacetrellis.guardrails import read_fingerprint

LOGGER = logging.getLogger("pacetrellis.model")
MAX_TOOL_CALLS = 24
MAX_IDENTICAL_READS = 2


@dataclass
class _StreamUsage:
    inputs: int = 0
    outputs: int = 0
    tokens: int = 0
    cost: Decimal = Decimal(0)
    key: str = field(default_factory=lambda: str(uuid4()), repr=False)
    reported: int = 0
    # Keep the event alive for this request so Python cannot reuse its id.
    actions: Any = field(default=None, repr=False)


def _stream_id(context: Any) -> int | str:
    # ADK constructs fresh callback contexts around the same response event.
    # A late update from one call must not settle a later call by the same agent.
    actions = getattr(context, "actions", None)
    return id(actions) if actions is not None else context.agent_name


@dataclass
class ModelBudget:
    """Request-local counters, never persisted to session state or supplied by a client."""

    started: float
    invocation: str | None = None
    calls: int = 0
    tool_calls: int = 0
    reads: dict[bytes, int] = field(default_factory=dict, repr=False)
    tool_stop: str | None = None
    tokens: int = 0
    cost: Decimal = Decimal(0)
    streams: dict[int | str, _StreamUsage] = field(default_factory=dict, repr=False)
    namespace: UUID = field(default_factory=uuid4, repr=False)

    def stream(self, context: Any) -> _StreamUsage | None:
        return self.streams.get(_stream_id(context))

    def exhausted(self, *, for_tool: bool = False) -> str | None:
        if self.tool_stop:
            return self.tool_stop
        # The final allowed model call may issue tools. At the tool cap a
        # model can still summarize results unless it attempts another tool.
        if for_tool and self.tool_calls >= MAX_TOOL_CALLS:
            return "tool_calls"
        if not for_tool and self.calls >= settings.agent_max_model_calls:
            return "calls"
        return self.stop_after_admission()

    def remaining_seconds(self) -> float:
        return settings.agent_max_elapsed_seconds - (time.monotonic() - self.started)

    def stop_after_admission(self) -> str | None:
        """Recheck mutable limits without charging another call or rejecting the last unit."""
        if self.tool_stop:
            return self.tool_stop
        if self.remaining_seconds() < 0.001:
            return "elapsed"
        if self.tokens >= settings.agent_max_total_tokens:
            return "tokens"
        if settings.agent_max_cost_usd is not None and self.cost >= settings.agent_max_cost_usd:
            return "cost"
        return None

    def reserve_tool(self, name: str, args: dict[str, Any]) -> str | None:
        """Reserve before any I/O. ADK's parallel tasks share this request object.

        No await separates the checks and increments on the request event loop.
        A failed or intercepted tool still consumes its reservation.
        """
        reason = self.exhausted(for_tool=True)
        if reason:
            return reason
        try:
            key = read_fingerprint(name, args)
        except (TypeError, ValueError, RecursionError):
            return "invalid_read"
        if key is not None:
            count = self.reads.get(key, 0)
            if count >= MAX_IDENTICAL_READS:
                return "repeated_read"
            self.reads[key] = count + 1
        self.tool_calls += 1
        return None

    def charge(self, stream: _StreamUsage, usage: Any) -> None:
        def count(name: str) -> int:
            return max(0, getattr(usage, name, None) or 0)

        # A final response may repeat a total but omit the stream's breakdown.
        # Cached prompt tokens are already included. Count thoughts as output.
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
        stream.inputs, stream.outputs, stream.tokens, stream.cost = inputs, outputs, tokens, cost

    def metrics(self) -> dict[str, object]:
        return {
            "model_calls": self.calls,
            "tool_calls": self.tool_calls,
            "model_tokens": self.tokens,
            "estimated_cost_usd": (
                float(self.cost) if settings.model_input_usd_per_million is not None else None
            ),
        }


request_budget: ContextVar[ModelBudget | None] = ContextVar("model_budget", default=None)


def check_tool_budget(tool: Any, args: dict[str, Any], tool_context: Any) -> dict | None:
    """Run first in ADK's before-tool chain, ahead of any mutation proposal."""
    budget = request_budget.get()
    invocation = getattr(tool_context, "invocation_id", None)
    if budget is None or (budget.invocation is not None and budget.invocation != invocation):
        # Never mint a fresh budget inside a parallel tool task.
        return {"status": "blocked", "message": "No active request budget."}
    reason = budget.reserve_tool(tool.name, args)
    if not reason:
        return None
    if not budget.tool_stop:
        budget.tool_stop = reason
        LOGGER.warning("tool budget exhausted", extra={"budget_limit": reason, **budget.metrics()})
    return {"status": "blocked", "message": "Request limit reached. This tool did not run."}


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
    budget.streams[_stream_id(callback_context)] = _StreamUsage(
        actions=getattr(callback_context, "actions", None)
    )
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

    contents = list(getattr(llm_request, "contents", None) or [])
    maximum = settings.agent_context_max_events
    if len(contents) > maximum:
        start = len(contents) - maximum
        while start < len(contents) and not _is_safe_user_boundary(contents[start]):
            start += 1
        if start == len(contents):
            llm_request.contents = []
            return LlmResponse(
                content=types.Content(role="model", parts=[
                    types.Part(text="Context limit reached. Please restate the current request.")
                ]),
                turn_complete=True,
            )
        retained = contents[start:]
        llm_request.contents = retained
        LOGGER.info(
            "specialist context compacted",
            extra={
                "context_events_before": len(contents),
                "context_events_after": len(retained),
            },
        )
    blocked = check_model_budget(callback_context, llm_request)
    if blocked is not None:
        return blocked
    return None


def record_model_usage(callback_context: Any, llm_response: Any) -> None:
    """Log token counters and agent name without recording prompt content."""

    usage = getattr(llm_response, "usage_metadata", None)
    if usage is None:
        return
    budget = request_budget.get()
    agent = getattr(callback_context, "agent_name", None)
    if budget is not None and agent and (stream := budget.stream(callback_context)):
        budget.charge(stream, usage)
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
