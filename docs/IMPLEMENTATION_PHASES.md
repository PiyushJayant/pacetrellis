# Production implementation plan from Phase 0

Updated 22 December 2026. Use this sequence for new work. [Architecture](ARCHITECTURE.md) describes the system through migration 0038. [Release readiness](RELEASE_READINESS.md) records measurements. The [offline hardening record](OFFLINE_HARDENING.md) maps the nine packages to regression evidence and review boundaries. The merged baseline is [15eb059](https://github.com/PiyushJayant/productivity-intelligence-platform/commit/15eb0595c832623f0154b4f7bc778bb443db7637). The [earlier handoff](IMPLEMENTATION_HANDOFF.md) is historical.

The reboot keeps the existing platform, the versioned database history and the Phase 5 authorization boundary. The earlier [runtime ledger](PERSISTENT_RUNTIME.md) and [runtime runbook](RUNTIME_PHASES_6_12.md) retain their original phase numbers for historical reference. The previous planning estimates numbered 13–22 map to the rows below. Proposed migration numbers from that estimate have been superseded by the ordered files in [setup/migrations](../setup/migrations).

## Execution order and acceptance

Read rows in order. The Phase 5 row defines a gate used by every phase. Complete subsequent offline work before requesting any live action. “Local” means that implementation and a regression exist in this working tree. It conveys no release approval.

| Phase | Earlier plan | Local implementation | Outstanding exit criteria | Evidence |
|---|---|---|---|---|
| 0 · Reproducible baseline | 13 | Match the four requirements files, reject migration gaps, preserve the merged 34-version prefix, build a clean commit archive and pin four image digests. | Review and commit on the current upstream branch with authorization. Require green CI, image inspection, secret scan, shell checks and advisory scan on that exact SHA. | [verify_environment.py](../setup/verify_environment.py), [migration_runner.py](../setup/migration_runner.py), [test_release_baseline.py](../tests/test_release_baseline.py), [test_phase0_release.py](../tests/test_phase0_release.py) |
| 1 · Identity and ownership | 14 | Scope all specialist reads and changes to the creator, enforce live membership, deny demo privacy operations and permit privileged erasure after revocation. [Invitation acceptance](IDENTITY.md) requires verified claims and a live grant. | Test account disablement, revoked sessions and outstanding erasures with the provider. Review raw SQL grants. Verify the [bootstrap](../setup/identity_setup.py) readback in the configured realm. | [tools.yaml](../mcp_toolbox/tools.yaml), [0024](../setup/migrations/0024_revoked_erasure.sql), [test_membership_postgres.py](../tests/test_membership_postgres.py) |
| 2 · Model and tool controls | 17 | Share model, cost and time controls across a turn. Stop a third identical recognized read. Limit tools to 24 reservations per request. [Daily tenant quotas](QUOTAS.md) serialize competing workers, recheck a delayed reservation, limit transport attempts and settle late usage. | Review defaults and collect labeled model outcomes for routing, evidence, ambiguity and injection attempts. | [context_policy.py](../productivity_intelligence/context_policy.py), [test_model_budget.py](../tests/test_model_budget.py), [test_runtime_evaluations.py](../tests/test_runtime_evaluations.py) |
| 3 · Workflow recovery | 16 | Defer queued delivery while a manual batch uses the last check. Preserve retry timing, progress receipts, restart and stale-job checks. [Recovery tests](../tests/test_dispatch_recovery_postgres.py) exercise throttling, ambiguous responses and idle scans. | Verify real Cloud Tasks retries, private IAM and queue recovery. Measure saturation and stalled work. | [0023](../setup/migrations/0023_workflow_dispatch.sql), [test_runtime_acceptance.py](../tests/test_runtime_acceptance.py), [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py) |
| 4A · Privacy maintenance | 18 | Purge and export in independently committed batches. Add UTC daily counts from deleted nonsynthetic facts and cascade export deletions. [Maintenance](PRIVACY_MAINTENANCE.md) drains receipts and requires reconfirmation after access loss. [0035](../setup/migrations/0035_chat_retention.sql) keeps session expiry in bounded maintenance and preserves younger files. | Measure backlog and work per run. Review historical rollups, receipt retention, physical deletion of expired state and recovery after erasure. | [0025](../setup/migrations/0025_bounded_retention.sql), [privacy_job.py](../setup/privacy_job.py), [test_retention_postgres.py](../tests/test_retention_postgres.py) |
| 4B · Reporting | 18 | Personal federated cohorts with a [live subject check](../setup/migrations/0036_reporting_authority.sql), local budget validation, fixed query parameters, same-job polling, common daily counts and bound CDC evidence. | Keep federation as the default. Validate authorized subject boundaries, latency and nonempty reconciliation against real data before any optional CDC rollout. | [analytics_contract.py](../productivity_intelligence/analytics_contract.py), [cdc_reconcile.py](../setup/cdc_reconcile.py), [test_bigquery_setup.py](../tests/test_bigquery_setup.py) |
| 5 · Cloud authorization | 22 | The billing and project gate remains closed. [Operator commands](../setup/cloud_guard.py) and [deployed jobs](../setup/job_guard.py) check action and target before provider access. | A separately approved window is required before each billable operation. Complete the checks below first. | [phase5.sh](../setup/phase5.sh), [common.sh](../setup/common.sh), [.env.example](../.env.example) |
| 6 · Durable conversation and writes | 15, 17 | Read 64 recent events by default in 16-event pages with revision checks. Limit explicit requests to 256 and session summaries to 100. Use owner-bound create receipts for authenticated task and note writes. Atomic ordered batches share the key namespace. The sparse-history test reads across 4,096 rows. | Benchmark representative histories. Rehearse lost responses through the deployed SDK. | [0026](../setup/migrations/0026_session_pages.sql), [0028](../setup/migrations/0028_create_receipts.sql), [test_session_postgres.py](../tests/test_session_postgres.py), [test_create_receipts_postgres.py](../tests/test_create_receipts_postgres.py) |
| 7 · Calendar consent | 15 | Save a five-minute proposal from chat or an exact study slot. Recheck current authority, calendar revision, preferences, task and deadline. Commit a single event and decision receipt. [0034](../setup/migrations/0034_calendar_provenance.sql) requires explicit source zones and offsets for legacy times. [0037](../setup/migrations/0037_calendar_review.sql) binds consent to the displayed version. | Review legacy rows with owners and validate timezones in the target environment. | [booking_api.py](../productivity_intelligence/booking_api.py), [0029](../setup/migrations/0029_calendar_bookings.sql), [test_booking_api.py](../tests/test_booking_api.py), [test_booking_postgres.py](../tests/test_booking_postgres.py) |
| 8 · Console | 19 | Add a bounded open-task picker and booking decisions. Retain editable task IDs. Headless browser tests cover provider sign-in, rotation, expiry, sign-out, streaming, keyboard submission, legacy dates, competing tabs and retry after a missing or incomplete receipt. | Validate actual provider access and accessibility in supported browsers. | [0027](../setup/migrations/0027_console_tasks.sql), [console.js](../productivity_intelligence/console/console.js), [test_console_browser.py](../tests/test_console_browser.py) |
| 9 · Monitoring and performance | 20 | Match warning and private 503 events, chart tool counts and budget stops. Compare actual resources with the [shared monitoring specification](../setup/monitoring_spec.py). [Redact telemetry](TELEMETRY.md) and reject incomplete, invalid or incorrectly sized load observations. | Verify real data scale, sustained p95/p99, alert delivery, any external trace exporter and actual model spend. | [runtime_monitoring.py](../setup/runtime_monitoring.py), [monitoring.sh](../setup/monitoring.sh), [load_test.py](../setup/load_test.py) |
| 10 · Release and recovery | 21 | Rehearse populated upgrades, require a serving baseline, bind probe, load and restore evidence to the release, and allow one [approved stage](../setup/stage_gate.py) per promotion. | Approve bootstrap and least-privilege access. Verify independent rollback and [staged promotion](ROLLOUT.md) against the approved live control plane. Protect evidence origins and restrict traffic changes to one writer. | [test_upgrade_postgres.py](../tests/test_upgrade_postgres.py), [runtime_release.py](../setup/runtime_release.py), [deploy.sh](../setup/deploy.sh), [cloud workflow](../.github/workflows/phase5-cloud-validation.yml) |
| 11 · Controlled validation | 22 under Phase 5 | Synthetic checks verify [shutdown](SHUTDOWN.md), including trigger pause, drain evidence, active executions and final instance state. | Run the approved environment checklist, record observations, explicitly approve traffic or return the environment to suspension. | [Candidate and recovery runbook](RUNTIME_PHASES_6_12.md), [operations](PERSISTENT_RUNTIME.md) |

## Local acceptance sequence

Use Python 3.11 or later and a clean virtual environment. Use a disposable PowerShell process, check each exit code and close it when done to discard its environment. Invoke the virtual environment's interpreter directly. The commands below do not source a deployment file.

```powershell
$env:PYTHON_DOTENV_DISABLED = '1'
$env:ENABLE_BILLABLE_PHASE = 'false'
$env:BILLING_ACK = 'NOT_ACKNOWLEDGED'
$env:ALLOYDB_ACTIVATION_POLICY = 'NEVER'
$venv = Join-Path $env:TEMP ("pip-verify-" + [guid]::NewGuid().ToString("N"))
py -3.11 -m venv $venv
$python = Join-Path $venv "Scripts\python.exe"
& $python -m pip install -r requirements-dev.txt
& $python -m pip check
& $python -m setup.verify_environment
& $python -m ruff check .
& $python -m mypy main.py productivity_intelligence setup
& {
    $previous = $env:TEST_CHROMIUM
    try {
        # Select an installed Chromium or Chrome headless shell.
        $env:TEST_CHROMIUM = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
        if (!(Test-Path -LiteralPath $env:TEST_CHROMIUM -PathType Leaf)) { throw 'Browser missing' }
        $base = Join-Path ([IO.Path]::GetTempPath()) ('pip-suite-' + [guid]::NewGuid().ToString('N'))
        if (Test-Path -LiteralPath $base) { throw 'Choose a new temporary directory' }
        & $python -m pytest -ra --basetemp $base
        if ($LASTEXITCODE) { throw "pytest exited with $LASTEXITCODE" }
    } finally {
        $env:TEST_CHROMIUM = $previous
    }
}
& $python -m setup.evaluate_contracts
& $python -m setup.phase3_validate
& $python -m setup.runtime_probe
```

For database acceptance, supply `TEST_POSTGRES_HOST`, `TEST_POSTGRES_PORT`, `TEST_POSTGRES_DATABASE`, `TEST_POSTGRES_USER` and `TEST_POSTGRES_PASSWORD` for a private disposable PostgreSQL instance. Tests create and drop databases and fixed role names. Avoid concurrent suites on the same cluster. [The SQL fixture](../tests/test_release_postgres.py) substitutes only vector and embedding dependencies. Set `TEST_CHROMIUM` to the test browser executable for the console scenarios. Inspect skip reasons. The offline runtime probe intentionally emits `passed=false`.

Pytest can delete the directory supplied to `--basetemp`. Generate a new child on every run. This also avoids scanning inaccessible shared pytest history on Windows. To run the browser checks alone, append `-p no:cacheprovider -o addopts=-q tests/test_console_browser.py` to the pytest line. Leave sandboxing enabled. The harness waits for the console's busy indicator to clear and fails on timeout.

## Remaining approval and release work in dependency order

| Order | Concrete next change | Proof before closing |
|---|---|---|
| 1 | Establish an authorized clean branch based on the merged SHA, review all local changes and reproduce the local acceptance sequence in [CI](../.github/workflows/ci.yml). | Clean checkout, migrated and upgraded fixture, browser run, four verified images, SDK signatures, no unexplained skips or audit exceptions. |
| 2 | Verify the [invitation flow](IDENTITY.md) in the approved provider realm, including recovery of orphaned claims. | A new member can sign in only after both membership and claim exist. Revocation denies new requests, pending decisions and stale sessions. |
| 3 | Review [shared quota defaults](QUOTAS.md) and exercise ordered batch keys through the deployed SDK. | Two workers with one remaining unit can admit one new operation. Cancellation, redelivery and a lost final response preserve the bound and receipt. |
| 4 | Review the [720-hour receipt window](PRIVACY_MAINTENANCE.md), confirm legacy event zones with owners and rehearse privileged erasure reconfirmation. | No duplicate effects inside the supported retry window, no ambiguous time conversion and no restoration of access to erase data. |
| 5 | Validate independent worker and Toolbox rollout and reversal. Test the candidate against an isolated copy of the reporting routines. | Cross-service invocation is denied. Worker replay, reporting rollback and data recovery are demonstrated under the approved identity. |
| 6 | Rehearse [evidence validation](ROLLOUT.md) using independently approved inputs before any live traffic change. | Verified input scale and service metrics, independently traceable drill, operator-approved canary and working rollback for every shared component. |

## Phase 5 operator boundary

Use the [operator checklist](OPERATOR_CHECKLIST.md) for the Phase 5 and 11 evidence, stop conditions and shutdown sequence.

Default values remain `ENABLE_BILLABLE_PHASE=false`, `BILLING_ACK=NOT_ACKNOWLEDGED` and `ALLOYDB_ACTIVATION_POLICY=NEVER`. Keep minimum instances at zero, dispatch off, and automatic lifecycle and privacy scheduling disabled. Do not treat a merged commit, successful tests or a generated plan as permission to spend.

| Stage | Conditional action after approval | Stop condition |
|---|---|---|
| Access | Review project, Identity Platform, secrets, IAM, baseline and cost controls. Use the protected environment and Workload Identity Federation. `phase5.sh` checks the billing acknowledgement, provider billing state and selected project. | Project mismatch, missing identity claims, unreviewed public access or absent baseline. |
| Build | Build from a clean reviewed commit. Preserve the exact five-line `release-manifest.txt` with the SHA and four image digests. | Untracked source, staged changes, digest mismatch or inconsistent registry. |
| Data | Rehearse 0001–0038, replay and upgrades from 0022 and 0034. Verify revocation, HMAC rotation policy, erasure, read grants and embedding permissions. Apply SQL before the matching Toolbox, reporting routines and assistant. | Unknown history, checksum mismatch, drift, unauthorized reads or no tested recovery path. |
| Candidate | Keep current assistant traffic on the baseline. Exercise real synthetic-user smoke, five authenticated reads, sustained load, alerts and a controlled queue replay. | Any private record leak, duplicate effect, unexplained 5xx or unbounded cost. |
| Restore | Restore out of place. Reconcile memberships, erasures, decisions, revisions, tasks, queue generations and receipts before enabling writers. | Evidence over 30 days old, wrong source or target, wrong release, RTO over 900 seconds or RPO over 300 seconds. Stricter configured objectives apply. |
| Decision | Review provenance and [the promotion runbook](RUNTIME_PHASES_6_12.md). A production `full` action stops at verification. The [stage gate](ROLLOUT.md) verifies one approved 5%, 25% or 100% change. | Missing approval or load/canary evidence. No automatic progression between stages. |
| Shutdown | If the environment must remain suspended, pause queue and scheduler, drain workers and confirm AlloyDB suspension, service minima and retained resources. | Unresolved redelivery, active writes, failed suspension or an unmonitored replication slot. |

CDC is optional. [datastream_setup.sh](../setup/datastream_setup.sh) separates connectivity, stream activation and cutover. Starting a stream requires the Phase 5 gate, an explicit CDC acknowledgement and current threshold evidence. A paused slot can retain WAL. [security_setup.sh](../setup/security_setup.sh) keeps optional VPC Service Controls in dry-run mode until separately acknowledged.
