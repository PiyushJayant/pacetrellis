# Productivity Intelligence Platform architecture

**22 December 2026 · Merged baseline [e50cfcd](https://github.com/PiyushJayant/productivity-intelligence-platform/commit/e50cfcd11f12d02b4c8c56b829f94b7194a58dc9) · Migrations through 0038**

This is the current implementation map. The [delivery plan](IMPLEMENTATION_PHASES.md) defines the order of work. The [evidence ledger](RELEASE_READINESS.md) separates local verification from deployment. The [original six-pattern study](architecture/persistent-agents.md) describes intake at `b8cffee` and is historical.

## 1. Product and boundaries

A learner can turn owned tasks into a goal, search notes, preview a study schedule, and decide whether to book a proposed slot. The assistant can also summarize personal activity and monitor completion against a deadline. A check observes task state. The system does not grade submitted work. Calendar writes affect the application's `events` table. External calendar synchronization, email and push delivery have no implementation in this path.

| Surface | Entry and composition | Authority |
|---|---|---|
| Conversation | [main.py](../main.py) builds the ADK FastAPI application. [agent.py](../productivity_intelligence/agent.py) constructs `root_agent` with the available specialists. `/run` and `/run_sse` carry user input. | Model output can propose a change. Deterministic callbacks and database functions decide what runs. |
| Goal workspace | [console_api.py](../productivity_intelligence/console_api.py) serves `/console`, a bounded overview and a paged task picker. [console.js](../productivity_intelligence/console/console.js) handles decisions and clears state at sign-out. | Authenticated full mode. Same-origin password sign-in and refresh. Credentials stay in page memory. Sign-out aborts the stream and clears local state. Static assets contain no user records. |
| Background processing | [dispatch.py](../productivity_intelligence/dispatch.py) exposes a separate ASGI application. [dispatch_plan.py](../setup/dispatch_plan.py) describes the private service, paused queue and scheduler. | A worker can observe task progress. It has no interactive tool inventory or authority to approve. Deployment and OIDC forwarding require live verification. |
| Reporting | [analytics_tools.py](../productivity_intelligence/analytics_tools.py) exposes `get_productivity_trends`. [analytics_contract.py](../productivity_intelligence/analytics_contract.py) validates the projection. | Dates and grain are model inputs. Tenant, subject and provider settings come from trusted context. |
| Operations | [phase5.sh](../setup/phase5.sh), [deploy.sh](../setup/deploy.sh), [migrate.py](../setup/migrate.py), [privacy_job.py](../setup/privacy_job.py) | Separate operators, credentials and database roles. Offline plans never authorize a cloud mutation. |

## 2. System topology

The application is a modular Python service with a separately runnable worker and dedicated maintenance jobs. Google ADK coordinates short conversations. PostgreSQL functions coordinate durable state transitions under row locks. Queue delivery is at least once. An acknowledgement can be lost independently of the database commit.

```mermaid
flowchart TD
    UI["Console and API clients"] --> API["FastAPI and identity middleware"]
    API --> ID["Identity Platform verification"]
    API --> ADK["ADK supervisor and specialists"]
    ADK --> Model["Gemini on Vertex AI"]
    ADK --> Rules["Tool policy and approvals"]
    Rules --> MCP["Private application Toolbox"]
    API --> MCP
    MCP --> PG[("AlloyDB")]
    ADK --> Reports["Fixed analytics tool"]
    Reports --> BQ["BigQuery"]
    BQ -->|Federation| PG
    PG -. optional CDC .-> Native[("Pseudonymous event counts source")]
    Native -. native TVF .-> BQ
    Cron["Cloud Scheduler"] -. scan .-> Worker["Private dispatch service"]
    Worker --> DMCP["Dispatch Toolbox"]
    DMCP --> PG
    Worker -->|Enqueue| Queue["Cloud Tasks"]
    Queue -->|Deliver| Worker
    Job["Migration and privacy jobs"] --> PG
```

The queue and CDC edges describe optional integrations. A diagram edge does not imply a deployed resource. [Dockerfile](../Dockerfile) packages one assistant app. [Dockerfile.toolbox](../Dockerfile.toolbox), [Dockerfile.dispatch-toolbox](../Dockerfile.dispatch-toolbox) and [Dockerfile.migrate](../Dockerfile.migrate) have distinct entry points. The worker reuses the assistant image with `uvicorn productivity_intelligence.dispatch:app`. Review [the dispatch plan](../setup/dispatch_plan.py) for the image's `--app-dir` and private principals.

### Boot and dependencies

| Layer | Implemented behavior | Evidence |
|---|---|---|
| Build | CPython 3.15 is the release target. CI also checks 3.11–3.14 with PostgreSQL 16. Local rehearsal can use a disposable PostgreSQL 18 instance. Google ADK 1.40.0, Toolbox Core 1.0.0, OpenTelemetry API 1.45.2, BigQuery 3.35.1 and Uvicorn 0.35.0 are direct pins. | [CI](../.github/workflows/ci.yml), [runtime pins](../requirements.txt), [developer pins](../requirements-dev.txt), [environment check](../setup/verify_environment.py) |
| Configuration | [config.py](../productivity_intelligence/config.py) loads settings at import. [common.sh](../setup/common.sh) validates deployment configuration. Use [.env.example](../.env.example) for names and defaults. Keep the actual environment file private. | [test_config.py](../tests/test_config.py), [test_repository_contracts.py](../tests/test_repository_contracts.py) |
| Capabilities | `APP_MODE=prototype` expects analytics only. Full mode expects task, notes, calendar and analytics. Eager import populates `capabilities`. `/healthz` is liveness. `/readyz` checks registered agents and cannot prove provider availability. | [main.py](../main.py), [status.py](../productivity_intelligence/status.py), [test_health.py](../tests/test_health.py) |
| Identity modes | Identity Platform mode registers private ADK storage and removes development routes. Full authenticated mode adds the goal, console and decision APIs. Disabled mode is a shared demo identity with local ADK storage. Both production configuration switches forbid demo authentication. | [identity.py](../productivity_intelligence/identity.py), [runtime_store.py](../productivity_intelligence/runtime_store.py), [main.py](../main.py) |

## 3. Identity, ownership and policy

1. [identity.py](../productivity_intelligence/identity.py) verifies a bearer token, issuer, audience and tenant claim. `derive_subject_id` binds the issuer and external ID. `identity_middleware` checks active membership on protected requests. Identity-provider roles do not override the live membership.
2. `_adk_input_allowed` rejects foreign user/session paths, duplicate field aliases, supplied history, state changes and client-authored tool responses. The request context supplies the tenant, subject and analytics tokens.
3. [tools.py](../productivity_intelligence/tools.py) validates the remote inventory and the remaining public arguments after binding. [tools.yaml](../mcp_toolbox/tools.yaml) scopes the 15 specialist statements. The 12 non-create operations require both tenant and creator. The three creates have server-bound identities. Private command tools remain outside the model inventory.
4. [runtime_store.py](../productivity_intelligence/runtime_store.py) routes fixed operation prefixes to private commands. [0010_runtime.sql](../setup/migrations/0010_runtime.sql) locks active tenant, subject and membership during `runtime_role`. [0016_dispatch_isolation.sql](../setup/migrations/0016_dispatch_isolation.sql) separates the dispatcher. Direct database privileges remain a trust boundary. The application role has operational table grants, so the application and Toolbox must remain private and reviewed.

| Principal | Permitted examples | Limits and evidence |
|---|---|---|
| Owner | Manage members including privileged roles, operate on own records, submit eligible erasure requests | Another active enabled owner must survive demotion, revocation or removal. [0008_membership_policy.sql](../setup/migrations/0008_membership_policy.sql), [0024_revoked_erasure.sql](../setup/migrations/0024_revoked_erasure.sql) |
| Admin | Manage ordinary members and viewers, request eligible erasures, use own workspace | Cannot grant or modify owner/admin roles or target them for erasure. [tenant_admin.py](../productivity_intelligence/tenant_admin.py), [test_membership_postgres.py](../tests/test_membership_postgres.py) |
| Member | Manage own tasks, notes, bookings and goals, approve own proposals and request self-erasure | No authority over a peer's records. [test_release_postgres.py](../tests/test_release_postgres.py), [test_booking_postgres.py](../tests/test_booking_postgres.py) |
| Viewer | Eligible personal read operations and own privacy requests | Writer-only goals, console data and decisions reject viewer access. [test_console_api.py](../tests/test_console_api.py), [test_action_api.py](../tests/test_action_api.py) |
| Revoked or disabled | No authenticated work | An active privileged actor can request erasure of that existing membership without reactivation. The privacy job checks actor authority again. [privacy_api.py](../productivity_intelligence/privacy_api.py), [0024](../setup/migrations/0024_revoked_erasure.sql) |
| Service principals | Dispatch, privacy, analytics and migration each use different grants | [dispatch.yaml](../mcp_toolbox/dispatch.yaml), [migrate.py](../setup/migrate.py), [SECURITY.md](../SECURITY.md) |

Provisioning a database member through `/api/tenant/members` does not issue their Identity Platform claim. [identity_setup.py](../setup/identity_setup.py) handles the bootstrap account. [Invitation acceptance and sign-in](IDENTITY.md) use a provider adapter and [0030](../setup/migrations/0030_membership_invitations.sql). A membership binding, role and time of authentication must agree with the live grant. Claims alone cannot activate an invitation.

## 4. Data and state

| Domain | Source of truth and relationships | Recovery and retention |
|---|---|---|
| Personal data | [alloydb_schema.sql](../setup/alloydb_schema.sql) links `subjects` to `tenants` through `tenant_memberships`. `tasks`, `notes` and `events` store `tenant_id` and `created_by_subject_id`. Tasks track due date, exact due time and status. | New consented events retain `starts_at` and `event_timezone` plus wall time. Legacy rows lack sufficient evidence for automatic backfill. [0029_calendar_bookings.sql](../setup/migrations/0029_calendar_bookings.sql) |
| Chat and files | [0010](../setup/migrations/0010_runtime.sql) persists `chat_sessions`, `chat_events`, `chat_state` and `chat_artifacts`. [session_store.py](../productivity_intelligence/session_store.py) reads up to 16 events per page using a version cursor. | [0026](../setup/migrations/0026_session_pages.sql) supports time and recent-event filters, checks revision on each page and preserves the previous read contract. The service loads the latest 64 matching events by default, including timestamp-only filters. Explicit windows up to 256 retain append order. Larger requests fail before storage access. [0038](../setup/migrations/0038_session_summaries.sql) indexes the 100 most recently updated summaries and excludes state from that projection. Older sessions remain readable by ID. The previous SQL read operations remain available during rollout. A 30-day read cutoff does not guarantee physical deletion. |
| Goal and workflow | [0009](../setup/migrations/0009_task_goals.sql) stores the goal, ordered IDs, version, check budget, lease, next check and receipts. [0011](../setup/migrations/0011_workflows.sql) stores dependency edges, step state and finish receipts. | Missing tasks become blockers. [0022](../setup/migrations/0022_workflow_progress.sql) refreshes progress on the first finish receipt. [0023](../setup/migrations/0023_workflow_dispatch.sql) defers queue work during an active manual lease or retry delay. |
| Decisions and replay | [0017](../setup/migrations/0017_action_approvals.sql) records exact targets and row revisions. [0028](../setup/migrations/0028_create_receipts.sql) binds tenant, owner, UUID, operation and input fingerprint. [0029](../setup/migrations/0029_calendar_bookings.sql) stores proposals and calendar revisions. | A create receipt can outlive the source record and returns its original ID. Approval and booking cleanup is bounded on subsequent proposals. Membership deletion cascades owner-scoped receipts. |
| Personalization | [0013](../setup/migrations/0013_memory.sql) stores typed preference records and provenance. [0014](../setup/migrations/0014_watch.sql) stores opt-in watch state. [0015](../setup/migrations/0015_skills.sql) adds fixed workflow templates and maintenance. | [memory_api.py](../productivity_intelligence/memory_api.py) separates user-confirmed values from observations. [watch.py](../productivity_intelligence/watch.py) implements mute, quiet hours and inbox reads. |
| Reporting | The activity ledger records classified events. [0006](../setup/migrations/0006_cdc_export_contract.sql) exposes pseudonymous dimensions without free text or entity IDs. | [0025](../setup/migrations/0025_bounded_retention.sql) atomically rolls up deleted, nonsynthetic events per UTC day, tenant, topic and type. Rollups do not support personal history reconstruction. |

There is no additional Redis cache in these paths. Request budgets, SDK clients and access-token refresh state live in process. Session history, workflow progress and authoritative receipts survive a process restart in authenticated storage. The optional transport queue carries a job ID, never the authoritative goal record. See [google_auth_headers.py](../productivity_intelligence/google_auth_headers.py), [context_policy.py](../productivity_intelligence/context_policy.py) and [dispatch.py](../productivity_intelligence/dispatch.py).

## 5. Execution contracts

### A. Create a task or note

| Step | Implementation and invariant |
|---|---|
| Start | `POST /run` or `POST /run_sse` can carry one UUID `Idempotency-Key`. [identity_middleware](../productivity_intelligence/identity.py) rejects ambiguous headers and creates a request namespace. |
| Route | [agent.py](../productivity_intelligence/agent.py) selects the specialist. [context_policy.py](../productivity_intelligence/context_policy.py) reserves a tool call. [action_api.py](../productivity_intelligence/action_api.py) validates typed input before the raw tool could run. |
| Commit | `create_command` in [0028](../setup/migrations/0028_create_receipts.sql) locks the owner/key, checks the payload fingerprint and commits the record and receipt together. The note path calls `google_ml.embedding`. A failed or uncertain response cannot fall through to another insert. |
| Replay | The same key and payload resolve to the original ID even after deletion. Changed input conflicts. One explicit key permits **one** task or note. A multi-item conversation can partially commit. Without the header, deduplication covers identical calls during that one request. [API tests](../tests/test_create_api.py), [SQL tests](../tests/test_create_receipts_postgres.py) |

[POST /api/creations](../productivity_intelligence/action_api.py) accepts a UUID `Idempotency-Key` and an ordered `items` array. Each of 1–32 entries supplies `operation` (`create_task` or `create_note`) and `args` in the existing create format. The database limits the normalized array to 512 KiB. [0032](../setup/migrations/0032_bulk_creates.sql) shares the single-create key namespace, validates each item and commits one receipt with ordered IDs. Equal items at different positions intentionally create separate records. Any invalid item rolls back the entire database transaction. External embedding calls can still incur cost even on rollback. On uncertain responses, retry the same key and ordered input. A changed order or value returns 409. Use this explicit endpoint for atomic multi-item work. Independent conversational tool calls remain separate transactions.

Authenticated specialist deletes and status changes instead go through `action_propose`, the `/api/approvals` inbox and a separate decision bound to IDs, revisions and an expiry. Goal-specific task completion retains its separate versioned protocol in [task_goals.py](../productivity_intelligence/task_goals.py). Demo deletion relies on [guardrails.py](../productivity_intelligence/guardrails.py).

### B. Plan and book a study slot

```mermaid
sequenceDiagram
    participant U as Learner
    participant C as Console
    participant A as FastAPI
    participant D as AlloyDB
    U->>C: Preview goal
    C->>A: POST /api/learning/plan
    A->>D: learning_inputs
    D-->>A: Owned tasks, preferences and busy intervals
    A-->>C: Candidate slots and blockers
    U->>C: Propose one slot
    C->>A: POST /api/bookings/study
    A->>D: Recompute and save a pending proposal
    U->>C: Review title, zone, instant and duration
    C->>A: Approve with UUID key or decline
    A->>D: Recheck membership, version, conflicts and expiry
    alt Valid approval
        D-->>A: Commit event and receipt
    else Changed or expired
        D-->>A: Reject without a calendar write
    end
    A-->>C: Decision or refresh required
```

- [console_api.py](../productivity_intelligence/console_api.py) and [0027](../setup/migrations/0027_console_tasks.sql) return up to 20 unfinished owned tasks per cursor page. [console.js](../productivity_intelligence/console/console.js) preserves the user's chosen order across pages and supports manual IDs.
- [learning_api.py](../productivity_intelligence/learning_api.py) computes real-minute slots across up to 30 local dates, up to the deadline. It rejects oversized snapshots, excludes overlaps and splits at clock changes. Confirmed hours and timezone take precedence, with 09:00–18:00 UTC as the fallback.
- [booking_api.py](../productivity_intelligence/booking_api.py) recomputes a selected study slot. For chat, `propose_event` uses the same `DEFAULT_TIMEZONE` as [date_tools.py](../productivity_intelligence/date_tools.py) and rejects ambiguous or nonexistent local times. A proposal expires in five minutes. `GET /api/bookings` returns pending proposals.
- Approval requires `POST /api/bookings/{booking_id}/approve` with a UUID `Idempotency-Key` and `{"confirmation":"BOOK_EVENT"}`. Decline uses `/decline` with `DECLINE`. [0029](../setup/migrations/0029_calendar_bookings.sql) serializes decisions per owner. Any intervening calendar write invalidates the old revision, even if the change is later undone. Approving one proposal therefore invalidates others from the older revision. Preview again before booking another slot.
- [test_booking_api.py](../tests/test_booking_api.py) drives the preview, offer, approve and lost-response retry through the SQL command. [test_booking_postgres.py](../tests/test_booking_postgres.py) checks concurrency, ownership, preference changes and replay. No external calendar provider is called.

[0034](../setup/migrations/0034_calendar_provenance.sql) leaves original wall times intact. For any unresolved event that could overlap the planning window, the legacy SQL projection includes an unresolved flag. The planner returns 409 and new proposals that could overlap are rejected in SQL. Owners can page `GET /api/bookings/legacy` by ID and confirm the original IANA zone and offset using `POST /api/bookings/legacy/{event_id}/resolve`. A gap has no valid offset. For a repeated hour the chosen offset identifies the occurrence. Unknown sources stay unresolved. [0037](../setup/migrations/0037_calendar_review.sql) requires the displayed event version with that request. Source edits and undo invalidate it under the same row lock. Confirmation is idempotent for the same version, instant and zone. Apply SQL before updating the assistant and reload older console tabs. An older client cannot resolve a time until refreshed. A task edit also invalidates pending calendar decisions for the affected owner when that task has a pending study proposal, even after an undo.

[The combined regression](../tests/test_learning_journey.py) fixes the planner clock at Monday 7 January 2030, 08:00 Asia/Kolkata. The learner finds their sharding notes, links three exercises, previews 09:00 and approves one event. Another tenant and a peer see no notes or bookings. Replaying the decision returns the original receipt. Revocation blocks the next approval. The test uses the HTTP routes and application-role SQL with synthetic principals. A separate [worker suite](../tests/test_dispatch_postgres.py) covers contention and cancellation.

### C. Resume a goal after interruption

1. [task_goals.py](../productivity_intelligence/task_goals.py) creates a goal from 1–32 owned tasks with 1–1,000 checks and a 60–86,400 second interval. [skills.py](../productivity_intelligence/skills.py) suggests or launches pinned definitions. [workflows.py](../productivity_intelligence/workflows.py) accepts acyclic dependency plans with at most four parallel steps.
2. `POST /api/workflows/{run_id}/advance` claims one bounded batch. A manual claim and an already queued delivery can overlap. [0023](../setup/migrations/0023_workflow_dispatch.sql) checks the step lease before enforcing queue exhaustion. The live claim can finish the last check without a competing delivery failing its parent.
3. With authorized scheduling, `/internal/scan` takes a bounded outbox batch and enqueues job UUIDs. `/internal/work` validates its dedicated OIDC principal, loads the job, checks generation and observes facts. Retryable work is redelivered. Duplicate deliveries cannot charge the same completed work twice. [dispatch.py](../productivity_intelligence/dispatch.py), [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py)
4. The dependency join can complete the goal. Changed facts produce a new checkpoint and notice. A terminal goal stops polling. [test_runtime_acceptance.py](../tests/test_runtime_acceptance.py) exercises restart, a competing delivery and duplicate finish handling. Scheduler and queue stay paused by default.

### D. Retrieve evidence and report trends

[context_api.py](../productivity_intelligence/context_api.py) and [0019](../setup/migrations/0019_context_search.sql) limit note evidence by owner and treat excerpts as untrusted. `ENABLE_CONTEXT_EMBEDDINGS` governs optional semantic context requests. The Notes specialist has a separate semantic search and embedding-on-create path, so that setting alone cannot disable all embedding use. [review_api.py](../productivity_intelligence/review_api.py) combines leased task and calendar observations. Reviews can become stale independently of an event proposal.

| Reporting path | Supported semantics | Change control |
|---|---|---|
| Federated v2, default | [bigquery_setup.py](../setup/bigquery_setup.py) filters by tenant and subject before aggregation. Apply [0036](../setup/migrations/0036_reporting_authority.sql) before regenerating the federated procedure. Its boolean check excludes disabled subjects even with an active membership and grants no subject table access. Counts events and computes the latest status of tasks created in a bucket through the report end. | Use [analytics_contract.py](../productivity_intelligence/analytics_contract.py) to reject older, unmarked results, wrong timezones, duplicate periods and inconsistent counts. |
| Native v3, optional | [native_bigquery_setup.py](../setup/native_bigquery_setup.py) uses HMAC scope and the same reporting timezone. It supports event counts only. A completed event can concern an older task. | [cdc_reconcile.py](../setup/cdc_reconcile.py) compares four personal daily counts. Its schema 2 evidence is scoped and expires after 24 hours. `CDC_ACCEPT_COUNTS_ONLY=true` additionally acknowledges the absence of cohort metrics. |
| Privacy maintenance | [privacy_job.py](../setup/privacy_job.py) bounds purge and tokenization separately. [0025](../setup/migrations/0025_bounded_retention.sql) uses locked batches and additive upserts. | The configured reporting maximum cannot extend raw retention. A partial starting day is rejected. Old deleted facts cannot repair earlier totals. Validate throughput against ingestion. |

[Privacy maintenance](PRIVACY_MAINTENANCE.md) drains expired state in bounded transactions. Retain creation and bulk receipts for at least 720 elapsed hours, and ordinary action and calendar decisions for 720 hours after expiry, subject to erasure and loss of authority. After the supported window a purged key can create a new effect. Reconcile against stored records before resubmission. A revoked self-request needs a fresh authorized decision. The operator never reactivates the requester to erase data.

## 6. Limits, observability and release

- [context_policy.py](../productivity_intelligence/context_policy.py) and [guardrails.py](../productivity_intelligence/guardrails.py) enforce 24 tool reservations and at most two identical recognized reads per turn. The third stops the turn. The [quota callbacks](QUOTAS.md) check limits before admission and again after storage replies. In-flight work can still finish. [0031](../setup/migrations/0031_tenant_quotas.sql) also serializes tenant admissions across processes. Model holds survive cancellation. Cumulative settlement accepts late corrections within the retained window.
- [Telemetry privacy](TELEMETRY.md) documents the shared event allowlist, hashed request correlation and restrictions on external trace export.
- [observability.py](../productivity_intelligence/observability.py) attaches correlation and timing. [runtime_tracing.py](../productivity_intelligence/runtime_tracing.py) wraps private operations. [runtime_monitoring.py](../setup/runtime_monitoring.py) renders a dashboard plan. [monitoring.sh](../setup/monitoring.sh) delegates preflight, scoped changes and readback to [monitoring_apply.py](../setup/monitoring_apply.py) using the same [specification](../setup/monitoring_spec.py) as the inventory validator. Failed authorization, conflicts and unavailable dependencies have different retry implications. Reuse the original mutation key after an uncertain response.
- [migration_runner.py](../setup/migration_runner.py) requires contiguous filenames, immutable checksums and an applied prefix. A session lock serializes migration runners. Each migration and its history row commit together. [test_upgrade_postgres.py](../tests/test_upgrade_postgres.py) rehearses upgrades from both 0022 and 0034 to 0038 on populated data and verifies an empty second pass.
- [deploy.sh](../setup/deploy.sh) builds one committed snapshot and verifies four digests. The release still changes shared Toolbox, SQL and reporting contracts before assistant traffic. Test backward compatibility first. [runtime_release.py](../setup/runtime_release.py) validates candidate and recovery reports. A traffic rollback does not reverse shared schema, Toolbox, BigQuery, earlier writes or queued work.

[The staged review](ROLLOUT.md) binds independent approvals to the observed baseline, build, change, measured load and prior canary windows. Plans never alter traffic. [The operator checklist](OPERATOR_CHECKLIST.md) separates independent component rollback from database recovery. The guarded stage command rechecks the actual traffic split and image identities before smoke, after smoke and after each traffic update. [Shutdown](SHUTDOWN.md) verifies access, triggers, worker drain, scaling and database state.

## 7. Decisions still required

| Boundary | Current decision | Evidence required before widening it |
|---|---|---|
| Sharing | Personal records by default. Tenant administration grants no implicit access to a peer's personal content. | Define explicit grants, audit, revocation and shared reporting before introducing teams. |
| Durable writes | Use atomic commands and per-owner receipts for supported effects. | Review the retry window and compensation for any future external writes. |
| Model spend | Per-turn checks, daily tenant admissions, fixed workflow ceilings and deterministic workers. | Calibrate limits using actual usage and cost under approved load. |
| User identity | Provider sign-in with browser-local logout. | Verify live provider access, key handling and revocation propagation. |
| Deployment | Production requires an existing serving baseline and release evidence. | Approved bootstrap, private ingress verification, independently recoverable services, signed evidence, sustained load, PITR and observed canary behavior. |

Deployment status, IAM grants, actual restoration times, model quality and real operating cost are **Unknown from code.**
