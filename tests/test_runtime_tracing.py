"""Verify in-process OpenTelemetry propagation with no exporter or provider calls."""

import json
import logging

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
