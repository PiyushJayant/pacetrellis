# Task goals, workflows and private dispatch

A signed-in member selects one to 32 existing tasks they created in the current tenant. The goal stores their order, the desired outcome and a deadline. Completion requires every selected task to be done. A check reads task status, records progress, and adds an inbox entry only for a meaningful change. A missing task blocks completion. Checks are manual by default. The [optional private worker](#private-dispatch) can process scheduled checks after separate activation. Workflows attached to goals use their own advance endpoint and must complete their dependency graph.

For example, a learner can select the tasks for a lesson and quiz, record the lesson as done, and check the goal. The next checkpoint shows one of two done. A second check with no new facts adds no message. Finishing the quiz closes the goal on the next check. Refreshing a closed goal reads the existing result.

The [goal router](../pacetrellis/task_goals_api.py) is present only when `AUTH_MODE=identity_platform` and `APP_MODE=full`. It accepts bearer tokens through the [authentication middleware](IDENTITY.md). Authentication, database role, active subject, tenant and task ownership are independent checks. Viewers cannot use the workflow. The API rejects extra input fields including client-supplied tenant and owner IDs. Use synthetic data for local validation.

## Interfaces

The base path is `/api/task-goals`. Send JSON and include an `Idempotency-Key` header containing a fresh UUID when creating a goal or issuing a new command. Reuse that UUID only with the identical request when retrying. Reads and due checks do not need the header.

| Method and path | Request | Result |
|---|---|---|
| POST /api/task-goals | Source request, outcome, ordered task IDs, deadline with UTC offset and optional limits | 201, active goal with UUID and version 1 |
| GET /api/task-goals/{goal_id} | No body | 200, latest checkpoint and up to 25 newest notifications |
| POST /api/task-goals/{goal_id}/commands | One action and the current version plus action fields below | 200, new snapshot or same stored receipt on retry |
| POST /api/task-goals/check-due | Empty body or empty JSON object | 200, a checkpoint for one eligible goal owned by this caller or an idle result |

For creation, send `source_request`, `outcome`, an ordered `task_ids` array
of distinct positive IDs and an ISO 8601 `deadline` with a UTC offset.
`check_interval_seconds` accepts 60–86,400 seconds and defaults to one hour.
`max_checks` accepts 1–1,000 claims and defaults to 100, including crashed
attempts. Choose the interval and budget to cover the intended duration.
The deadline signals overdue work. It leaves dates and task status unchanged.

| Action | Extra body fields beyond action and version | Allowed transition and effect |
|---|---|---|
| update | outcome, deadline | Active to active. Reschedule a check and invalidate pending approval |
| pause | None | Active to paused. Fence the worker, discard approval, clear schedule |
| resume | None | Paused to active. Eligible immediately, retain spent budget |
| cancel | None | Active or paused to cancelled. Keep tasks unchanged |
| complete | None | Active to completed only if a fresh task read proves completion |
| propose | task_id | Active. Replace any pending decision and return approval_id, approval_task_id and approval_expires_at |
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

The decision expires after five minutes. A change of actor, tenant, goal, task, version or task timestamp invalidates consent. Replaying a consumed approval cannot authorize another write. The task status, approval consumption, next check and command receipt commit atomically. Progress and the inbox update in a separate checkpoint. An approval response can still show the previous done count. Call check-due and read the goal again. Approvals cover this workflow operation only. Specialist proposals use a [separate decision API](PERSISTENT_RUNTIME.md#consent-and-scheduling).

Every snapshot contains `goal_id`, `workflow`, `version`, `state`, `task_ids`, `done_ids`, `done_count`, `criteria`, `blocker`, `next_action`, `next_check_at`, budget counters, and any pending decision or failure reason. Deduplicate inbox entries by goal ID and version. Notifications are persisted for in-app retrieval only.

The goal reader maps the existing SQL fields `approval_task` and
`approval_expires` to `approval_task_id` and `approval_expires_at`.
The response retains both original fields for existing clients. Send
`task_id` when proposing or approving a task.

## Launching a workflow

The [skills catalog](../pacetrellis/skills_api.py) and
[workflow API](../pacetrellis/workflows_api.py) require explicit
user action. Send a fresh UUID `Idempotency-Key` for each launch, workflow
creation or retry command. Reuse the same key on an identical retransmission.

| Endpoint | Input and result |
|---|---|
| `GET /api/skills` | Read the catalog, launch schema, permission and completion rule. The supervisor's `propose_task_plan` always returns `started=false`. |
| `POST /api/skills/launch` | Send `{"goal_id":"<uuid>","skill":"learning-sequence/v1"}` for a chain or use `parallel-review/v1` for pairs followed by the last task after all prerequisites. |
| `POST /api/workflows` | Explicit graph for a goal with no workflow yet. Example body `{"goal_id":"<uuid>","steps":[{"task_id":11},{"task_id":12,"depends_on":[11]}],"max_parallel":2,"max_attempts":3}`. Cycles, unknown parents and duplicates fail. |
| `GET /api/workflows/{run_id}` | Read version, state and step results. Read the parent for progress and notices. |
| `POST /api/workflows/{run_id}/advance` | Submit an empty body for one manual batch. Inspect the run before repeating. The flat `check-due` route skips attached graphs. |
| `POST /api/workflows/{run_id}/retry` | Send the current failed run version, for example `{"version":3}`. Up to two retries within the original budget. |

Each run has a UUID and a unique goal ID. A step uses run and task IDs, dependency IDs, position, attempts, lease and output. Choose `max_parallel` from 1–4 (default 2) and `max_attempts` from 1–5 (default 3). Execution uses database facts without parallel model processes. A lease expires after 30 seconds. A crash consumes the check. Expired leases use backoff and jitter, up to the configured attempt limit. A recoverable worker failure pauses the goal. Exhausted retries or budget cause terminal failure. Manual and scheduled claims share the same goal counter. Completion rechecks all facts and requires the graph join. Later task changes do not reopen terminal goals.

The first finish receipt for a nonterminal batch also refreshes the parent goal’s completed task IDs and blockers. A change invalidates outstanding goal approvals and publishes one notice. The claim already consumed a check. Only the final join can complete the goal.

A stale version or conflicting key requires a fresh read. Transport can fail after commit. Reuse the key and inspect persisted state. A terminal workflow cannot be restarted by replaying an old delivery.

## Persistence and recovery

[The goal storage functions](../setup/migrations/0009_task_goals.sql) serialize
writes on the tenant, owner and request UUID. An owner-scoped claim locks one
eligible row and skips locked rows. Checks revalidate ownership at execution.
Checkpoints and notifications commit together. Receipt text is private.
For troubleshooting use correlation ID, route template, operation, status and
latency. Keep bodies, tokens, lease IDs and approval payloads out of logs.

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

[Privacy maintenance](PRIVACY_MAINTENANCE.md) covers erasure and terminal
record cleanup. See [runtime services](PERSISTENT_RUNTIME.md) for reviews,
memory, watches and scheduling consent.

## Private dispatch

Dispatch is optional. Keep `ENABLE_WORKFLOW_DISPATCH=false`. The assistant's
`full` deployment pins the [dispatch Toolbox](../Dockerfile.dispatch-toolbox)
image but leaves installation of the worker, dispatch Toolbox, Cloud Tasks
queue and Scheduler to a separately authorized operation. Manual goal checks
and workflow advancement remain available without the worker.

The [plan renderer](../setup/dispatch_plan.py) has no apply mode. Review the
disabled configuration offline using synthetic identifiers. Plan schema 3
uses `mode=plan` and `cloud_accessed=false`. Only tools with an approved
execution path can emit `mode=execute`.

| Deployment key | Internal meaning |
|---|---|
| `WORKER_SERVICE_NAME` | `dispatch_worker_service_name`, the private Cloud Run service |
| `DISPATCH_URL` | `dispatch_worker_url`, the exact worker origin and OIDC audience |
| `DISPATCH_SCHEDULER_SA` | `scheduler_invoker_sa_email`, the scan caller |
| `DISPATCH_TASKS_SA` | `tasks_invoker_sa_email`, the work caller |
| `DISPATCH_DB_SECRET` | Optional dedicated Secret Manager resource ID for review |
| `DISPATCH_DB_PASSWORD` | Injected runtime value only. Keep it out of plans and deployment files. |

The worker uses a separate `runtime_sa_email`. Keys ending in `_SA_NAME`
hold short account IDs. Supply worker name, scheduler name and queue together
even for a paused deployment. Keep this inventory until absence has been
verified. Execution and monitoring remain independently controlled.

```bash
python -m setup.dispatch_plan \
  --project test-project --region us-central1 \
  --url https://worker.example.run.app \
  --toolbox-url https://toolbox.example.run.app \
  --dispatch-toolbox-url https://dispatch.example.run.app \
  --queue workflow
```

```mermaid
sequenceDiagram
  participant S as Scanner
  participant D as Database
  participant Q as Queue
  participant W as Worker
  S->>D: Discover due goals and reserve envelopes
  D-->>S: Opaque job IDs
  S->>Q: Enqueue by job ID with worker identity
  Q->>W: Deliver job ID
  W->>D: Lock membership, parent and delivery
  alt Stale or already processed
    D-->>W: Acknowledge without a new effect
  else Authorized and due
    W->>D: Observe one ready batch and check prerequisites
    D->>D: Commit result, notice and next check together
    D-->>W: Completed or failed
  end
  W-->>Q: Acknowledge after commit
```

An index enforces one queued delivery per goal. A scan requests 1–20 envelopes, default 10. The database retains long-range schedules. Reissue uses the same UUID, exponential delay and jitter. Five failed submission windows pause the matching active goal. A name collision never proves completion. Queue payloads contain only `job_id`. The [dispatch function](../setup/migrations/0023_workflow_dispatch.sql)
defers to manual leases and rechecks membership and goal versions. A duplicate
or stale delivery must never advance the checkpoint twice. The worker performs
deterministic SQL checks. It has no model calls, approval authority or direct
task mutation capability.

### Review before any activation

Keep dispatch off under the [release hold](RELEASE_READINESS.md). In an authorized
window, require the complete migration manifest and digest-pinned application
and Toolbox images. Use distinct private origins for the worker and both
Toolboxes. The worker entry point is `uvicorn pacetrellis.dispatch:app --app-dir /app/agents --host 0.0.0.0 --port 8080`.
Use the reviewed settings and pinned secret references with the worker-only
overrides from the renderer. Set both `TOOLBOX_URL` and `TOOLBOX_AUDIENCE` to
the dispatch Toolbox origin. Require zero minimum instances, at most two
worker instances and a 120-second worker timeout.

| Identity | Permitted path |
|---|---|
| `workflow-toolbox` | Private [dispatch manifest](../mcp_toolbox/dispatch.yaml) on port 5000. Only this service reads the pinned version of the dedicated secret. It receives the value as `DISPATCH_DB_PASSWORD`. |
| `workflow-runtime` | Invoke only the dispatch Toolbox, enqueue to the designated queue and act as `workflow-work` for task delivery. |
| `workflow-scan` | Scheduler OIDC identity for `POST /internal/scan` only. |
| `workflow-work` | Tasks OIDC identity for `POST /internal/work` only. |

The dedicated `DISPATCH_DB_USER` login must inherit only the non-login group
in the verified migration result (`dispatch_role`). New databases use
`pacetrellis_dispatch`. For an upgraded database that retains
`productivity_dispatch`, pass `--dispatch-role productivity_dispatch` to the
offline plan. Verify schema usage and execution of `dispatch_command`. Deny superuser, database creation, role creation and
replication privileges. Verify [SQL isolation](../setup/migrations/0016_dispatch_isolation.sql)
in both directions. Deny cross-Toolbox invocation and anonymous access.
[The worker](../pacetrellis/dispatch.py) requires the worker
origin as audience. Swapped callers, missing, expired or wrong-audience
tokens must fail before any operation.

The [dispatch command](../mcp_toolbox/dispatch.yaml) accepts `scan` with
`{"limit":10}` or `work` with `{"job_id":"<uuid>"}`. The job ID survives
redelivery. The worker looks up the job's server-side binding and never accepts
a run ID from a caller. In the database, `dispatch_jobs.workflow_id` stores a
specific `workflow_runs.run_id`. The metrics query reads it as
`workflow_run_id` and counts the subset `queued_workflow_jobs` inside
`queued_jobs`. Neither the snapshot nor the queue payload includes run IDs.

Keep the queue and Scheduler paused. Review a five-minute UTC scan with
`{"limit":10}`, two queue deliveries per second, four concurrent deliveries,
five attempts and 5–60 second backoff with three doublings. Only a separately
authorized worker revision may enable dispatch. Require a synthetic goal and
duplicate delivery check before considering queue resumption followed by
Scheduler resumption.

### Drain and reversal

1. Pause Scheduler, then the queue. Wait for in-flight work to finish.
2. Disable dispatch on every routed or tagged worker revision. Withdraw
   stale routes and tags. Keep the worker and dispatch Toolbox private at
   zero minimum instances. An assistant traffic rollback leaves both unchanged.
3. Reconcile queued, stale, denied and failed jobs, active goals and leases
   with [operator metrics](../setup/runtime_metrics.sql). Keep ambiguous goals
   paused until receipts agree.
4. After the final routing change, require the [shutdown drain record](SHUTDOWN.md#drain-record)
   for the exact revisions and paused triggers. Confirm zero in-flight calls
   and writes and reconcile leases before suspending the database.
5. Retain `WORKER_SERVICE_NAME`, `DISPATCH_QUEUE` and `DISPATCH_SCHEDULER_NAME`
   in the [shutdown inventory](SHUTDOWN.md) until verified absent. Preserve
   the schema and manual routes. Reconcile pending jobs before any restart.
