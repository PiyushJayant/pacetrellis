"""Verify in-process OpenTelemetry propagation with no exporter or provider calls."""

import json
import logging
from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from productivity_intelligence import runtime_tracing
from productivity_intelligence.observability import JsonLogFormatter


def test_queue_trace_has_no_job_payload_or_error_message(monkeypatch):
    provider = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(runtime_tracing, "_tracer", provider.get_tracer("test"))
    with runtime_tracing.runtime_span("dispatch.enqueue"):
        headers = runtime_tracing.queue_headers()
    assert set(headers) == {"Content-Type", "traceparent"}
    with pytest.raises(ValueError, match="private"):
        with runtime_tracing.runtime_span("dispatch.work", parent=headers["traceparent"]):
            record = logging.LogRecord("test", logging.INFO, "", 0, "worker", (), None)
            payload = json.loads(JsonLogFormatter().format(record))
            raise ValueError("private")
    enqueue, worker = exporter.get_finished_spans()
    assert worker.parent.span_id == enqueue.context.span_id
    assert worker.context.trace_id == enqueue.context.trace_id == int(payload["trace_id"], 16)
    assert worker.context.span_id == int(payload["span_id"], 16)
    assert worker.status.status_code == StatusCode.ERROR
    assert not worker.events and "private" not in worker.to_json()
    provider.shutdown()


def test_unrecognized_dynamic_operation_cannot_become_a_span_name(monkeypatch):
    provider = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(runtime_tracing, "_tracer", provider.get_tracer("test"))
    with runtime_tracing.runtime_span("toolbox.session_private_secret"):
        with runtime_tracing.runtime_span("toolbox.session_page"):
            pass
    known, unknown = exporter.get_finished_spans()
    assert known.name == "toolbox.session_page"
    assert "private" not in unknown.to_json()
    provider.shutdown()


def test_adk_tool_content_is_disabled_even_with_environment_opt_in(monkeypatch):
    from google.adk.telemetry import tracing

    from productivity_intelligence import observability

    monkeypatch.setenv("ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS", "true")
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "true")
    monkeypatch.setattr(logging.getLogger(), "handlers", [logging.NullHandler()])
    observability.configure_logging()
    provider = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer("test").start_as_current_span("tool") as span:
        tool = SimpleNamespace(name="search_notes", description="search", custom_metadata={})
        response = SimpleNamespace(id="call", response={"note": "private-response"})
        event = SimpleNamespace(
            id="event", content=SimpleNamespace(parts=[SimpleNamespace(function_response=response)])
        )
        tracing.trace_tool_call(tool, {"query": "private-query"}, event, span=span)
    (finished,) = exporter.get_finished_spans()
    assert "private-" not in finished.to_json()
    assert not tracing._should_log_prompt_response_content()
    provider.shutdown()
