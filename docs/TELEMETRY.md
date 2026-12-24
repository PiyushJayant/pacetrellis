# Telemetry privacy

Keep external exporters disabled under the [release hold](RELEASE_READINESS.md). Use only synthetic signals for the [offline monitoring review](MONITORING_AND_LOAD_VALIDATION.md).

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
pinned SDK's tool argument and result handling. [Monitoring tests](../tests/test_monitoring_render.py)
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

To validate synthetic inventory offline, run `python -m setup.monitoring_contract --inventory FILE` in a synthetic environment. Use an enabled synthetic monitoring contract. An empty policy set fails validation. Supply `MONITORING_ASSISTANT_HOST` for synthetic uptime checks. Keep real uptime checks off. The input is an object with six arrays of provider-shaped records named `policies`, `metrics`, `uptime`, `exclusions`, `channels` and `dashboards`. Use [the drift fixtures](../tests/test_monitoring_inventory.py) as examples. Name-only exports are insufficient. Failure codes use a control group, its zero-based position in the desired list and the failure reason. They omit provider payloads and channel destinations.

A live `monitoring-validate` action requires separate [operator authorization](CLOUD_AUTHORIZATION.md#operation-records). With `ENABLE_MONITORING=false`, validation fails without fetching the deployed inventory. A change requires its own `monitoring-apply` approval. Check filter scope, metric descriptors, enabled alert policies, trigger, alignment, threshold, duration, uptime endpoint and active channel references.

If an alert conflicts with `Productivity Intelligence analytics instance CPU`, stop before applying changes or [tearing down resources](TEARDOWN_INVENTORY.md#failure-and-readback). Review policy IDs, ownership and the monitored instance with the operator. Resolve conflicts under separate approval. After validation passes, independently test delivery, acknowledgements and recovery on each required channel with authorization.

## Goal and dispatch measurements

The [aggregate snapshot](../setup/runtime_metrics.sql) reports
`goal_approvals_24h` and `p95_goal_approval_seconds_24h` for goal decisions
matched to their proposals. Booking and action approvals are separate.
The pending age is a nonnegative whole number of seconds and is zero for
an empty queue. The collector and the top-level result use the same value.
The chat session reader uses `session_summaries`. Keep the distinct
`session_list` label for callers of the older SQL operation.
