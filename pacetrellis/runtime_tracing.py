"""Correlate runtime work with ADK spans without exporting payloads or exceptions."""

import os
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_tracer = trace.get_tracer("pacetrellis.runtime")
_context = TraceContextTextMapPropagator()

# Keep names finite even if a malformed SDK operation reaches a private adapter.
GOAL_OPERATIONS = frozenset(
    "create get update pause resume cancel complete propose approve claim checkpoint".split()
)
STORAGE_OPERATIONS = frozenset("""
    session_list session_summaries session_create session_page session_append
    session_delete session_get
    artifact_load artifact_save artifact_delete artifact_keys artifact_versions
    create_task create_note create_batch action_propose action_list action_approve action_decline
    quota_reserve quota_settle console_overview console_tasks console_goal_tasks
    console_note_get context_search
    memory_search memory_save memory_export memory_delete learning_inputs
    learning_booking_legacy learning_booking_resolve learning_booking_list
    learning_booking_propose learning_booking_approve learning_booking_decline
    workflow_start workflow_get workflow_claim workflow_finish workflow_retry
    review_start review_get review_claim review_tasks review_calendar review_finish review_cancel
    watch_put watch_delete watch_list watch_inbox skill_launch
""".split())
_SPAN_NAMES = {
    "pacetrellis.request", "dispatch.enqueue", "dispatch.work",
    "toolbox.dispatch.scan", "toolbox.dispatch.work",
    *("toolbox." + op for op in STORAGE_OPERATIONS),
    *("toolbox.goal." + op for op in GOAL_OPERATIONS),
}


def disable_content_capture() -> None:
    """ADK 1.40 captures model and tool payloads by default. Close both paths."""
    os.environ["ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS"] = "false"
    os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "false"


@contextmanager
def runtime_span(name: str, *, parent: str | None = None):
    """Use constant operation names. Only an authenticated worker can supply a parent."""
    context = _context.extract({"traceparent": parent}) if parent else None
    with _tracer.start_as_current_span(
        name if name in _SPAN_NAMES else "pacetrellis.operation",
        context=context, record_exception=False, set_status_on_exception=False,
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
