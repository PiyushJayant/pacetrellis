"""Correlate runtime work with ADK spans without exporting payloads or exceptions."""

from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_tracer = trace.get_tracer("productivity.runtime")
_context = TraceContextTextMapPropagator()


@contextmanager
def runtime_span(name: str, *, parent: str | None = None):
    """Use constant operation names. Only an authenticated worker can supply a parent."""
    context = _context.extract({"traceparent": parent}) if parent else None
    with _tracer.start_as_current_span(
        name, context=context, record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield span
        except Exception:
            span.set_status(trace.StatusCode.ERROR)
            raise


def queue_headers() -> dict[str, str]:
    carrier: dict[str, str] = {}
    _context.inject(carrier)
    headers = {"Content-Type": "application/json"}
    if "traceparent" in carrier:
        headers["traceparent"] = carrier["traceparent"]
    return headers
