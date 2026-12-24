import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import _api_client, types

from productivity_intelligence import model_config
from productivity_intelligence.model_config import (
    apply_request_timeout,
    gemini_generate_content_config,
)


@pytest.mark.parametrize("role", ["router", "specialist", "analytics"])
def test_only_one_http_attempt_per_admission(role):
    assert gemini_generate_content_config(role).http_options.retry_options.attempts == 1


def test_request_timeout_is_independent_and_preserves_agent_options():
    shared = gemini_generate_content_config("analytics")
    shared.http_options.headers = {"x-label": "original"}
    shared.http_options.retry_options.attempts = 5
    first = LlmRequest(config=shared)
    second = LlmRequest(config=shared)
    apply_request_timeout(first, 1.2349)
    apply_request_timeout(second, 30)

    assert first.config.http_options.timeout == 1234
    assert second.config.http_options.timeout == 30000
    assert first.config.http_options.retry_options.attempts == 1
    assert shared.http_options.retry_options.attempts == 5
    assert shared.http_options.timeout is None
    assert first.config.max_output_tokens == shared.max_output_tokens
    assert first.config.thinking_config == shared.thinking_config
    assert first.config.thinking_config is not shared.thinking_config
    first.config.http_options.headers["x-label"] = "changed"
    assert second.config.http_options.headers == shared.http_options.headers == {
        "x-label": "original"
    }


@pytest.mark.parametrize(("prior", "expected"), [(None, 1250), (0, 1250), (8000, 1250), (20, 20)])
def test_timeout_cannot_widen_a_stricter_limit(prior, expected):
    request = LlmRequest()
    if prior is not None:
        request.config.http_options = types.HttpOptions(timeout=prior)
    apply_request_timeout(request, 1.25)
    assert request.config.http_options.timeout == expected
    assert request.config.http_options.retry_options.attempts == 1


@pytest.mark.parametrize("remaining", [0.00099, 0, -2, float("nan"), float("inf")])
def test_unusable_budget_fails_before_replacing_configuration(remaining):
    request = LlmRequest()
    original = request.config
    with pytest.raises(ValueError, match="remaining"):
        apply_request_timeout(request, remaining)
    assert request.config is original and original.http_options is None


def test_only_absent_configuration_is_skipped():
    apply_request_timeout(None, 1)
    apply_request_timeout(SimpleNamespace(), 1)
    request = SimpleNamespace(config={})
    apply_request_timeout(request, 0.001)
    assert isinstance(request.config, types.GenerateContentConfig)
    assert request.config.http_options.timeout == 1
    with pytest.raises(ValueError):
        apply_request_timeout(SimpleNamespace(config="invalid"), 5)


def test_installed_sdk_honors_request_timeout_and_does_not_retry_a_read_timeout():
    # Exercise the SDK retry loop with an in-memory transport and no credentials.
    request = LlmRequest()
    apply_request_timeout(request, 2.5)
    options = request.config.http_options
    assert _api_client.get_timeout_in_seconds(options.timeout) == 2.5
    once = AsyncMock(side_effect=httpx.ReadTimeout("response unavailable"))
    client = SimpleNamespace(_async_request_once=once)
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(_api_client.BaseApiClient._async_request(client, object(), options))
    once.assert_awaited_once()


def test_each_agent_gets_an_independent_request_config():
    first = gemini_generate_content_config()
    second = gemini_generate_content_config()

    assert first is not second
    assert first.http_options is not second.http_options
    assert first.http_options.retry_options is not second.http_options.retry_options


@pytest.mark.parametrize(("role", "limit", "level"), [
    ("router", 512, "MINIMAL"), ("specialist", 768, "MINIMAL"), ("analytics", 1024, "LOW"),
])
def test_flash_lite_generation_uses_only_supported_parameters(role, limit, level):
    assert model_config.settings.model == "gemini-3.5-flash-lite"
    config = gemini_generate_content_config(role)
    payload = config.model_dump(exclude_none=True, mode="json")
    assert payload["max_output_tokens"] == limit
    assert payload["thinking_config"] == {"thinking_level": level, "include_thoughts": False}
    assert "temperature" not in payload


@pytest.mark.parametrize("model", ["gemini-3.1-flash-lite", "custom-model"])
def test_other_model_overrides_keep_supported_controls(model, monkeypatch):
    monkeypatch.setattr(
        model_config, "settings", replace(model_config.settings, model=model, model_temperature=0.2)
    )
    config = gemini_generate_content_config("analytics")
    assert config.temperature == 0.2
    if model == "custom-model":
        assert config.thinking_config.thinking_level is None
        assert config.thinking_config.thinking_budget == 256
    else:
        assert config.thinking_config.thinking_level == types.ThinkingLevel.LOW
        assert config.thinking_config.thinking_budget is None
