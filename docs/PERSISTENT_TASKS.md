# Task workflow operations

[Architecture and backlog](architecture/persistent-agents.md) · [Phase 3 worker runbook](PHASE_3_WORKFLOWS_DISPATCH.md) · [Release evidence](RELEASE_READINESS.md)

## What runs today

A signed-in member selects one to 32 existing tasks they created in the current tenant. The goal stores their order, the desired outcome and a deadline. Completion requires every selected task to be done. A check reads task status, records progress, and adds an inbox entry only for a meaningful change. A missing task blocks completion. Checks are manual by default. The [optional private worker](PERSISTENT_RUNTIME.md) can process scheduled checks after separate activation. Workflows attached to goals use their own advance endpoint and must complete their dependency graph.

For example, a learner can select the tasks for a lesson and quiz, record the lesson as done, and check the goal. The next checkpoint shows one of two done. A second check with no new facts adds no message. Finishing the quiz closes the goal on the next check. Refreshing a closed goal reads the existing result.

The new router is present only when `AUTH_MODE=identity_platform` and `APP_MODE=full`. It accepts bearer tokens through the existing authentication middleware. Authentication, database role, active subject, tenant and task ownership are independent checks. Viewers cannot use the workflow. The API rejects extra input fields including client-supplied tenant and owner IDs. Use synthetic data for local validation.

## Interfaces

The base path is `/api/task-goals`. Send JSON and include an `Idempotency-Key` header containing a fresh UUID for create and each new command. Reuse that UUID only with the identical request when retrying. Reads and due checks do not need the header.

| Method and path | Request | Result |
|---|---|---|
| POST /api/task-goals | Source request, outcome, ordered task IDs, deadline with UTC offset and optional limits | 201, active goal with UUID and version 1 |
| GET /api/task-goals/{goal_id} | No body | 200, latest checkpoint and up to 25 newest notifications |
| POST /api/task-goals/{goal_id}/commands | One action and the current version plus action fields below | 200, new snapshot or same stored receipt on retry |
| POST /api/task-goals/check-due | Empty body or empty JSON object | 200, a checkpoint for one eligible goal owned by this caller or an idle result |

Example creation request using existing synthetic task IDs.

```json
{
  "source_request": "Help me finish my SQL lesson and quiz by Friday.",
  "outcome": "Complete the lesson and submit the quiz",
  "task_ids": [41, 42],
  "deadline": "2027-01-08T18:00:00+05:30",
  "check_interval_seconds": 3600,
  "max_checks": 100
}
```

The interval ranges from 60 to 86,400 seconds. The total budget ranges from one to 1,000 claims, including crashed attempts. Defaults are one hour and 100 claims. Choose the interval and budget to cover the intended duration. The deadline is an overdue signal. It does not silently change task dates or mark unfinished work as complete.

| Action | Extra body fields beyond action and version | Allowed transition and effect |
|---|---|---|
| update | outcome, deadline | Active to active. Reschedule a check and invalidate pending approval |
| pause | None | Active to paused. Fence the worker, discard approval, clear schedule |
| resume | None | Paused to active. Eligible immediately, retain spent budget |
| cancel | None | Active or paused to cancelled. Keep tasks unchanged |
| complete | None | Active to completed only if a fresh task read proves completion |
| propose | task_id | Active. Replace any pending decision and return approval_id, approval_task and approval_expires |
| approve | task_id, approval_id, confirmation equal to MARK_TASK_DONE | Active. Verify the exact pending decision, mark one owned task done and schedule a progress refresh |

For a goal at version 1, the first decision request could be `{"action":"propose","task_id":41,"version":1}`. Display the exact task and proposed change to the signed-in user. Submit the next request only on a separate affirmative action. Substitute the returned approval UUID and revision.

```json
{
  "action": "approve",
  "task_id": 41,
  "approval_id": "c4d812e2-64a5-4e4e-ac6d-e37a4a498507",
  "confirmation": "MARK_TASK_DONE",
  "version": 2
}
```

The decision expires after five minutes. A different actor, tenant, goal, task, version, altered task timestamp, or reused approval cannot authorize a new write. The task status, approval consumption, next check and command receipt commit atomically. Progress and the inbox update in a separate checkpoint. An approval response can still show the previous done count. Call check-due and read the goal again. Approvals cover this workflow operation only. Existing direct task CRUD has its own policy.

Every snapshot contains `goal_id`, `workflow`, `version`, `state`, `task_ids`, `done_ids`, `done_count`, `criteria`, `blocker`, `next_action`, `next_check_at`, budget counters, and any pending decision or failure reason. Deduplicate inbox entries by goal ID and version. Notifications are persisted for in-app retrieval only.

## Recovery

| Condition | What the service does | Safe response |
|---|---|---|
| 401 or 403 | Rejects absent or invalid identity and inactive or insufficient membership | Reauthenticate or resolve authorization. Revocation or a change to viewer pauses active goals. Re-enrollment requires an explicit resume |
| 404 | Hides absent and other owners' goals or tasks | Check the signed-in scope and selected task IDs |
| 409 | Rejects stale versions, invalid state changes, expired decisions and key reuse with different inputs | Read the latest goal. Request a new decision when needed. Use a new key for a new command |
| 422 | Rejects malformed or out-of-range inputs | Correct the request, including timezone and unique positive task IDs |
| 503 or lost response | The caller cannot infer whether a command committed | Retry the identical command with its original key, then read the current goal. A receipt represents the original result |
| Worker exit | A 30-second lease expires. A subsequent claim waits an additional exponential delay plus jitter | Request another due check. Reclaimed work has a different lease UUID. A stale worker cannot checkpoint |
| Three abandoned claims or exhausted total budget | Records worker_timeout or budget_exhausted and clears the schedule. The final claim may return idle after recording failure | Inspect the goal and its inbox. Review the cause before creating a new plan |
| Task disappeared | Records missing_task once, retains the original plan | Review the missing task. Cancel and create a new plan to change task IDs |

### Persistence and boundaries

- `setup/migrations/0008_membership_policy.sql` serializes membership and erasure checks, validates active administrators and surviving owners, and preserves previously granted procedure signatures.
- `setup/migrations/0009_task_goals.sql` adds `task_goals` keyed by goal UUID with a membership foreign key and active due index. A single task-progress/v1 row holds plan, status, lease, approval and checkpoint. Only one current lease exists. The owner-scoped claim takes a row lock with SKIP LOCKED. Task references are deliberately checked by tenant and creator on use so normal deletes remain possible.
- `task_goal_receipts` uses tenant, owner and request UUID as the unique key. A transaction lock serializes same-key writes. `task_goal_notifications` uses goal and revision. Checkpoints and notifications commit together. Membership erasure cascades through all three tables. Migration 0015 adds scheduled cleanup of terminal goals after 90 days. Receipts may include submitted text. Limit access and complete retention review before production.
- `mcp_toolbox/tools.yaml` exposes one fixed SQL operation to the private client. No agent toolset contains it. `productivity_intelligence/task_goals.py` checks the command shape and binds identity on every call. The current checkpoint implements the Task domain check deterministically. It does not invoke a Gemini specialist, schedule a child agent or process external data.
- Application logs use a route template, correlation ID, command name, status and latency. Verify upstream access logs and retention separately. Do not record request bodies, source text, tokens, lease IDs or approval payloads in troubleshooting notes.

### Local verification

Use the pinned development dependencies and an empty, disposable PostgreSQL cluster like the one in `.github/workflows/ci.yml`. The integration fixture creates a random database and four cluster roles, then drops its own database and roles. It requires create-database and role privileges including the test CDC replication grant. Never use a shared or live database. Without `TEST_POSTGRES_HOST` database cases skip.

```powershell
$env:PYTHON_DOTENV_DISABLED = "1"
$env:TEST_POSTGRES_HOST = "127.0.0.1"
# Supply the disposable cluster's TEST_POSTGRES_PORT, TEST_POSTGRES_DATABASE,
# TEST_POSTGRES_USER and TEST_POSTGRES_PASSWORD in this test process.
.\.venv\Scripts\python.exe -m pytest -ra
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m mypy main.py productivity_intelligence setup
.\.venv\Scripts\python.exe setup/evaluate_contracts.py
.\.venv\Scripts\python.exe -m setup.phase3_validate
```

The PostgreSQL fixture replaces only the missing vector type and embedding service in the baseline SQL. It executes the ordered migration runner and verifies a second no-op pass. HTTP integration runs the application with simulated identity verification and a transport that executes the actual parameterized Toolbox statement as the application role. A separate SDK test verifies pinned-client invocation with intercepted network traffic.

### Rollback and rollout

Keep cloud resources suspended. Before an approved rollout, verify the full migration manifest, rehearse against AlloyDB, validate the actual Toolbox contract and protect first-service traffic. Apply schema before Toolbox and the assistant. Test authentication, replay and revocation on a synthetic tenant. Stop new checks on failure, withdraw the new assistant route by reverting traffic to a verified compatible revision, and retain the additive tables for investigation. Assistant traffic rollback does not restore Toolbox or undo migrations. Never edit applied checksums or run an older migration image against newer history. Forward-fix database policy with a new migration. Reconcile committed effects before replaying work.

See [persistent runtime operations](PERSISTENT_RUNTIME.md) for tenant-scoped ADK chat, workflow steps, the private scheduler and worker, retention and recovery. Cloud activation, a release rehearsal and general agent approval policy remain open. External delivery carries no exactly-once guarantee.
