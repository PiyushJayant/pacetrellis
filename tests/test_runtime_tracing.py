"""Verify in-process OpenTelemetry propagation with no exporter or provider calls."""

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from productivity_intelligence import runtime_store, runtime_tracing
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


@pytest.mark.parametrize("operation", ["session_summaries", "session_list"])
def test_storage_operation_matches_its_trace_and_log(operation, monkeypatch, caplog):
    provider = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(runtime_tracing, "_tracer", provider.get_tracer("test"))
    caplog.set_level(logging.INFO, logger=runtime_store.__name__)

    def invoke(tool, op, payload):
        assert (tool, op, payload) == ("runtime_command", operation, {})
        return {"sessions": []}

    monkeypatch.setattr(runtime_store, "_invoke", invoke)
    try:
        assert asyncio.run(runtime_store.execute(operation, {})) == {"sessions": []}
        (span,) = exporter.get_finished_spans()
        assert span.name == "toolbox." + operation
        record, = (r for r in caplog.records if r.name == runtime_store.__name__)
        assert json.loads(JsonLogFormatter().format(record))["workflow_operation"] == operation
    finally:
        provider.shutdown()


@pytest.mark.parametrize("backend", ["native", "federated", "private", "NATIVE", ["native"]])
def test_analytics_backend_is_allowlisted(backend):
    record = logging.makeLogRecord({"analytics_backend": backend, "name": "test"})
    payload = json.loads(JsonLogFormatter().format(record))
    if backend in ("native", "federated"):
        assert payload["analytics_backend"] == backend
    else:
        assert "analytics_backend" not in payload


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
        tool = SimpleNamespace(
            name="search_notes_semantic", description="search", custom_metadata={}
        )
        response = SimpleNamespace(id="call", response={"note": "private-response"})
        event = SimpleNamespace(
            id="event", content=SimpleNamespace(parts=[SimpleNamespace(function_response=response)])
        )
        tracing.trace_tool_call(tool, {"query": "private-query"}, event, span=span)
    (finished,) = exporter.get_finished_spans()
    assert "private-" not in finished.to_json()
    assert not tracing._should_log_prompt_response_content()
    provider.shutdown()
