"""Shared Gemini request configuration for every ADK agent."""

import math
from typing import Any

from google.genai import types

from productivity_intelligence.config import settings


def apply_request_timeout(llm_request: Any, remaining_seconds: float) -> None:
    """Limit one admitted request without changing the agent's shared configuration."""
    config = getattr(llm_request, "config", None)
    if config is None:
        return  # Synthetic callbacks can omit the ADK request.

    # GenAI treats a zero timeout as unlimited. Round down and refuse a request
    # when the remaining turn budget cannot cover one whole millisecond.
    milliseconds = remaining_seconds * 1000
    if not math.isfinite(milliseconds) or milliseconds < 1:
        raise ValueError("Insufficient model request time remaining")

    private = types.GenerateContentConfig.model_validate(config).model_copy(deep=True)
    options = private.http_options or types.HttpOptions()
    timeout = int(milliseconds)
    if options.timeout is not None and options.timeout > 0:
        timeout = min(timeout, options.timeout)
    options.timeout = timeout
    # GenAI counts the initial attempt. A retry requires a new quota admission.
    options.retry_options = types.HttpRetryOptions(attempts=1)
    private.http_options = options
    llm_request.config = private


def gemini_generate_content_config(agent_kind: str = "specialist") -> types.GenerateContentConfig:
    """Return cost-bounded generation and retry settings for an agent role."""

    budgets = {
        "router": (
            settings.router_max_output_tokens,
            settings.router_thinking_budget,
        ),
        "specialist": (
            settings.specialist_max_output_tokens,
            settings.specialist_thinking_budget,
        ),
        "analytics": (
            settings.analytics_max_output_tokens,
            settings.analytics_thinking_budget,
        ),
    }
    if agent_kind not in budgets:
        raise ValueError(f"Unknown agent kind: {agent_kind}")
    max_output_tokens, thinking_budget = budgets[agent_kind]

    # Gemini 3 Flash-Lite uses levels. Never send both thinking parameters.
    if settings.model in {"gemini-3.1-flash-lite", "gemini-3.5-flash-lite"}:
        level = types.ThinkingLevel.LOW if thinking_budget else types.ThinkingLevel.MINIMAL
        thinking = types.ThinkingConfig(include_thoughts=False, thinking_level=level)
    else:
        thinking = types.ThinkingConfig(include_thoughts=False, thinking_budget=thinking_budget)

    return types.GenerateContentConfig(
        temperature=(
            None if settings.model == "gemini-3.5-flash-lite" else settings.model_temperature
        ),
        max_output_tokens=max_output_tokens,
        thinking_config=thinking,
        http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
    )
