# Monitoring and load validation

**[Live measurements are on hold](RELEASE_READINESS.md).** Use synthetic data, fake transports and local files for [offline validation](RELEASE_ACCEPTANCE.md#local-acceptance-sequence).

## Signals and alerts

Follow the [telemetry policy](TELEMETRY.md) before enabling an exporter or changing monitoring. Protect both bearer credentials from child processes and logs. Never include response bodies, raw queries, user identifiers or secrets in a measurement worksheet.

| Signal area | Signals to inspect | Independent check during authorized live validation |
|---|---|---|
| Readiness & startup | `productivity_startup_failures` (`STARTUP TCP probe failed`) across assistant, Toolbox, and optional worker ([monitoring_spec.py](../setup/monitoring_spec.py)). | Verify alert delivery, acknowledgement and recovery. |
| Latency & 5xx | `p95 latency` (`run.googleapis.com/request_latencies`) and `5xx rate` (`run.googleapis.com/request_count`, `5xx`). | Verify scope and distribution alignment. |
| Authorization | `productivity_toolbox_authorization_failures` (Toolbox `401`/`403`). | Trigger controlled denials in both directions. |
| Query & MCP failures | `productivity_bigquery_errors` and `productivity_mcp_failures` checked against emitted log formats ([test_monitoring_render.py](../tests/test_monitoring_render.py)). | Verify log ingestion and alert routing. |
| Database saturation | `AlloyDB connections` (`total_connections`) and `analytics instance CPU` (`maximum_utilization`). | Check both instance identities and measurement units. The analytics target is the read pool when enabled and the primary instance otherwise. |
| Worker & dispatch | Alert on sustained positive queue depth and excessive delivery delay. A read-only [SQL snapshot](../setup/runtime_metrics.sql) measures queue age and expired goal/workflow leases. | Use `python -m setup.monitoring_render --service NAME --queue QUEUE --region REGION --backlog-snapshot FILE` on the numeric dispatch backlog column. A separately approved global-resource log ingestion path is required for snapshot alerts. The formatter does not upload. |
| Quota stops & privacy jobs | Policies select structured tenant quota, unavailable quota and model budget denials, plus failed Cloud Run privacy job executions. | Verify delivery and recovery separately. |
| Redaction & exporters | Allowlisted JSON/text log fields, hashed `request_id`, constant span names, ADK/GenAI content capture disabled ([test_runtime_tracing.py](../tests/test_runtime_tracing.py), [test_observability.py](../tests/test_observability.py)). | External OTLP and provider exporters remain off pending collector-side verification during authorized live validation. |

## Evidence boundaries

- With [automatic suspension](SHUTDOWN.md#before-the-window), `full` can reuse an existing approved hosted check. Keep hosted uptime disabled for a fresh deployment. Creating a check requires a separate authorized operation or a deployment without automatic suspension.
- Hosted uptime checks use `/health`. The deployment probe tries `/healthz` and falls back to `/health` on HTTP 404. Both report process liveness. Check `/readyz` and the expected agent set separately. Registration alone supplies no evidence of a working user journey.
- A [smoke run](../setup/smoke_test.py) can write synthetic data. Verify Toolbox authorization, synthetic ledger exclusion, optional chat and cleanup receipts. A passing smoke check cannot establish throughput or recovery.
- [Candidate probes](#candidate-probes) exercise five bounded reads. Only the production report can enter the [stage bundle](ROLLOUT.md#review-the-next-stage). The gate also needs an independent restore, measured load, cleanup receipt and approved state records.
- The [load runner](../setup/load_test.py) checks reporting output for one isolated owner. A count match cannot establish physical ledger size, index choice, bytes scanned or seven sustained days of CDC evidence. Preserve base-table and query-job readback separately.

## Independent owner inventory and promotion checks

1. Obtain separate approval for the project, region, release, reporting timezone, inclusive date range, fixture size, owner, spend cap and cleanup. Bind `RELEASE_SHA` or the protected `GITHUB_SHA`. Use three distinct nonzero canonical UUIDs for run, tenant and subject. Exclude demo and bootstrap identities. Keep raw identifiers in restricted inputs and the cleanup ledger.
2. Generate the [fixture plan](../setup/load_inventory.py) with `fixture_plan(run, tenant, subject, start, end, size)`. This function makes no inserts. An independent fixture operator verifies zero rows before seeding. Only isolated load rows eligible for personal reporting may use `is_synthetic=false`. Preserve `is_synthetic=true` on smoke rows.
3. Independently read the four base counts. Each of `tasks_created`, `tasks_completed`, `notes_created` and `events_scheduled` must equal exactly one quarter of the fixture size. Status cohorts overlap and are excluded. Matching the total with a different mix fails.
4. Provide an absolute, canonical, regular file outside the checkout at `LOAD_INVENTORY_PATH`. Pin the exact file bytes with `LOAD_INVENTORY_SHA256` through the [independent operation record](CLOUD_AUTHORIZATION.md#operation-records) for both `load` and `runtime-promote`. Use at most 64 KiB of UTF-8 JSON, unique keys, finite numbers and timezone-aware timestamps.

| Inventory field | Required value |
|---|---|
| `schema_version`, `evidence_type`, `generated_at` | Integer `1`, `base_table_inventory` and a time no more than one hour before the measurement. |
| `project`, `region`, `release_sha`, `timezone` | Exact reviewed target and reporting settings. |
| `isolated_owner`, `before_rows` | Boolean `true` and integer `0`. |
| `plan`, `seed_sha256` | The plan object and SHA-256 over its compact, key-sorted JSON bytes. |
| `observed` | Independently measured counts matching `plan.expected` in every category. |

## Load profiles and cleanup

For a saved report, supply a new JSON file outside the checkout using
`--evidence` or `LOAD_TEST_EVIDENCE_PATH`. Keep it separate from the approved
inventory. The runner reserves a private file before submitting any query,
rejects existing files and redirected parents, and verifies the original
handle before reporting success. Treat an empty or partial file as a failed
run. If no path is supplied, the report goes to standard output.

The default diagnostic uses 20 samples, concurrency 5, a 90-day window, a 60-second timeout and a 1 GiB query ceiling. It cannot qualify for promotion. Even diagnostic provider queries require approval. The contract permits 1–730 days, a 1–300 second timeout and at most 10 GiB billed per query. Apply any tighter retention, byte, latency and spending limits.

Approve the 1,000,000 and 10,000,000 event profiles separately. Each qualifying run must last at least 30 seconds, reach peak concurrency of at least five and stay within 20 configured workers. Require 100 or more successes in at most 200 attempts, error rate at most 1%, p95 at most 5 seconds and p99 at most 10 seconds. Check successful samples, elapsed time, mean latency, peak concurrency, nearest-rank percentiles and the independently observed fixture counts. Reject failed or inconsistent results. See [the rollout validator](../setup/rollout.py) for the exact checks.

Record each run-owned table, row count, query job ID and temporary path. Remove only those fixtures and verify absence for the isolated tenant and subject. Never use full teardown. An independent observer must supply `cleanup.json` after measurement and before approval. Pin the SHA-256 of its exact bytes as `load_cleanup_sha256` in the change record. Every stage rechecks the inventory, measurement and cleanup.

| Cleanup field | Required value |
|---|---|
| `schema_version`, `evidence_type`, `generated_at` | Integer `1`, `load_cleanup` and a time within one hour before change approval, no earlier than the load report. |
| `inventory_sha256`, `load_sha256`, `run` | Exact inventory and load file digests and the same run UUID. |
| `removed` | Integer counts for `tasks`, `notes` and `events` equal to one quarter each. `activity_events` equals the full fixture size. |
| `remaining` | The same four keys, each with integer zero. |
| `open_jobs`, `temporary_paths_remaining` | Integer zero for each. |

Use `MONITORING_ALIGNMENT_SECONDS` from 60 to 3,600 seconds in whole-minute
steps. The AlloyDB CPU threshold is a percentage from 1 to 100. A zero
5xx request-rate threshold is valid.

## Candidate probes

Use a fresh, private output file and an independent approval per action. Both probes require `APP_MODE=full`, `AUTH_MODE=identity_platform`, distinct private invoker and end-user credentials and `PROBE_MAX_READ_LATENCY_MS` from 1 through 5,000 ms for each request. The production evidence check applies the same ceiling. `MONITORING_P95_LATENCY_MS` configures the separate percentile alert from 1 through 300,000 ms. Keep both credentials out of deployment configuration and evidence. Each read requires HTTP 200 and UTF-8 JSON within 256 KiB. Both probes reject duplicate JSON keys, repeated item identifiers, unrecognized fields and invalid projections. The checks include goal limits, approval targets and status, and watch timezones and quiet-hour pairs. Evidence excludes response bodies.

| Approved action | Scope | Output |
|---|---|---|
| [`staging-probe`](../setup/staging_probe.py) | `ENVIRONMENT` and `COST_PROFILE` both `staging`. Bind `STAGING_PROJECT` and `STAGING_ASSISTANT_HOST` separately from `PRODUCTION_PROJECT` and `PRODUCTION_ASSISTANT_HOST`. Pin both `STAGING_SMOKE_ID_TOKEN` and `STAGING_ASSISTANT_INVOKER_TOKEN` by digest in the approval. | `staging_runtime_probe` schema 1. Always `promotion_eligible=false`. |
| [`runtime-probe`](../setup/candidate_probe.py) | Both settings `production`. Supply `SMOKE_ID_TOKEN` and `ASSISTANT_INVOKER_TOKEN`. Verify clean source, the four-image manifest and the tagged candidate before and after the reads. | `runtime_probe` schema 2. Bind the exact revision, release and migration digests. Maximum age one hour. |

| Authenticated GET | Expected projection |
|---|---|
| `/api/console/overview` | Up to 100 scoped goals and an update timestamp |
| `/api/approvals` | Up to 50 pending decisions |
| `/api/watches` | Up to two subscriptions |
| `/api/bookings` | Up to 50 pending calendar proposals |
| `/api/console/tasks` | Up to 20 open tasks and a nullable cursor |

## Measurement worksheet

Use a separate private copy for each authorized run. Record the observer and UTC time for every row. Missing evidence blocks the decision.

| Item | Observed value or protected evidence reference | Observer and UTC time |
|---|---|---|
| Release SHA, exact release manifest and migration digests | | |
| Staging and production reads, status, shape and latency by target | | |
| Isolated owner inventory digest, scale, date range and four counts | | |
| Attempts, successes, peak, elapsed, mean, p95, p99 and error rate | | |
| BigQuery job IDs, billed bytes, cost and remaining spend allowance | | |
| Alert delivery, acknowledgement, recovery and collector redaction | | |
| Restore ID, RTO, RPO, marker and reconciliation | | |
| Removed rows, residuals, open jobs, temporary paths and receipt digest | | |
| Decision, escalation and [shutdown readback](SHUTDOWN.md) | | |
