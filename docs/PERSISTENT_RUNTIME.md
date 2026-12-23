# Persistent runtime implementation and operations

Updated 22 December 2026. Start with the [current architecture](ARCHITECTURE.md) and [restarted delivery plan](IMPLEMENTATION_PHASES.md). See the [original audit](architecture/persistent-agents.md), [goal API](PERSISTENT_TASKS.md), [Phase 3 runbook & reversal procedure](PHASE_3_WORKFLOWS_DISPATCH.md), [Phases 6–12](RUNTIME_PHASES_6_12.md) and [release evidence](RELEASE_READINESS.md). Cloud execution remains disabled. The [enterprise release gates](IMPLEMENTATION_PHASES.md) still apply.

## What a learner can do

Choose existing tasks for lessons and a quiz. Set a deadline and check budget. Ask for a suggested plan and explicitly launch an ordered or parallel workflow. The worker reads task status, detects missing or overdue work, saves progress and records a notice when the result changes. Only a user command can approve the workflow's task update. A terminal goal has no next check.

A scheduled workflow child has one capability, `task_agent.observe_task_status`. It runs a deterministic database check with zero model calls. It checks completion and ownership. An explicitly requested goal review compares task progress with calendar conflicts. A study plan previews free slots before the deadline. Neither feature grades answers or establishes learning quality. Notes, Calendar and Analytics retain their interactive specialists. Calendar events can also feed watches. No external connectors, recursive launches, email or push delivery are enabled.

## Phase ledger

The phase ledger below describes the original runtime through 0022. The current manifest runs through 0038. See the [upgrade regression](../tests/test_upgrade_postgres.py) for the populated-database rehearsal.

| Phase | Implementation | Compatibility and local exit | Recovery |
|---|---|---|---|
| 0 | Membership policy in 0008, identity and tool guards, candidate smoke and promotion. | Negative access and release tests passed. Existing API names remain. | Retain previous digests and stop promotion on failed smoke. |
| 1 | 0010, `main.py`, `runtime_store.py`, `session_store.py`, `artifact_store.py`. ADK 1.40.0 services use private Toolbox. | The same user and session IDs in two tenants remain isolated. A fresh process reads its own history. Stale revisions and revocation fail in `test_session_postgres.py`. | Withdraw affected traffic. Preserve rows and quarantine ambiguous legacy sessions. |
| 2 | The 0009 task slice precedes 0011. `workflows.py` and `workflow_command` add a versioned graph, leases, receipts and a final join. | One graph per goal. Flat goals retain their API. Concurrent claims, cycles, missed responses, expiry and cancellation pass in `test_workflow_postgres.py` and `test_task_goal_postgres.py`. | Pause the parent. Read the last checkpoint and receipt before retry. |
| 3 | 0012, `dispatch.py`, private Toolbox scan and worker. Task changes wake due work. | Default off. `test_dispatch.py` simulates Google transport and OIDC. `test_dispatch_postgres.py` tests SQL redelivery and terminal stop. | Pause Scheduler and queue. Reconcile job UUID, generation and receipt. |
| 4 | 0013–0015, `memory_api.py`, `watch.py`, `skills.py`, `agent.py`. | No implicit writes or subscriptions. Tests cover scope, corrections, expiry, consolidation, opt-in, quiet hours, mute, unsubscribe and two pinned templates. | Stop scans, withdraw affected routes and keep prior versioned definitions. |
| 5 | `test_runtime_acceptance.py`, `test_runtime_evaluations.py`, `test_runtime_load.py`, `setup/runtime_metrics.sql`, `setup/runtime_monitoring.py`, `setup/dispatch_plan.py`. | Local scenario and duplicate tests must pass. Plans emit JSON offline. Live accuracy, capacity, alerting and restore objectives require separate evidence. | Keep triggers paused through recovery and reconciliation. |
| 6 | 0016, `Dockerfile.dispatch-toolbox`, `mcp_toolbox/dispatch.yaml`. | The dispatch group has a dedicated entry point. Test denial for the application role and inspect the offline IAM plan. | Pause triggers and isolate the worker. Keep the role separation. |
| 7 | 0017–0018, `action_api.py`, `review_api.py`. | Require an explicit approve or decline decision for specialist deletions and task status changes. Only complete, consistent reviews publish a recommendation. | Inspect decision receipts and expired leases before retrying. |
| 8 | 0019, `context_api.py`, `context_policy.py`. | Check note ownership, result limits and the optional embedding gate. | Disable context embeddings and retain lexical search. |
| 9 | 0020, `learning_api.py`. | Check deadlines, calendar conflicts, daylight saving transitions and partial capacity. | Withdraw previews without changing calendar entries. |
| 10 | 0021, `console_api.py`, `console/`. | Verify the data-free shell and bearer-protected overview separately. | Withdraw the console and keep the individual API routes available. |

## Current extensions

| Change | Contract |
|---|---|
| 0023–0025 | Queue delivery respects manual leases. Privileged erasure can target revoked memberships. Maintenance processes locked batches and adds to UTC daily totals. |
| 0026–0027 | The session service reads 16-event pages. `GET /api/console/tasks` pages 20 open owned tasks using `before_id`. |
| 0028 | An explicit UUID `Idempotency-Key` binds one authenticated task or note creation to a replay receipt. |
| 0029 | `POST /api/bookings/study` rechecks a previewed slot. Calendar chat creates a proposal. Read `GET /api/bookings`, then approve or decline one proposal with a fresh UUID key. [Exact booking protocol](ARCHITECTURE.md#b-plan-and-book-a-study-slot) |
| 0030 | [Invitations and sessions](IDENTITY.md) require live account, claim and membership checks. Interrupted issuance grants no access. |
| 0031 | [Tenant allowances](QUOTAS.md) serialize model and tool admission and reconcile late usage against the original day. |
| 0032 | `POST /api/creations` commits 1–32 task and note creates in order under a single UUID key. A changed request conflicts. |
| 0033 | [Maintenance](PRIVACY_MAINTENANCE.md) purges expired state in bounded transactions. Pending self-erasure after revocation requires a new authorized confirmation. |
| 0034 | [Calendar provenance](ARCHITECTURE.md#b-plan-and-book-a-study-slot) requires an explicit source zone and valid offset for legacy times. Recheck stale tasks and calendars before deciding. |
| 0035–0038 | [Offline hardening](OFFLINE_HARDENING.md) covers chat expiry, reporting authorization, versioned event review and bounded session summaries. |

## Runtime and trust boundaries

```mermaid
flowchart TD
  User["Authenticated request"] --> API["FastAPI identity and policy"]
  API --> Root["ADK supervisor"]
  Root --> Tools["Interactive specialists"]
  Root --> Suggest["Preferences and plan proposals"]
  API --> Command["Explicit goal and workflow commands"]
  Command --> MCP["Private Toolbox"]
  Tools --> MCP
  Suggest --> MCP
  MCP --> DB["PostgreSQL facts, leases and receipts"]
  Clock["Paused Scheduler"] --> Scan["Private scanner"]
  Scan --> DispatchMCP["Private dispatch Toolbox"]
  DispatchMCP --> DB
  Scan --> Queue["Cloud Tasks"]
  Queue --> Worker["Private task status worker"]
  Worker --> DispatchMCP
  DB --> Inbox["Owner inbox and checkpoints"]
```

The authenticated ADK service URI is `productivity://private`. App, subject, tenant and membership scope precede access to session state and artifacts. Session IDs use 1–128 ASCII letters, digits, hyphens or underscores. Apply 0038 before updating the ADK service. The list returns the newest 100 session summaries without state. An older active session is still accessible by ID.

The default history is the newest 64 matching events in append order over at most four 16-event reads. Set `GetSessionConfig.num_recent_events` to request up to 256. A timestamp alone retains the default limit. A window limits reads and leaves older events stored. A changed revision, failed page or cancelled read invalidates the partial result. Retry from the first page. Run the synthetic 4,096-event regression with `pytest -s` on a disposable database for local round trips, elapsed time and traced Python heap. Those observations include connection setup and tracing overhead.

App state stays private to the membership. Each session uses a revision marker and unique event IDs. Re-read on conflict. An old handle cannot append to a recreated session. Artifacts accept text or inline data up to 512 KiB of serialized part data. A `user:` filename shares data only across sessions within the membership.

Private operations are absent from model toolsets. The HTTP service verifies credentials and supplies IDs. The database checks active tenant, subject and membership in the transaction. SQL trusts the service's identity binding. Do not grant users direct Toolbox access. Migration 0016 revokes application access to `dispatch_command`. The `productivity_dispatch` group has no login and can invoke the bounded dispatch function. Provision a separate inheriting login only after review. Neither the assistant nor the worker should be able to call the other service’s Toolbox.

## Launch and execute

User routes require bearer authentication and a member, admin or owner in full mode. Use a fresh UUID in `Idempotency-Key` for each distinct create, launch, retry or goal command. Repeat the same key only with the identical request. Never send owner IDs, tenant IDs, status decisions or lease tokens.

| Endpoint | Input and result |
|---|---|
| `POST /api/task-goals` | See the [goal contract](PERSISTENT_TASKS.md). Persist one to 32 distinct owned task IDs in order. |
| `GET /api/skills` | Read the catalog, launch schema, permission and completion rule. The supervisor's `propose_task_plan` always returns `started=false`. |
| `POST /api/skills/launch` | Send `{"goal_id":"<uuid>","skill":"learning-sequence/v1"}` for a chain or use `parallel-review/v1` for pairs followed by the last task after all prerequisites. |
| `POST /api/workflows` | Explicit graph for a goal with no workflow yet. Example body `{"goal_id":"<uuid>","steps":[{"task_id":11},{"task_id":12,"depends_on":[11]}],"max_parallel":2,"max_attempts":3}`. Cycles, unknown parents and duplicates fail. |
| `GET /api/workflows/{run_id}` | Read version, state and step results. Read the parent for progress and notices. |
| `POST /api/workflows/{run_id}/advance` | Submit an empty body for one manual batch. Inspect the run before repeating. The flat `check-due` route skips attached graphs. |
| `POST /api/workflows/{run_id}/retry` | Send the current failed run version, e.g. `{"version":3}`. Up to two retries within the original budget. |
| `POST /api/task-goals/{goal_id}/commands` | Use the parent version to pause, resume or cancel. Propose an exact task, then approve using its approval UUID, current version and `MARK_TASK_DONE`. The five-minute decision expires on relevant changes. |

Since 0022, the first finish receipt for a nonterminal batch also refreshes the parent goal’s completed task IDs and blockers. A change invalidates outstanding goal approvals and publishes one notice. The claim already consumed a check. Only the final join can complete the goal.

A stale version or conflicting key requires a fresh read. Transport can fail after commit. Reuse the key and inspect persisted state. A terminal workflow cannot be restarted by replaying an old delivery.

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

Each run has a UUID and a unique goal ID. A step uses run and task IDs, dependency IDs, position, attempts, lease and output. A batch selects up to four independent steps together. Execution uses database facts without parallel model processes. A lease expires after 30 seconds. A crash consumes the check. Expired leases use backoff and jitter, with one to five attempts. A recoverable worker failure pauses the goal. Exhausted retries or budget cause terminal failure. Manual and scheduled claims share the same goal counter. Completion rechecks all facts and requires the graph join. Later task changes do not reopen terminal goals.

An index enforces one queued delivery per goal. A scan requests 1–20 envelopes, default 10. The database retains long-range schedules. Reissue uses the same UUID, exponential delay and jitter. Five failed submission windows pause the matching active goal. A name collision never proves completion. Queue payloads contain only `job_id`. Before introducing external actions, persist an intent and destination reference and reconcile uncertain results before sending again.

## Decisions, reviews and study planning

In **Approvals**, review the title, task or target IDs, and exact time before confirming. Keyboard focus starts on **Go back**. Closing the dialog sends nothing. After a decision the console checks the returned ID, state and original details against what you saw. An approved booking must include a positive event ID. A decline must leave the event ID empty.

If a reply is lost or cannot be verified, check your inbox and calendar. The console only repeats a request when you explicitly submit it again. An identical decision in the same signed-in tab reuses its key until verified. Another tab has its own keys. A stale decision, including one already handled elsewhere, clears the affected controls. Select **Refresh** and review the current proposal before deciding again.

In authenticated full mode, open `/console` over HTTPS or on loopback. The shell and its two static assets contain no user data. Cloud Run ingress and IAM restrictions still apply. Sign in with your Identity Platform email and password. A new member supplies their invitation ID once. The same-origin `POST /auth/sign-in` exchange requires server-side configuration of `IDENTITY_PLATFORM_WEB_API_KEY`. Leave that setting empty for local work and use the synthetic browser fixtures.

The console holds both tokens in page memory. Within 30 seconds of expiry, the next request first rotates the credentials through `POST /auth/refresh` and checks the tenant and subject. Idle expiry, failed refresh, access denial, sign-out and page unload clear the workspace and abort pending requests. Sign-out ends this browser session locally. Account revocation is an independent administrative operation. An aborted request may already have committed, so inspect the workspace before repeating a change. `GET /api/console/overview` returns at most 100 owner-scoped goals.

Use **Send** or **Ctrl/⌘ + Enter** to ask the assistant. On first use the browser creates a session under the verified ADK user path. It sends each turn to `POST /run_sse` with a UUID operation key, displays progress, and renders only the final model text. An interrupted turn keeps its key for an identical retry in the same page. This key protects supported creation receipts. It does not guarantee that the model executes only once. The stream has a 120-second timeout and a 1 MiB limit. The browser refreshes the inbox after a complete answer. Booking still requires a separate decision on the exact slot.

| Endpoint | Request and effect |
|---|---|
| `GET /api/approvals` | Inspect pending specialist proposals for task status changes or deletion of tasks, notes and calendar events. A separate booking decision is required for calendar creation. Authenticated task and note creation uses receipts. The workflow's goal command approval is separate. |
| `GET /api/bookings/legacy` | Select **Review missing time zones** in the Approvals sidebar to load your unzoned events. Older pages use `before_id`. Opening the workspace does not request this list. |
| `POST /api/bookings/legacy/{event_id}/resolve` | Enter the original IANA zone and explicit UTC offset. Review the event version, wall time, offset and UTC instant. For repeated hours, the offset selects the occurrence. Leave an unknown zone or nonexistent time unresolved. The console sends the displayed `version`, `timezone`, `start` and `confirmation` set to `CONFIRM_TIMEZONE`. If the version changed, reopen the event and review the new details. Preview schedules again after resolving an event. |
| `POST /api/approvals/{approval_id}/approve` or `/decline` | Supply a UUID `Idempotency-Key` and the corresponding `{"confirmation":"APPROVE"}` or `{"confirmation":"DECLINE"}`. A five-minute proposal binds exact target versions. An edited target invalidates approval. A chat reply cannot execute a proposal. |
| `POST /api/reviews` | Send `{"goal_id":"<uuid>"}` with a UUID `Idempotency-Key`. Read the result at `GET /api/reviews/{review_id}`. |
| `POST /api/reviews/{review_id}/advance` or `/cancel` | Send an empty body. Advance requests task and calendar observations under a 30-second lease. Three attempts are available. Inspect state after a timeout. Start a fresh review if the result is stale. |
| `POST /api/context/search` | Send `{"query":"revision","limit":5}` for lexical results from owned notes. The limit is 1–10. Request `"semantic":true` only with operator-approved `ENABLE_CONTEXT_EMBEDDINGS=true`. Treat excerpts as untrusted evidence. Snippets included in ADK chat can remain in session history until expiry or deletion. |
| `POST /api/learning/plan` | Send `{"goal_id":"<uuid>","minutes_per_task":45,"daily_limit":3}`. For an active goal, preview up to 30 local calendar days within the deadline, using confirmed preferences or UTC and 09:00–18:00 by default. Check missing and unscheduled IDs. No events are booked. |

## Memory, watches and retention

| Control | Behavior |
|---|---|
| `GET /api/memories` | Export unexpired values and provenance. ADK `load_memory` retrieves only relevant confirmed values. |
| `PUT /api/memories/{topic}` | For `timezone`, send `{"value":"Asia/Kolkata","version":0,"confirmation":"SAVE_MEMORY","ttl_days":30}`. Use the returned version for corrections. Other keys are `language`, `time_format` and `work_hours`. TTL is 1–90 days. |
| Observation | `RECORD_OBSERVATION` records typed evidence. Three matching UTC days can become an inference during a scan. It stays outside model retrieval pending explicit confirmation. |
| `DELETE /api/memories/{topic}` | Send the current version and `"confirmation":"FORGET_MEMORY"`. This removes the preference and derived evidence. Prior replies may remain in chat history until session deletion or expiry. |
| `PUT /api/watches/{source}` | Use `task` or `calendar`. Send `{"confirmation":"SUBSCRIBE","timezone":"Asia/Kolkata","quiet_start":"22:00","quiet_end":"07:00","muted":false}`. Quiet hours are an optional pair and defer delivery. Mute discards pending and future events while muted. |
| `GET /api/watches` and `GET /api/watches/inbox` | Read subscriptions and up to 50 delivered notices. Non-synthetic task completions, calendar additions and deletions qualify. Event IDs deduplicate watches. Goal notices have a separate scope and use goal versions. |
| `DELETE /api/watches/{source}` | Drop the subscription and inbox records. Revocation also clears watches. |

After migration 0035, only the privacy job expires chat records. The scanner still cleans up finished jobs on idle scans. The 30-day horizon applies to inactive chat state, artifact versions, finished jobs and watch events. Terminal goals are eligible after 90 days. See [receipt limits](PRIVACY_MAINTENANCE.md). Active and paused goals can outlive that window. Expired memory is excluded on read. Cleanup may lag during suspension. Membership erasure cascades through the runtime. Backup deletion, audit retention and the replay horizon require operator sign-off.

## Offline verification

Use an empty disposable cluster and the [local prerequisites](PERSISTENT_TASKS.md). Never point the test role at a shared instance. The fixture creates and drops databases and roles. Vector and embedding calls use test substitutes. Identity and network transport are simulated. The restart scenario starts another Python process against persisted state.

```powershell
python -m pytest -ra
python -m pytest --no-cov -s tests/test_runtime_load.py tests/test_runtime_evaluations.py
python setup/evaluate_contracts.py
python -m setup.phase3_validate
python -m setup.dispatch_plan --project test-project --region us-central1 --url https://worker.example.run.app --toolbox-url https://toolbox.example.run.app --dispatch-toolbox-url https://dispatch-toolbox.example.run.app
python -m setup.runtime_monitoring --service workflow-dispatch --queue workflow --region us-central1
```

The [22 routing and tool cases](EVALUATION.md) validate the manifest, expected decisions and evidence requirements. Real model outputs require a captured results file for `evaluate_contracts.py --results`. The SQL scenarios check task evidence, permission failures, approval replay, progress and notices at each step. The labelled preference dataset measures topic selection only. A deterministic pass cannot establish production model accuracy or user satisfaction.

## Operations and recovery

1. **Review before activation.** Obtain approval for billing, infrastructure, permissions, secrets and release. Verify cloud suspension. Pin images by digest, test checksums and exercise the actual Toolbox version against an isolated AlloyDB copy. Confirm revocation, deletion and backup policy. Restrict ingress and avoid anonymous access on first deployment.
2. **Prepare in order.** Review the JSON from `setup.dispatch_plan`. Apply the approved migration sequence. Verify application denial at the dispatch entry point. Deploy the compatible application and dispatch Toolboxes at distinct private origins. Use a third origin for the worker. Configure only the dispatch Toolbox with the separate `DISPATCH_DB_USER` login and a pinned `DISPATCH_DB_PASSWORD` secret version. Deploy the authenticated assistant and separate worker. Keep `ENABLE_WORKFLOW_DISPATCH=false` on the assistant. The worker uses the same image with `uvicorn productivity_intelligence.dispatch:app --app-dir /app/agents --host 0.0.0.0 --port 8080`. Its base environment needs the application's validated settings. Keep both triggers paused.
3. **Check identities.** Require separate Scheduler and Tasks callers with worker invocation rights. Both use the worker origin as audience. Only Scheduler may POST `/internal/scan`, and only Tasks may POST `/internal/work`. The worker runtime must invoke only the dispatch Toolbox, enqueue on one queue and act as the Tasks caller. Verify service agents, token issuance and forwarding through Cloud Run on an isolated canary. Confirm denial on swapped identities, expired tokens and public endpoints.
4. **Canary.** After approval, enable dispatch only on the private worker. Exercise a synthetic goal and a duplicate job before broad traffic. Begin with the reviewed five-minute UTC schedule, two deliveries per second and four concurrent dispatches. Validate queue age, failures, duplicate counts, p95 latency and inbox contents. Pause on unexpected access, duplicate effects, unbounded backlog or lost receipts.
5. **Observe.** Review `setup.runtime_monitoring` JSON before creating metrics and a dashboard. `setup/runtime_metrics.sql` is a read-only query for an authorized operator. It reports current counts, queue age, reissues, delivery-to-result and approval p95 and notice volume. Null percentiles indicate absent samples. Use request IDs, operation, agent, job status and elapsed time. Keep names, content, approval data, job IDs and credentials out of metric labels. Distributed tracing through deployed providers and alert delivery require separate verification.
6. **Budget.** Interactive limits include 24 tool reservations and two identical recognized reads. Defaults are 12 model calls, 120 seconds and 65,536 reported tokens per request shared across the supervisor and specialists. Configure both `MODEL_INPUT_USD_PER_MILLION` and `MODEL_OUTPUT_USD_PER_MILLION` to estimate cost. `AGENT_MAX_COST_USD` is optional. Limits stop the next call. In-flight calls, retries or missing usage data can cause overshoot. These settings do not cap the cloud bill.
7. **Suspend or roll back.** Pause Scheduler, pause the queue and wait for in-flight work. Disable the worker before suspending its database. Revert assistant, worker and Toolbox independently to compatible revisions. Keep additive tables. Never replay a migration using an older manifest or edit an applied checksum. Pause affected goals and inspect receipts on uncertain outcomes.
8. **Recover.** Follow the gated `setup/dr_drill.sh` process. Capture a recovery point and restore in isolation. Keep triggers disabled. Compare membership, revocations, erasures, goal versions, approvals, job states, task facts and pending notices against the recovery point. Reapply approved revocations and erasures before access. Invalidate uncertain approvals and reconcile post-backup actions before redelivery. Run a synthetic scenario with fresh identities. Compare actual recovery time and lost-write interval to the 900-second RTO and 300-second RPO targets. Obtain cutover approval. Resume worker, queue and then Scheduler while monitoring replay.

## Remaining release gates

| Priority | Decision or test | Required evidence |
|---|---|---|
| P0 | Isolate first deployment and private services. Review the two Toolbox services’ separate privileges, user identity propagation, authentication and rollback for each image. | A synthetic user can retrieve only their data. Cross-tenant access, forged service tokens and direct public requests all fail. Candidate traffic can be withdrawn independently. |
| P0 | Rehearse upgrade, erasure, backup restore, secret and dependency scans, and image builds in CI. | Reviewed scan output, verified digests, repeatable no-op migration pass, measured RTO and RPO, and proof that revocations survive recovery. |
| P1 | Verify traces and dashboards in a private canary. ADK supplies model and specialist spans. `runtime_tracing.py` adds request, Toolbox and dispatch spans. Only W3C traceparent crosses the queue as a tracing header. | In-memory trace tests verify correlation and exception redaction. Inspect actual provider spans for sensitive content before enabling an exporter. Verify alert routing and synthetic redelivery. |
| P1 | Collect representative labelled quality and load results. | Capture real agent routing, tool choice and grounding. Compare inbox relevance with human labels. Measure sustained throughput and queue delay under retries. |
| P2 | Extend background execution beyond owned task facts. | Specify one bounded capability and a reconciliation rule per specialist. Rehearse new approval, cancellation and privacy cases before enabling writes. |

No live model quality, cloud queue, OIDC forwarding, AlloyDB rehearsal, image scan, production throughput, restore time or recovery point was measured by the local suite. The dispatch and monitoring plans are offline only.

### Local recovery evidence

[Dispatch recovery](../tests/test_dispatch_recovery_postgres.py) runs the HTTP handlers against PostgreSQL with a synthetic queue. A limit of four drains nine completed goals in three successful waves after a rate limit and a lost enqueue response. Replayed deliveries preserve one check and one completion notification per goal. Three idle scans perform zero queue writes or model calls. This leaves provider task retention, IAM and live throughput unverified.
