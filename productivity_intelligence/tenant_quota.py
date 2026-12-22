"""Private model and tool admission across authenticated assistant replicas."""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4, uuid5

from google.adk.models.llm_response import LlmResponse
from google.genai import types

from productivity_intelligence.config import settings
from productivity_intelligence.context_policy import request_budget
from productivity_intelligence.model_config import apply_request_timeout
from productivity_intelligence.runtime_store import StorageUnavailable, execute

LOGGER = logging.getLogger("productivity.model")


def _stop(reason: str) -> None:
    budget = request_budget.get()
    if budget is not None:
        budget.tool_stop = reason
    LOGGER.warning("Tenant quota stopped request", extra={"budget_limit": reason})


async def _admit(kind: str, key: str, tokens: int) -> bool:
    # A reservation has one opaque server key across transport retries. A
    # duplicate response never authorizes another billable invocation.
    data = {"kind": kind, "key": key, "tokens": tokens}
    try:
        result = await execute("quota_reserve", data)
    except (StorageUnavailable, PermissionError):
        _stop("quota_unavailable")
        return False
    if result.get("admitted") is not True or len(result) != 1:
        _stop("tenant_quota")
        return False
    return True


async def reserve_model(callback_context: Any, llm_request: Any) -> LlmResponse | None:
    """Runs after the synchronous per-turn checks and before provider I/O."""
    budget = request_budget.get()
    shared = settings.auth_mode != "disabled"
    if not shared and not budget:
        return None
    stream = budget.stream(callback_context) if budget else None
    if budget and stream and (
        not shared or await _admit("model", stream.key, settings.agent_max_total_tokens)
    ):
        reason = budget.stop_after_admission()
        remaining = budget.remaining_seconds()
        if reason is None and remaining >= 0.001:
            try:
                apply_request_timeout(llm_request, remaining)
            except (TypeError, ValueError):
                reason = "invalid_model_config"
            else:
                return None
        _stop(reason or "elapsed")
        # The callback is intercepting before provider I/O. Only this known
        # unused hold can safely be settled at zero. Attempts remain charged.
        if shared:
            await _settle(stream, 0, final=True)
    return LlmResponse(
        content=types.Content(role="model", parts=[
            types.Part(text="Tenant allowance unavailable. Review actions before retrying.")
        ]),
        turn_complete=True,
    )


async def reserve_tool(tool: Any, args: dict[str, Any], tool_context: Any) -> dict | None:
    """An admitted attempt consumes one unit even if the next callback intercepts it."""
    if settings.auth_mode == "disabled":
        return None
    budget = request_budget.get()
    if budget is not None:
        call = getattr(tool_context, "function_call_id", None)
        # Re-delivering the same ADK tool call in a turn must not charge twice.
        # Never use the user-provided request or operation header for this.
        key = uuid5(budget.namespace, str(call)) if call else uuid4()
        if await _admit("tool", str(key), 0):
            reason = budget.stop_after_admission()
            if reason is None:
                return None
            _stop(reason)
    return {"status": "blocked", "message": "Tenant allowance unavailable. Tool did not run."}


async def settle_model(callback_context: Any, llm_response: Any) -> None:
    """Record cumulative usage after local accounting, never a sum of stream chunks."""
    if settings.auth_mode == "disabled" or getattr(llm_response, "usage_metadata", None) is None:
        return
    budget = request_budget.get()
    stream = budget.stream(callback_context) if budget else None
    if not stream:
        _stop("quota_unavailable")
        return
    final = not getattr(llm_response, "partial", False)
    # Avoid one database round-trip per streamed token. The full hold still
    # applies until final usage arrives, even on disconnect or cancellation.
    tokens = stream.tokens
    if not tokens or (
        not final and stream.reported and tokens <= settings.agent_max_total_tokens
        and tokens < stream.reported + 1024
    ):
        return
    await _settle(stream, tokens, final=final)


async def _settle(stream: Any, tokens: int, *, final: bool) -> None:
    payload = {"key": stream.key, "tokens": tokens, "final": final}
    for _ in range(2):
        try:
            result = await execute("quota_settle", payload)
            if (
                type(result.get("tokens")) is int and result["tokens"] >= tokens
                and type(result.get("settled")) is bool and (not final or result["settled"])
            ):
                stream.reported = tokens
                return
            break
        except PermissionError:
            break
        except StorageUnavailable:
            continue
    _stop("quota_unavailable")
