"""Structured, privacy-conscious request observability."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime

from fastapi import Request, Response
from opentelemetry import trace

from productivity_intelligence.config import settings
from productivity_intelligence.context_policy import ModelBudget, request_budget
from productivity_intelligence.runtime_tracing import (
    GOAL_OPERATIONS,
    STORAGE_OPERATIONS,
    disable_content_capture,
    runtime_span,
)

request_id_context: ContextVar[str] = ContextVar("request_id", default="")

# Both output formats use the same finite event vocabulary. Never call
# getMessage() on unknown records. HTTP and SDK arguments routinely contain
# complete URLs, identifiers, credential exchanges or tool payloads.
_EVENTS = {
    "Starting Productivity Intelligence Platform...", "ADK FastAPI app created successfully",
    "request completed", "Failed to close a Toolbox client cleanly",
    "Bounded productivity analytics query failed", "Private storage operation",
    "Rejected invalid Identity Platform token", "Rejected inactive tenant membership",
    "Membership verification dependency unavailable", "specialist context compacted",
    "model response completed", "tool budget exhausted", "model budget exhausted",
    "Tenant quota stopped request", "Dispatch scan interrupted", "Dispatch scan complete",
    "Dispatch interrupted", "Dispatch result",
}
_TEMPLATES = {
    "Cannot load Toolbox toolset %s (%s)": "Cannot load Toolbox toolset",
    "Task goal command %s": "Task goal command",
}
_LOGGERS = {
    "main", "__main__", "productivity.model", "productivity.request",
    "productivity_intelligence.dispatch", "productivity_intelligence.tools",
    "productivity_intelligence.task_goals", "productivity_intelligence.analytics_tools",
    "productivity_intelligence.runtime_store", "productivity_intelligence.identity",
    "uvicorn.access", "uvicorn.error", "google.adk", "google.genai", "toolbox_core",
    "httpx", "httpcore", "urllib3", "uvicorn",
}
_DISPATCH = {"completed", "duplicate", "stale", "failed", "denied", "retry"}
_LABELS = {
    "method": {"GET", "POST", "PATCH", "PUT", "DELETE", "HEAD", "OPTIONS"},
    "security_event": {"authentication_failed", "membership_denied",
                       "membership_verification_failed"},
    "budget_limit": {"calls", "elapsed", "tokens", "cost", "tool_calls", "invalid_read",
                     "repeated_read", "tenant_quota", "quota_unavailable"},
    "dispatch_status": _DISPATCH,
    "analytics_backend": {"federated", "native"},
    "workflow_operation": GOAL_OPERATIONS | STORAGE_OPERATIONS | {
        "scan", "scan.retry", *("work." + status for status in _DISPATCH)
    },
    "agent": {"productivity_orchestrator", "task_agent", "notes_agent", "calendar_agent",
              "analytics_agent"},
}
_COUNTERS = (
    "status", "latency_ms", "dispatch_enqueued", "dispatch_duplicates",
    "context_events_before", "context_events_after", "prompt_tokens", "output_tokens",
    "cached_tokens", "model_calls", "tool_calls", "model_tokens", "estimated_cost_usd",
)


class _RouteTemplate(str):
    """Only router-supplied templates may contain dynamic route segments."""


def _route(request: Request) -> _RouteTemplate:
    return _RouteTemplate(getattr(request.scope.get("route"), "path", "unmatched"))


def _safe_fields(record: logging.LogRecord) -> dict[str, object]:
    msg = record.msg if type(record.msg) is str else ""
    logger = record.name if record.name in _LOGGERS else "dependency"
    fields: dict[str, object] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "severity": logging.getLevelName(record.levelno),
        "logger": logger,
        "message": msg if msg in _EVENTS else _TEMPLATES.get(msg, "diagnostic details withheld"),
    }
    request_id = request_id_context.get()
    if request_id:
        # A syntactically valid caller correlation header may itself be a secret.
        fields["request_id"] = hashlib.sha256(request_id.encode()).hexdigest()[:32]
    context = trace.get_current_span().get_span_context()
    if context.is_valid:
        fields["trace_id"] = format(context.trace_id, "032x")
        fields["span_id"] = format(context.span_id, "016x")
    path = getattr(record, "path", None)
    if isinstance(path, _RouteTemplate) or (
        type(path) is str and path in {"/run", "/run_sse", "/healthz", "/readyz", "unmatched"}
    ):
        fields["path"] = path
    for field, allowed in _LABELS.items():
        value = getattr(record, field, None)
        if type(value) is str and value in allowed:
            fields[field] = value
    for field in _COUNTERS:
        value = getattr(record, field, None)
        if type(value) is not int and type(value) is not float:
            continue
        if 0 <= value <= 2**63 - 1 and math.isfinite(value):
            fields[field] = value
    if record.exc_info and record.exc_info[0]:
        # Only coarse, known classes. Exception text, stack and local values stay private.
        exc = record.exc_info[0]
        fields["exception_type"] = next(
            (cls.__name__ for cls in (TimeoutError, ConnectionError, ValueError, PermissionError)
             if issubclass(exc, cls)), "Exception",
        )
    return fields


class JsonLogFormatter(logging.Formatter):
    """Emit Cloud Logging-friendly JSON without request bodies or credentials."""

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(_safe_fields(record), separators=(",", ":"), ensure_ascii=False)


class TextLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return " ".join(f"{key}={value}" for key, value in _safe_fields(record).items())


def configure_logging() -> None:
    """Configure the root logger once from the environment SOT."""

    disable_content_capture()
    root = logging.getLogger()
    root.setLevel(settings.log_level)
    handlers: list[logging.Handler]
    if root.handlers:
        handlers = list(root.handlers)
    else:
        handler: logging.Handler = logging.StreamHandler()
        root.addHandler(handler)
        handlers = [handler]
    # Uvicorn and some SDKs install non-propagating handlers before application
    # startup. Updating only root would leave access URLs and tracebacks exposed.
    for logger in logging.Logger.manager.loggerDict.copy().values():
        if isinstance(logger, logging.Logger):
            handlers.extend(logger.handlers)
    # Some Google SDKs disable propagation on a parent with no handlers.
    # Python then sends warnings and exceptions straight to fallback stderr.
    if logging.lastResort is not None:
        handlers.append(logging.lastResort)
    formatter = JsonLogFormatter() if settings.structured_logging else TextLogFormatter()
    for handler in handlers:
        handler.setFormatter(formatter)


async def request_observability_middleware(request: Request, call_next) -> Response:
    """Attach a correlation ID and record method/path/status/latency only."""

    incoming = request.headers.get(settings.request_id_header, "").strip()
    request_id = incoming if re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", incoming) else uuid.uuid4().hex
    token = request_id_context.set(request_id)
    budget_token = request_budget.set(ModelBudget(time.monotonic()))
    started = time.perf_counter()
    status = 500
    try:
        with runtime_span("productivity.request") as span:
            response = await call_next(request)
            span.set_attribute("http.response.status_code", response.status_code)
            span.set_attribute("http.route", str(_route(request)))
        status = response.status_code
        response.headers[settings.request_id_header] = request_id
        return response
    finally:
        request_budget.reset(budget_token)
        if settings.enable_request_logging:
            logging.getLogger("productivity.request").info(
                "request completed",
                extra={
                    "method": request.method,
                    # Never emit actual subject, goal or session identifiers.
                    "path": _route(request),
                    "status": status,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            )
        request_id_context.reset(token)
