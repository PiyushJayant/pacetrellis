# Offline hardening review

**Release decision — hold.** The review base is [merged master at 15eb059](https://github.com/PiyushJayant/productivity-intelligence-platform/commit/15eb0595c832623f0154b4f7bc778bb443db7637). The [merged CI run](https://github.com/PiyushJayant/productivity-intelligence-platform/actions/runs/50902060594) covers that base. The changes below are local. Keep the billing switch false, the acknowledgement unset at `NOT_ACKNOWLEDGED`, and the AlloyDB activation policy at `NEVER`. No cloud state has been inspected or changed for this work.

## Package evidence and review order

Each row is a proposed commit boundary. Review shared files by hunk, particularly the migration inventory, operator scripts and workflow tests. Keep each implementation, regression and related documentation together.

| Package and roadmap phases | Previous behavior | Local change and regression | Remaining evidence |
|---|---|---|---|
| 1 · 4A, 6 · Preserve chat data on expiry | Owner requests and idle scans could cascade from one inactive session through all events and younger files. | [0035](../setup/migrations/0035_chat_retention.sql) filters expired records in `runtime_storage_command` and removes chat expiry from `purge_runtime_records`. [Retention paths](../tests/test_retention_paths_postgres.py) verify batches of 40, 40 and 21 and keep the younger artifact. | Measure the suspended backlog before resuming privacy maintenance. |
| 2 · 1, 4B · Align bootstrap and reporting authority | Project-wide bootstrap could replace attributes in the wrong realm. Reporting could include a disabled subject. | [Identity setup](../setup/identity_setup.py) verifies the account before and after merging claims. [0036](../setup/migrations/0036_reporting_authority.sql) exposes a boolean membership check. [Provider doubles](../tests/test_identity_setup.py) and [federated SQL](../tests/test_bigquery_setup.py) exercise mismatches, retries and revocation. | Verify the provider realm, claim synchronization, controlled signup and actual federated reader grants. |
| 3 · 5 · Scope administrative actions | Some direct commands trusted a single flag or had no gate. | [Operator](../setup/cloud_guard.py) and [job](../setup/job_guard.py) guards check action and target before provider access. [Shell doubles](../tests/test_phase5_shell.py), [CLI](../tests/test_operator_gates.py) and [job tests](../tests/test_job_guard.py) exercise denied and authorized paths. | Confirm protected identities, execution overrides, cross-service denial and job scope in a separate approved window. |
| 4 · 2 · Recheck AI limits after admission | A delayed reservation could permit a model or tool after the turn stopped. Transport retries escaped per-call accounting. | [Quota callbacks](../productivity_intelligence/tenant_quota.py) recheck elapsed time, concurrent stops, cost and tokens. The transport receives one attempt. [Quota tests](../tests/test_quota_callbacks.py) distinguish unused and uncertain holds. [Evaluation](EVALUATION.md) verifies 22 labels, tool order, evidence and usage capture. | Measure actual latency, provider retries, cost and model accuracy. Review warning thresholds before enabling. |
| 5 · 7, 8 · Bind consent to displayed facts | Legacy confirmation missed same-wall-time edits. An incomplete success response could discard a retry key. | [0037](../setup/migrations/0037_calendar_review.sql) versions source facts. The [API](../productivity_intelligence/booking_api.py) requires that version. [PostgreSQL](../tests/test_booking_postgres.py) covers edit, undo, gap and fold races. [Chromium](../tests/test_console_browser.py) exercises keyboard use, receipt verification, retry and competing windows. | Review unresolved wall times with owners. Browser requests use synthetic routes. The app writes its own events table. |
| 6 · 3, 6 · Bound runtime reads and rehearse overload | A default read accumulated all revisions. Queue and database failures were mostly exercised separately. | [Session service](../productivity_intelligence/session_store.py) reads 64 recent events by default. [0038](../setup/migrations/0038_session_summaries.sql) lists the newest 100 summaries without state. [History fixture](../tests/test_session_postgres.py) and [queue recovery](../tests/test_dispatch_recovery_postgres.py) exercise high volume and partial failures. | Measure production distributions, query plans, queue retry limits and sustained concurrency. |
| 7 · 9 · Detect monitoring drift | Matching display names could hide an inactive channel, wrong selector or wrong threshold. | [Shared specification](../setup/monitoring_spec.py) drives preflight, apply and postcheck. [Drift tests](../tests/test_inventory_drift.py) and [command doubles](../tests/test_monitoring_apply.py) exercise duplicate, missing, altered and repeated configurations. | Confirm real provider resource shapes, channel delivery, incident routing and alert recovery. |
| 8 · 10, 11 · Require staged evidence and verified shutdown | The shell could go directly to full traffic. An incomplete stop could look successful. | [Stage gate](../setup/stage_gate.py) binds reviewed evidence to the current traffic and both pinned images. [Stage tests](../tests/test_stage_gate.py), [workflow fixtures](../tests/test_cloud_workflow.py) and [shutdown tests](../tests/test_shutdown.py) cover wrong targets, uncertain writes and active work. | Independently verify build provenance, recovery and live splits. Require separate approval for every stage and [shutdown](SHUTDOWN.md). |
| 9 · 0, 11 · Reconcile release evidence | Prior local and merged measurements were interleaved. | [Immutable prefix checks](../tests/test_release_baseline.py), [upgrades](../tests/test_upgrade_postgres.py), [roadmap](IMPLEMENTATION_PHASES.md) and [current ledger](RELEASE_READINESS.md) separate local observations from prior results. | Obtain exact-commit CI, fresh image builds, scans and independent release sign-off. |

## Proposed local commits

The nine boundaries above apply to changes since `15eb059`. Keep the original 34 migrations byte-for-byte intact. In each SQL commit, include its active migration count, grants, manifest checks and the compatible upgrade expectations. Keep service and operator changes with the tests that exercise them. No commit or publication is implied by this list.

1. `fix(storage): restrict chat expiry to bounded privacy maintenance` — Include both the idle and active scanner tests and the privacy role handoff in the skills regression.
2. `fix(identity): scope bootstrap to the configured realm and check reporting membership` — Include provider readback, the reporting grant and federated procedure.
3. `fix(ops): check action and project before operator and job execution` — Include container allowlists, wrappers, setup commands, protected workflow settings and CLI doubles.
4. `fix(ai): recheck reservations after admission and verify evaluation evidence` — Include turn limits, transport configuration, settlement and the evaluation manifest.
5. `fix(calendar): bind legacy consent and booking retries to verified facts` — Include event versioning, API models, console decisions and browser scenarios.
6. `perf(runtime): bound session reads and rehearse dispatch recovery under load` — Include the summary projection, history windows, queue double and measurements.
7. `fix(monitoring): reconcile resources against one monitored service specification` — Include inventory, guarded apply, drift and redaction cases.
8. `fix(release): require staged promotion and verified suspension` — Include evidence parsing, protected hashes, traffic checks, shutdown, the workflow and shell tests.
9. `test(release): verify both merged upgrade paths and record offline readiness` — Include final baseline checks, the roadmap, architecture and release ledger.

## Reproduce the checks

Use the [local acceptance sequence](IMPLEMENTATION_PHASES.md#local-acceptance-sequence) in a disposable shell with a verified interpreter, a sandboxed browser and a private loopback PostgreSQL cluster. Set all five test connection variables for that cluster only. Each pytest invocation needs a fresh child directory. Run database tests serially because multiple modules create and remove the same roles. The [current ledger](RELEASE_READINESS.md) records scope and limitations.

The final full run uses `python -B -m pytest -ra --tb=short --basetemp <fresh-child>`. Focused runs use `python -B -m pytest -p no:cacheprovider -o addopts=-q --tb=short -ra --basetemp <fresh-child>` followed by the relevant test paths. Run `python -m setup.runtime_probe` without execution flags. A plan with both `passed` and `cloud_accessed` false is the expected offline result. Also check `node --check productivity_intelligence/console/console.js`, ShellCheck, Bash syntax, YAML parsing, document links, secret scanning and `git diff --check`. Include untracked files when reviewing the patch and the scan input.

## Learning goal and consent

The SQL, HTTP, ADK and browser tests exercise these boundaries with synthetic identities. The sequence combines the tested branches. A new model answer, external calendar synchronization and real queue delivery are outside this evidence.

```mermaid
sequenceDiagram
    actor Owner
    participant Console
    participant API as FastAPI / ADK
    participant DB as Toolbox / PostgreSQL
    participant Worker
    Owner->>Console: Three exercises by next Friday, Asia/Kolkata
    Console->>API: Request notes, plan and a free slot
    API->>DB: Check membership, search owned notes and read tasks
    DB-->>API: Current tasks, busy intervals and revisions
    API-->>Console: Proposed plan and exact study time
    Owner->>Console: Approve this slot
    Console->>API: Booking ID, confirmation and key
    API->>DB: Recheck authority, expiry, revisions and availability
    DB-->>API: Commit one event and receipt
    API--xConsole: Response lost
    Console->>API: Retry the same decision and key
    API->>DB: Check current access and receipt
    DB-->>Console: Same event via API
    Owner->>API: Revoke pending member access
    API->>DB: Invalidate authorization
    Console->>API: Attempt pending approval
    API-->>Console: Denied
    Worker->>DB: Check active goals only
    DB-->>Worker: Terminal or idle, no model calls
```

## Proposed pull request

**Harden retention, authorization, AI limits, booking consent and release controls**

The merged baseline already includes durable sessions, tenant quotas, receipts, monitoring and an offline rollout planner. This change closes bypasses in the paths that actually read, approve, bill, configure and move traffic. It adds synthetic regressions for interruption and retries and keeps the existing Python, ADK, Toolbox and PostgreSQL architecture.

**Compatibility and rollout.** Apply the four forward migrations after verifying the immutable prefix. Refresh the federated procedure only after 0036. Ship job definitions with their matching migration image. Update the assistant and console together after 0037 and 0038. Reload older tabs. Review client expectations for bounded history, single-attempt transport and the updated evaluation capture schema. Use [the operator checklist](OPERATOR_CHECKLIST.md) and [the staged recovery guide](ROLLOUT.md). No step in this document authorizes a live action.

**Rollback.** Halt progression on stale evidence, control drift, unexpected cost or missing receipts. Keep the guarded SQL and retention fixes in place. Revert only to compatible independently reviewed service versions. Disable affected write paths if necessary. A previous assistant may lack the new time-confirmation field or summary operation. A traffic rollback leaves migrations, events, receipts, claims, IAM, routines, jobs, queued work and other services intact. Reconcile those separately before resuming.
