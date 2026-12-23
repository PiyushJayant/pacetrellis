# ADR 003: Analytics evolution and billing boundary

Status: Accepted

## Decision

Keep bounded live federation as the default analytics backend. Isolate it with a
read pool when deployed. Move to Datastream and native partitioned BigQuery only
after measured hard triggers are sustained. Preserve the Python tool inputs across
backends and declare which metrics each engine can support.

Both engines report a subject's task creation and completion events, note
creation and scheduled events in the configured reporting timezone.
Federated queries can also compute task cohorts. The native export excludes
entity IDs, so no task completion rate can be inferred there. The
[reconciliation gate](../../setup/cdc_reconcile.py) compares only four daily
counts and requires explicit counts-only acceptance before cutover.
See [the architecture](../ARCHITECTURE.md#d-retrieve-evidence-and-report-trends)
and [Phase 4B verification and credential rollover](../PHASE_4B_REPORTING_CDC_LOCK.md).

Every cloud mutation or authenticated cloud validation is placed behind Phase 5
and explicit billing acknowledgement. Recommendations never trigger automatic
infrastructure changes.

## Consequences

The demonstration remains inexpensive and operationally simple. Production
operators gain deterministic pushdown, tenant isolation, immutable migration
history, privacy lifecycle controls, and an offline-tested native cutover contract. Live scale remains unverified.
Running two engines still adds schema, security, DR, and cost-management
responsibilities; the gated change process makes that burden explicit.
