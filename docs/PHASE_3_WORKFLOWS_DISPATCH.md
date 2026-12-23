# Phase 3 — Persistent workflows and private dispatch

Updated 22 December 2026. **HOLD pending independent review and sign-off.** Branched `codex/phase-3-workflows-dispatch` from merged `master` (`a46dfd5`, [PR #5](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/5)). This document records the Phase 3 offline verification matrix and completes the optional private worker release and reversal runbook required by [IMPLEMENTATION_PHASES.md](IMPLEMENTATION_PHASES.md#phase-3--persistent-workflows-and-private-dispatch). All GCP services remain suspended; no cloud calls, live credentials or remote dispatches ran.

See also: [goal API](PERSISTENT_TASKS.md), [persistent runtime](PERSISTENT_RUNTIME.md), [shutdown rules](SHUTDOWN.md), [Phase 0 baseline](PHASE_0_BASELINE.md), [Phase 1 identity](PHASE_1_IDENTITY_ACCESS.md), [Phase 2 AI quality & quotas](PHASE_2_AI_QUALITY_LIMITS.md) and [release readiness](RELEASE_READINESS.md).

## Phase 3.1 — Scenario coverage matrix

| Requirement | Mechanism | Offline verification |
|---|---|---|
| Ordered & parallel goals | `task-dependencies/v1` DAG validation, topological sort, `max_parallel` (1–4), `learning-sequence/v1` & `parallel-review/v1` templates ([0011_workflows.sql](../setup/migrations/0011_workflows.sql), [0015_skills.sql](../setup/migrations/0015_skills.sql)) | [test_workflow_postgres.py](../tests/test_workflow_postgres.py) (cycle rejection, parallel fan-in, join), [test_workflows.py](../tests/test_workflows.py), [test_skills.py](../tests/test_skills.py), [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py) (`test_parallel_review_skill_dispatches_and_completes_once`) |
| Check budgets | Lifetime `max_checks` (1–1,000) shared across flat goals, attached workflows and manual/queued claims ([0009_task_goals.sql](../setup/migrations/0009_task_goals.sql), [0011_workflows.sql](../setup/migrations/0011_workflows.sql)) | [test_runtime_acceptance.py](../tests/test_runtime_acceptance.py) (`test_flat_check_and_attached_workflow_share_one_budget`, `test_queued_delivery_defers_to_the_last_manual_check`) |
| Pause / resume & revocation | Versioned commands fence active leases and clear schedules/approvals; revocation pauses active goals and clears watches ([0009_task_goals.sql](../setup/migrations/0009_task_goals.sql), [0014_watch.sql](../setup/migrations/0014_watch.sql)) | [test_task_goal_postgres.py](../tests/test_task_goal_postgres.py), [test_workflow_postgres.py](../tests/test_workflow_postgres.py), [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py) (`test_pause_and_revocation_fence_queued_jobs`) |
| Cancellation & terminal states | `cancelled`, `completed` and `failed` (`budget_exhausted`, `worker_timeout`) clear `next_check_at`; replays and post-completion task edits never reopen or poll | [test_task_goal_postgres.py](../tests/test_task_goal_postgres.py), [test_workflow_postgres.py](../tests/test_workflow_postgres.py), [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py) (`test_task_changes_wake_only_active_work_and_completion_stops_dispatch`, `test_cancelled_goal_cannot_wake_or_consume_an_inflight_delivery`) |
| Missing work & deadlines | Deleted tasks record `missing_task` without blocking completion silently; past deadlines emit `overdue` once ([0009_task_goals.sql](../setup/migrations/0009_task_goals.sql), [0022_workflow_progress.sql](../setup/migrations/0022_workflow_progress.sql)) | [test_workflow_postgres.py](../tests/test_workflow_postgres.py) (`blocker` parametrized: `None`, `overdue`, `missing_task`), [test_runtime_acceptance.py](../tests/test_runtime_acceptance.py), [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py) (`test_flat_goal_missing_task_and_manual_race_without_worker`) |
| Race manual vs queued checks | `workflow_dispatch_deferred` and `lease_id IS NULL` wakeup guards honor active manual leases without double-charging ([0023_workflow_dispatch.sql](../setup/migrations/0023_workflow_dispatch.sql)) | [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py) (`test_no_new_delivery_or_extra_charge_during_a_manual_batch`, `test_reissue_and_retry_exhaustion_wait_for_manual_lease_and_backoff`, `test_flat_goal_missing_task_and_manual_race_without_worker`), [test_runtime_acceptance.py](../tests/test_runtime_acceptance.py) |
| Lease expiry, worker crash, duplicate delivery, timeout after commit & stale jobs | 30-second leases with exponential backoff + jitter; opaque `job_id` outbox with one queued row per goal; Cloud Tasks task-name deduplication (`409 ALREADY_EXISTS`); terminal job receipts | [test_dispatch_recovery_postgres.py](../tests/test_dispatch_recovery_postgres.py) (9 goals, HTTP 429, enqueue timeout, ack loss after commit, 3 idle scans), [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py) (simultaneous redelivery race, retry exhaustion at `attempts=5`), [test_dispatch.py](../tests/test_dispatch.py) |
| Cross-invocation, unbound jobs & malformed origins | Strict `_ORIGIN` validation in [dispatch.py](../productivity_intelligence/dispatch.py#L34-L61) matching [dispatch_plan.py](../setup/dispatch_plan.py#L10); separate Scheduler and Tasks OIDC callers; SQL rejects unbound/malformed/injected jobs | [test_dispatch.py](../tests/test_dispatch.py) (malformed/colliding origins, strict OIDC claims on both `/internal/scan` and `/internal/work`, missing auth & swapped callers), [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py) (`test_unbound_malformed_and_injected_dispatch_jobs_fail_closed`) |
| Zero model calls & no approval authority in worker | `dispatch_command` is deterministic SQL only; `productivity_dispatch` has no login and no grant on domain/approval/mutation functions or tables ([0016_dispatch_isolation.sql](../setup/migrations/0016_dispatch_isolation.sql)) | [test_dispatch_recovery_postgres.py](../tests/test_dispatch_recovery_postgres.py) (`Gemini.generate_content_async` not called), [test_dispatch.py](../tests/test_dispatch.py) (idle scan 0 model calls), [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py) (`42501` denials on `task_goal_command`, `workflow_command`, `action_command`, `watch_command`, `skill_command`, `runtime_command`, `dispatch_task_command`, `UPDATE tasks`, raw tables) |
| Watch consent, quiet hours, mute & unsubscribe | Explicit `SUBSCRIBE` opt-in per source (`task`/`calendar`), timezone + quiet-hour window deferral, mute discards pending and future entries, unsubscribe & revocation delete subscriptions/inbox, 30-day TTL ([0014_watch.sql](../setup/migrations/0014_watch.sql)) | [test_watch.py](../tests/test_watch.py), [test_watch_postgres.py](../tests/test_watch_postgres.py) |

## Code and test changes in this phase

- [dispatch.py](../productivity_intelligence/dispatch.py#L34-L61): tightened `DISPATCH_URL` and `TOOLBOX_URL` validation in `DispatchConfig.load()` to use the same `_ORIGIN` RFC-label regex as [dispatch_plan.py](../setup/dispatch_plan.py#L10), rejecting malformed hosts such as `https://..run.app` and `https://-bad.run.app`.
- [test_dispatch.py](../tests/test_dispatch.py#L104-L148): added malformed and colliding origin cases, missing `Authorization` check on `/internal/work`, and parametrized strict OIDC claim validation across both `/internal/scan` and `/internal/work`.
- [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py#L55-L350): added `42501` denials proving `productivity_dispatch` has no approval or mutation authority (`task_goal_command`, `workflow_command`, `action_command`, `watch_command`, `skill_command`, `UPDATE tasks`), unbound/malformed/injected `job_id` and `scan` checks, flat-goal `missing_task` and manual-vs-queued lease racing without the worker, and end-to-end `parallel-review/v1` dispatch completion.
- [test_dispatch_plan.py](../tests/test_dispatch_plan.py#L59-L106): verified all four distinct service accounts, queue rate/concurrency/retry limits, UTC schedule, database login/secret preconditions, IAM bindings, and that the `full` action in [deploy.sh](../setup/deploy.sh#L1002-L1028) never deploys or applies the optional worker plan.

## Phase 3.2 — Optional worker release and reversal runbook

> **Important:** `setup/deploy.sh full` does **not** deploy the optional worker, dispatch Toolbox, Cloud Tasks queue or dispatch Scheduler job. It only builds and pins `DISPATCH_TOOLBOX_IMAGE` as line 5 of `release-manifest.txt`. Manual checks (`POST /api/task-goals/check-due` and `POST /api/workflows/{run_id}/advance`) run through the assistant's `productivity_app` Toolbox and remain fully available when the worker is absent, paused or disabled.

Render the inert offline review plan before any separately approved Phase 5 / Phase 11.5 rollout:

```bash
python -m setup.dispatch_plan \
  --project <project-id> --region <region> \
  --url https://<worker-service>.run.app \
  --toolbox-url https://<assistant-toolbox>.run.app \
  --dispatch-toolbox-url https://<dispatch-toolbox>.run.app \
  --queue <queue-name>
```

### Release sequence (requires separate Phase 11.5 approval)

1. **Prerequisites and pinned images.** Confirm Phase 5 approval, clean commit, verified 5-line `release-manifest.txt` (digest-pinned assistant, assistant Toolbox, migration job and dispatch Toolbox images), and migrations applied through at least 0023 (current manifest 0038). Keep `ENABLE_WORKFLOW_DISPATCH=false` on the assistant at all times.
2. **Dedicated database login and numeric secret version.**
   - Create a dedicated AlloyDB login (`DISPATCH_DB_USER`, distinct from `APP_DB_USER` and `ADMIN_DB_USER`) with `NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION` inheriting **only** the `NOLOGIN` group `productivity_dispatch` (`USAGE` on `public` and `EXECUTE` on `public.dispatch_command(text, jsonb)` only).
   - Store its password in a dedicated Secret Manager secret referenced by `DISPATCH_DB_PASSWORD` using a **pinned numeric version** (`^[1-9][0-9]*$`, never `latest`).
   - Grant `roles/secretmanager.secretAccessor` on that secret **only** to `workflow-toolbox@<project>.iam.gserviceaccount.com`.
   - Verify `productivity_app` receives SQLSTATE `42501` on `public.dispatch_command`, and `DISPATCH_DB_USER` receives `42501` on `dispatch_task_command`, `task_goal_command`, `workflow_command`, `action_command`, `watch_command`, `skill_command`, `runtime_command`, `dispatch_jobs`, `task_wakeups` and `tasks`.
3. **Four isolated service accounts.** Create four distinct service accounts under `@<project>.iam.gserviceaccount.com`:
   - `workflow-toolbox` — runtime identity for the dispatch Toolbox Cloud Run service.
   - `workflow-runtime` — runtime identity for the private worker Cloud Run service.
   - `workflow-scan` — Cloud Scheduler OIDC caller identity for `POST /internal/scan`.
   - `workflow-work` — Cloud Tasks OIDC caller identity for `POST /internal/work`.
4. **Deploy isolated dispatch Toolbox.** Deploy the digest-pinned [Dockerfile.dispatch-toolbox](../Dockerfile.dispatch-toolbox) image ([cloudbuild.dispatch-toolbox.yaml](../cloudbuild.dispatch-toolbox.yaml), manifest [mcp_toolbox/dispatch.yaml](../mcp_toolbox/dispatch.yaml), port `5000`) as a distinct private Cloud Run service (`${TOOLBOX_SERVICE_NAME}-dispatch`) with `--no-allow-unauthenticated`, `--min=0`, private VPC egress, `--service-account=workflow-toolbox@...`, `DISPATCH_DB_USER` and the numeric pinned `DISPATCH_DB_PASSWORD` secret version. Verify its origin differs from both the assistant Toolbox and the worker.
5. **Deploy private worker (disabled initially).** Deploy the digest-pinned assistant image at a third distinct Cloud Run origin with `--no-allow-unauthenticated`, `--min=0`, `--max=2`, `--timeout=120`, `--service-account=workflow-runtime@...`, and entrypoint:
   `uvicorn productivity_intelligence.dispatch:app --app-dir /app/agents --host 0.0.0.0 --port 8080`.
   Supply validated base `Settings` separately, then apply the worker-only overrides from `setup.dispatch_plan`:
   `ENABLE_WORKFLOW_DISPATCH=false`, `ENVIRONMENT=production`, `APP_MODE=full`, `AUTH_MODE=identity_platform`, `DISPATCH_URL=<worker-url>`, `DISPATCH_QUEUE=<queue-name>`, `DISPATCH_SCHEDULER_SA=workflow-scan@...`, `DISPATCH_TASKS_SA=workflow-work@...`, `TOOLBOX_URL=<dispatch-toolbox-url>`, `TOOLBOX_AUDIENCE=<dispatch-toolbox-url>`.
6. **Private IAM bindings and OIDC audiences.** Apply only the minimal bindings emitted by [dispatch_plan.py](../setup/dispatch_plan.py#L85-L90):

| Resource | Role | Authorized principal(s) |
|---|---|---|
| `<worker-url>` | `roles/run.invoker` | `workflow-scan@...`, `workflow-work@...` (no `allUsers` / `allAuthenticatedUsers`) |
| `<dispatch-toolbox-url>` | `roles/run.invoker` | `workflow-runtime@...` only |
| `projects/<project>/locations/<region>/queues/<queue>` | `roles/cloudtasks.enqueuer` | `workflow-runtime@...` only |
| `workflow-work@...` | `roles/iam.serviceAccountUser` | `workflow-runtime@...` only |

   Verify bidirectional denial: the assistant service account cannot invoke `<dispatch-toolbox-url>`, and `workflow-runtime@...` cannot invoke `<assistant-toolbox-url>`. Verify swapped callers (`workflow-scan` -> `/internal/work`, `workflow-work` -> `/internal/scan`), wrong `aud`, expired tokens and unauthenticated requests all fail closed.
7. **Queue limits and paused triggers.**
   - Create Cloud Tasks queue **paused** with `maxDispatchesPerSecond=2`, `maxConcurrentDispatches=4`, `maxAttempts=5`, `minBackoff=5s`, `maxBackoff=60s`, `maxDoublings=3`. Each enqueued task targets `POST <worker-url>/internal/work` with payload `{"job_id":"<uuid>"}` and `oidcToken` `{serviceAccountEmail: workflow-work@..., audience: <worker-url>}`.
   - Create Cloud Scheduler job **paused** on `*/5 * * * *` (`UTC`) targeting `POST <worker-url>/internal/scan` with `Content-Type: application/json`, body `{"limit":10}`, and `oidcToken` `{serviceAccountEmail: workflow-scan@..., audience: <worker-url>}`.
8. **Canary activation (only after approval).** Enable `ENABLE_WORKFLOW_DISPATCH=true` on the worker revision only, run a synthetic goal plus duplicate delivery canary, check [runtime_metrics.sql](../setup/runtime_metrics.sql) and [runtime_monitoring.py](../setup/runtime_monitoring.py) output, then unpause the queue before the Scheduler.

### Reversal, drain and rollback sequence

1. **Pause triggers in order.** Pause `DISPATCH_SCHEDULER_NAME` first, then pause `DISPATCH_QUEUE`. (Matches `suspend_application` in [deploy.sh](../setup/deploy.sh#L677-L726).)
2. **Wait for in-flight calls to finish.** Keep both triggers paused.
3. **Fence every worker route.** Move traffic and tags to verified compatible revisions with dispatch disabled, or deploy a new disabled revision and remove the old routes and tags. Confirm `ENABLE_WORKFLOW_DISPATCH=false` on every remaining routed or tagged revision. Scale worker and `${TOOLBOX_SERVICE_NAME}-dispatch` to `min=0` and confirm no public invoker bindings exist.
4. **Reconcile durable state.** Using an authorized read-only operator session, run [runtime_metrics.sql](../setup/runtime_metrics.sql) to verify `queued_jobs`, failed/stale/denied `dispatch_jobs`, active/paused `task_goals` and unexpired `workflow_steps` leases. Leave ambiguous goals paused until receipts are reconciled.
5. **Capture fresh drain evidence.** After the last routing change and lease reconciliation, verify zero in-flight calls and active writes. Collect a UTC evidence JSON file (≤16,384 bytes, fresher than 10 minutes) matching [shutdown.py](../setup/shutdown.py#L210-L233) with exact keys: `observed_at` (UTC `Z`), `schema_version` (`1`), `project`, `region`, `scheduler`, `queue`, `worker`, `worker_revisions`, `dispatch_toolbox`, `scheduler_paused` (`true`), `queue_paused` (`true`), `dispatch_disabled` (`true`), `in_flight` (`0`), `active_writes` (`0`) and `leases_reconciled` (`true`). Supply both `SHUTDOWN_DRAIN_PATH` and its independent `SHUTDOWN_DRAIN_SHA256` before suspending AlloyDB.
6. **Preserve schema and manual checks.** Never drop additive migrations (0009–0023) or edit applied checksums. Keep `WORKER_SERVICE_NAME`, `DISPATCH_QUEUE` and `DISPATCH_SCHEDULER_NAME` set in shutdown configuration until the worker, dispatch Toolbox, queue and scheduler are verified absent so `suspend_application` audits them. Manual checks (`/api/task-goals/check-due` and `/api/workflows/{run_id}/advance`) remain operational via the assistant Toolbox.

## Offline verification record · 22 December 2026

| Check | Result |
|---|---|
| Environment | Python 3.11.18 (fresh 159-package venv), `pip check` (`No broken requirements found.`), `setup.verify_environment` (`Installed development packages match the direct requirements.`), suspension flags active, `GOOGLE_APPLICATION_CREDENTIALS=/nonexistent`, proxy/metadata blackholed to `127.0.0.1:9` |
| Static analysis | `ruff check`: `All checks passed!`; `mypy main.py productivity_intelligence setup`: `Success: no issues found in 80 source files` |
| Full pytest (PG 16.16 + Chrome) | Disposable cluster `127.0.0.1:41775` (`pid=77620`, ownership verified via `host(inet_server_addr())`), `TEST_CHROMIUM=/usr/bin/google-chrome`: **1,632 passed, 0 failed, 0 errors, 0 skips, 15 warnings, 93% coverage** (3,935 statements, 286 missed) in 342.33s (`dispatch.py` 96%, `task_goals.py` 96%, `workflows.py` 96%, `watch.py` 94%, `skills.py` 82%) |
| Contracts & plans | `setup/evaluate_contracts.py` (22 deterministic cases OK); `setup.phase3_validate` (`status=pass`, 38 migrations, SHA-256 `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`, `cloud_accessed=false`, `cloud_change_performed=false`); `setup.runtime_probe` (`mode=plan`, `passed=false`, `cloud_accessed=false`); `setup.dispatch_plan` (`offline_plan`, `schema_version=2`, `cloud_change_performed=false`, `scheduler.paused=true`, `queue.paused=true`, `ENABLE_WORKFLOW_DISPATCH=false`); `setup.runtime_monitoring` (11,590 bytes JSON) |
| Config & scripts | YAML parse (8/8 files), `bash -n` and `shellcheck` (9/9 scripts), `node --check productivity_intelligence/console/console.js` (`NODE_OK`) |
| Warnings | Same 15 expected warnings as Phase 0–2 (`StarletteDeprecationWarning` in `fastapi/testclient.py:1`, 2 `UserWarning` in `toolbox_core/utils.py:56`, 6 `InMemoryCredentialService` + 6 `BaseCredentialService` `UserWarning` in ADK) |

## Open Phase 11.5 live validation gates

- Live AlloyDB provisioning and verification of `DISPATCH_DB_USER` inheriting only `productivity_dispatch` with a pinned numeric `DISPATCH_DB_PASSWORD` secret version.
- Live Cloud Run OIDC token issuance/forwarding, exact audience enforcement and bidirectional cross-Toolbox IAM denial between assistant and worker services.
- Live Cloud Tasks rate limiting, retry backoff, retention, duplicate handling and queue drain with fresh `SHUTDOWN_DRAIN_PATH` evidence before suspension.
- Independent review and sign-off remain open; Phase 4A has not started.
