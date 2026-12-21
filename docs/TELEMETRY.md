# Telemetry privacy

The assistant and dispatch worker install a common
[logging policy](../productivity_intelligence/observability.py) at startup.
JSON and plain text use the same allowlist of event names, operation labels
and bounded numeric fields. Unknown messages become `diagnostic details withheld`.
Unrecognized logger names become `dependency`. The formatters discard
interpolated arguments, raw exception text, stack traces, prompts and
unapproved fields. This covers the root logger, existing independent handlers
such as Uvicorn access logs, and Python's fallback stderr logging handler.

HTTP telemetry uses the matched route template. The response still carries
the original valid correlation header or a generated replacement. To correlate
that value with logs, compute the first 32 lowercase hexadecimal characters of
its SHA-256 digest over UTF-8. Treat even the digest as a correlation identifier.
Never put credentials or personal data in the header.

[Runtime spans](../productivity_intelligence/runtime_tracing.py) use a fixed
set of operation names and suppress exception events and descriptions.
The worker forwards only W3C trace context and the JSON content type.
Startup sets both `ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS` and
`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` to `false`.
The [in-memory exporter tests](../tests/test_runtime_tracing.py) verify the
pinned SDK's tool argument and result handling. [Monitoring tests](../tests/test_runtime_monitoring.py)
check that the emitted budget and dependency events still match selectors.

## Before enabling an exporter

ADK can attach user, session, invocation and event IDs to its own spans
independently of message capture. A third-party exporter, a later logging
handler or platform request logs can also bypass application formatting.
Keep automatic OTLP and provider exports off until an approved synthetic test
checks collector-side filtering, URL and exception removal, label cardinality,
retention and access controls. Review the actual exported events for both
successful and failed requests, including provider sign-in, refresh, chat and
worker delivery. Stop validation if identifiers, credentials, raw prompts,
query text, tool input or output appear. Disable the affected exporter and
review access and retention before resuming.
