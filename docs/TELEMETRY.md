# Telemetry privacy

**Phase 11 is locked.** Keep GCP services suspended and external exporters disabled. Live actions require separate independent approval. Use only synthetic signals for the [offline monitoring review](PHASE_9_MONITORING_EVIDENCE.md).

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

## Monitoring drift checks

[The desired resource definitions](../setup/monitoring_spec.py) drive both guarded provisioning and validation. Review the monitoring plan before any approved changes. Set the assistant and Toolbox service names, region, primary and analytics instances. Use full project-scoped notification channel names. The production cost profile requires `MONITORING_REQUIRE_NOTIFICATION_CHANNELS=true` and a nonempty `MONITORING_NOTIFICATION_CHANNELS` setting. When dispatch is enabled, set `WORKER_SERVICE_NAME` and `DISPATCH_QUEUE` for the worker metrics and dashboard. Keep dispatch disabled and triggers paused while suspended. Preserve the resource identifiers for any deployed worker, queue and scanner so [shutdown verification](SHUTDOWN.md) includes them.

To validate synthetic inventory offline, run `python -m setup.observability_contract --inventory FILE` in a synthetic environment. Use an enabled synthetic monitoring contract. An empty policy set fails validation. Supply `MONITORING_ASSISTANT_HOST` for synthetic uptime checks. Keep real uptime checks off. The input is an object with six arrays of provider-shaped records named `policies`, `metrics`, `uptime`, `exclusions`, `channels` and `dashboards`. Use [the drift fixtures](../tests/test_inventory_drift.py) as examples. Name-only exports are insufficient. Failure codes use a control group, its zero-based position in the desired list and the failure reason. They omit provider payloads and channel destinations.

A live `monitoring-validate` action requires separate [operator authorization](PHASE_5_AUTH_CONTROLS.md#operation-records) in Phase 11. A change requires its own `monitoring-apply` approval. Check filter scope, metric descriptors, enabled alert policies, trigger, alignment, threshold, duration, uptime endpoint and active channel references. Resolve ambiguous matches and drift before repeating an apply. After configuration passes, independently test delivery, acknowledgements and recovery on each required channel with authorization. Inventory validation cannot prove delivery.
