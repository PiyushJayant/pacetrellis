"""Structured, privacy-conscious request observability."""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime

from fastapi import Request, Response
from opentelemetry import trace

from productivity_intelligence.config import settings
from productivity_intelligence.context_policy import ModelBudget, request_budget
from productivity_intelligence.runtime_tracing import runtime_span

request_id_context: ContextVar[str] = ContextVar("request_id", default="")


class JsonLogFormatter(logging.Formatter):
    """Emit Cloud Logging-friendly JSON without request bodies or credentials."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "severity": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = request_id_context.get()
        if request_id:
            payload["request_id"] = request_id
        context = trace.get_current_span().get_span_context()
        if context.is_valid:
            payload["trace_id"] = format(context.trace_id, "032x")
            payload["span_id"] = format(context.span_id, "016x")
        for field in (
            "method",
            "path",
            "status",
            "latency_ms",
            "security_event",
            "workflow_operation",
            "dispatch_enqueued",
            "dispatch_duplicates",
            "dispatch_status",
            "agent",
            "context_events_before",
            "context_events_after",
            "prompt_tokens",
            "output_tokens",
            "cached_tokens",
            "model_calls",
            "tool_calls",
            "model_tokens",
            "estimated_cost_usd",
            "budget_limit",
        ):
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def configure_logging() -> None:
    """Configure the root logger once from the environment SOT."""

    root = logging.getLogger()
    root.setLevel(settings.log_level)
    handlers: list[logging.Handler]
    if root.handlers:
        handlers = list(root.handlers)
    else:
        handler: logging.Handler = logging.StreamHandler()
        root.addHandler(handler)
        handlers = [handler]
    formatter: logging.Formatter
    if settings.structured_logging:
        formatter = JsonLogFormatter()
    else:
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s request_id=%(request_id)s %(message)s",
            defaults={"request_id": ""},
        )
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
            route = getattr(request.scope.get("route"), "path", "unmatched")
            span.set_attribute("http.route", route)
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
                    "path": getattr(request.scope.get("route"), "path", "unmatched"),
                    "status": status,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            )
        request_id_context.reset(token)
