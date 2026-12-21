# Persistent task workflows

> Historical intake design. Use [the current architecture](../ARCHITECTURE.md) and [active phase plan](../IMPLEMENTATION_PHASES.md) for implementation and release decisions.

## Scope and evidence

Audit of b8cffee plus the existing working tree on 21 December 2026. The tree already contained 29 changed and four untracked files, including migration 0007 and three test modules. No repository AGENTS.md was present on disk. The supplied project instructions apply. This document records the design before implementation. See [validation and operations](../PERSISTENT_TASKS.md) for actual results. Phase numbers below refer to the agent roadmap, independent of the existing [enterprise release phases](../IMPLEMENTATION_PHASES.md). The existing Phase 5 approval boundary applies throughout.

For the subsequent implementation, phase gates, recovery procedures and limits, see [persistent runtime operations](../PERSISTENT_RUNTIME.md). This audit preserves the intake state for comparison.

### Request path at intake

1. `main.py` imports `agent.root_agent` at startup and builds the ADK FastAPI app. `identity.identity_middleware` exempts GET health checks, uses a demo identity in disabled mode, otherwise verifies issuer, audience, tenant and subject through `IdentityTokenVerifier.verify`. `ToolboxMembershipStore.authorize` verifies active membership and replaces token role. Denial returns 403, unavailable membership returns 503. A ContextVar is reset after the request.
2. ADK routes session requests by app, user and session. `derive_subject_id` includes issuer and subject, excluding tenant. The original request guard compares URL or JSON user to that UUID. A tenant change under the same identity can reuse the same ADK namespace. The original run guard accepts ambiguous aliases and assumes an object. Client events, state and tool responses require separate validation. No chat history is trusted as a workflow command.
3. `agent._build_instruction` tells `productivity_orchestrator` to delegate sequentially. `AVAILABLE_AGENTS` depends on mode and startup. The Task, Notes and Calendar builders load fixed tools. `tools.load_toolset` checks inventory and bound signatures and injects request IDs and create-time pseudonyms. Missing toolsets remove capabilities and can make `/readyz` return 503. `analytics_agent.py` uses a deterministic analytics function with a separate BigQuery boundary.
4. `guardrails.enforce_destructive_confirmation` consults recent messages. The baseline accepts ID subsets and numbers after an earlier intent. No durable, expiring, one-use approval exists. `context_policy.compact_specialist_history` prunes prompt context. `record_model_usage` records token counts. Generation limits and transient retries do not bound a multi-turn workflow.
5. `mcp_toolbox/tools.yaml` uses fixed statements. Ordinary task lists and edits are shared within an authorized tenant. A single bulk statement is atomic. Two tool invocations do not share a database transaction. `setup/alloydb_schema.sql` records task status, timestamps and activity. Migrations 0003 and 0007 supply membership checks. Migration 0005 erases operational data and membership. 0006 exports pseudonymous analytics facts. No external side effect belongs inside a transaction retry.
6. `setup/migration_runner.py` checks ordered checksums and locks application of migrations. `setup/deploy.sh` and `.github/workflows/phase5-cloud-validation.yml` use three images and a release manifest. The baseline identity-mode verification skips conversational smoke and promotion uses a mutable tag. First deployment has a separate traffic exposure risk. Live configuration and provider outcomes are unknown.

### SDK decision

`requirements.txt` and local distribution metadata agree on google-adk **1.36.1**, toolbox-core **1.0.0**. Inspection of that installed version found the following interfaces.

| API in google/adk | Decision |
|---|---|
| cli/fast_api.py `get_fast_api_app(session_service_uri=...)`, cli/utils/service_factory.py `create_session_service_from_options`, `_resolve_use_local_storage` | No URI configured. Default writable local storage can use per-agent SQLite. Cloud Run defaults to memory. Use an explicit tenant-aware session service with a dedicated database schema and managed credentials before claiming durable chat. |
| sessions `BaseSessionService`, `DatabaseSessionService`, `InMemorySessionService`, `VertexAiSessionService` | Persist session events separately from task checkpoints. Enforce the same scope for artifacts and user state. Validate async driver, schema bootstrap privileges, TTL and erasure in staging before enabling a remote backend. |
| agents `SequentialAgent`, `ParallelAgent`, `LoopAgent`, `LlmAgent.sub_agents`, tools/agent_tool.py `AgentTool` | Useful for bounded reasoning inside a step. A transfer alone creates no durable job. |
| agents/llm_agent.py before/after model and tool callbacks, apps/app.py `App.resumability_config`, runners.py `Runner.run_async(invocation_id=...)` | Use callbacks for guardrails and telemetry. SDK invocation resume needs configured resumability. Keep durable leases, permissions and idempotency independent of the runner. |

## Six-pattern gap analysis at intake

Each row describes repository evidence before the work below. The [six-pattern reference](https://www.langchain.com/blog/patterns-for-building-persistent-agents) informs behavior only. Retain ADK, Gemini, FastAPI, Toolbox, AlloyDB, pgvector and BigQuery.

| Pattern | Existing implementation | Missing capability | File and symbol evidence | Risk | Priority | Required change | Acceptance |
|---|---|---|---|---|---|---|---|
| Goal | Partial, CRUD and task dates | Owner-scoped plan, lifecycle, progress, stop conditions | productivity_intelligence/sub_agents/task_agent.py `_build_task_agent`, setup/alloydb_schema.sql `tasks` | Lost progress | P0 | Link explicit owned task IDs to one versioned run | Restore after restart, reject stale edits, never poll terminal goals |
| Async orchestration | Partial, synchronous delegation | Child scope, budget, join, lease and cancellation | productivity_intelligence/agent.py `root_agent`, `_build_instruction` | Duplicate writes | P0 | Start with one deterministic task status check per claimed run | Duplicate delivery and expired workers cannot commit twice |
| Heartbeat | Infrastructure scheduling only | Due work, retry and user-level stop policy | setup/lifecycle.py, setup/deploy.sh `ensure_scheduler_job` | Idle spend and late work | P1 | Indexed due scan, bounded claims and delayed retries | One winner, capped attempts, no polling when paused |
| Watch mode | Activity facts only | Consent, inbox dedupe, suppression and unsubscribe | setup/alloydb_schema.sql `activity_events`, setup/migrations/0006_cdc_export_contract.sql | Unwanted interruption | P2 | Opt in to internal task/calendar events, mute and honor quiet hours | Duplicate source events generate at most one visible message, unsubscribed events generate none |
| Skills | Prompt conventions and individual tools | Versioned schemas, permission contracts and evaluation | productivity_intelligence/response_contract.py, productivity_intelligence/tools.py `_PUBLIC_ARGUMENTS` | Unreviewed policy drift | P2 | Pin immutable template version, enforce typed inputs and allowed actions | Reject unknown versions, undeclared effects and excess depth |
| Consolidation | Compact context and semantic notes | Vetted long-term memory with provenance and expiry | productivity_intelligence/context_policy.py `compact_specialist_history`, mcp_toolbox/tools.yaml `search_notes_semantic` | Poisoning and disclosure | P2 | Separate facts from inferences, scope retrieval, support correction/export/erase | Injected instructions stay inert, deletion removes embeddings and derivatives |

## High-level design

The left entry is user traffic. The right entry is a proposed private service path. Only the deterministic layer can create an effect.

```mermaid
flowchart TD
  U[Authenticated user] --> API[FastAPI and ADK]
  E[Authorized internal events] --> I[Inbox and deduplication]
  API --> P[Identity and policy]
  I --> P
  P --> S[Supervisor proposals]
  S --> A[Task, Notes, Calendar, Analytics]
  P --> W[Workflow commands]
  A --> W
  W --> V[Validate scope, budget and approval]
  V --> T[Private Toolbox functions]
  T --> D[(AlloyDB)]
  D --> O[Outbox and notification policy]
  O --> U
  A --> B[Bounded BigQuery analytics]
```

### Deployment target

```mermaid
flowchart TD
  C[Client with Identity Platform token] --> R[Cloud Run assistant]
  S[Cloud Scheduler] --> X[Private due scanner]
  X --> Q[Cloud Tasks]
  Q --> W[Private Cloud Run worker]
  R --> M[IAM protected Toolbox]
  W --> M
  X --> M
  M --> DB[(Private AlloyDB)]
  R --> B[BigQuery procedure]
  B --> DB
  DB --> L[Outbox relay]
  L --> N[User inbox]
```

Use separate invoker identities and validate audience on each private endpoint. Queue only an opaque job ID and generation. The database owns long-range schedules. A scanner dispatches work inside a short horizon, subject to per-tenant capacity. Bound queue concurrency, add exponential backoff with jitter, and stop exhausted jobs for review. [Cloud Tasks can redeliver and reorder work](https://docs.cloud.google.com/tasks/docs/common-pitfalls). Use Pub/Sub only when independent consumers actually need fan-out. No external connector or scheduled deployment is part of the first slice.

## Low-level design and decisions

**ADR 004.** Use one task goal as one run of `task-progress/v1`. Store ordered unique existing task IDs as the plan and the all-done predicate as measurable completion. Task states remain authoritative. The initial specialist reads statuses, never interprets titles or initiates destructive actions. New plans require explicit user input. Co-locate the next check, budget and lease with the goal to avoid a distributed commit. Use a private Toolbox operation, separate from model toolsets. Retain chat API signatures.

**ADR 005.** Check the current tenant, subject, active role, exact task creator and generation at the write boundary. Recheck on claim and completion. Serialize competing membership changes. Persist restricted commands with scoped idempotency keys and reject payload reuse. Require a short-lived approval for a workflow-initiated task mutation. Bind owner, goal, task, action, parameters and generation. Consume approval, change task, persist receipt and notification in one transaction. Never repeat an uncertain remote write until destination reconciliation establishes its outcome.

```mermaid
sequenceDiagram
  actor U as User
  participant A as Authenticated API
  participant D as Toolbox and PostgreSQL
  participant W as Task worker
  U->>A: Create goal with plan and key
  A->>D: Bind identity and validate owned tasks
  D-->>A: Goal and initial revision
  W->>D: Claim one due goal
  D-->>W: Bounded lease and correlation
  alt Worker dies before checkpoint
    W->>D: Claim after expiry within budget
    D-->>W: Fresh lease fences previous worker
  else User pauses or cancels
    U->>A: Transition with expected revision
    A->>D: Clear lease and schedule
  end
  W->>D: Check lease, access and current task facts
  D-->>W: Commit progress and deduplicated inbox entry or reject
  U->>A: Read owner-scoped status
  A->>D: Reauthorize and fetch checkpoint
  D-->>A: Progress and next action
```

```mermaid
stateDiagram-v2
  [*] --> Active
  Active --> Paused : pause and fence
  Paused --> Active : resume
  Active --> Cancelled : cancel
  Paused --> Cancelled : cancel
  Active --> Complete : all tasks done
  Active --> Failed : budget exhausted
  Complete --> [*]
  Cancelled --> [*]
  Failed --> [*]
```

Overdue and missing tasks are blocker facts. Stop polling terminal and paused rows. Use clock time from PostgreSQL. Keep a unique receipt per owner and operation key, a due index for active rows and a unique outbox event per meaningful transition. Link ownership to membership with cascading deletion. An ordinary task deletion must leave an explicable checkpoint. Audit only identifiers, decisions and timing in restricted storage. Do not log prompts, tokens, credentials, or note bodies.

### Extension contracts beyond the slice

| Relation or service | Keys, policy and recovery |
|---|---|
| Workflow definitions and runs | Pin (name, version) and immutable schema hash. Tenant/owner/run is the parent key. Persist request, outcome, criteria, next action, budget and correlation. A definition upgrade starts a new run or requires a reviewed migration. |
| Steps and child agent runs | Key by parent run, step and attempt. Keep scoped inputs, outputs, dependencies, permission intersection, deadline, checkpoint, worker lease and error code. Enforce acyclic dependencies, bounded parallel branches, fan-in after required successes, one reviewer retry and depth one initially. Cancel descendants on parent stop. Conditional branches record the selected predicate. |
| Scheduled jobs and inbox | Unique (tenant, source, external event ID), unique (run, step, generation), partial index on due time. Commit normalized event and scheduling intent together. Do not grant authority from an event body. Rate limit, deduplicate and suppress low-value interruptions. |
| Effects and outbox | Unique destination effect key, attempt count, lease and next retry. Persist intent before send, record provider receipt after send. On lost response query destination by stable key, then mark sent, retry if absent or escalate. Compensate only through separately authorized commands. |
| Session, facts and knowledge | Scope by tenant and subject, with source, confidence, timestamps, supersession and expiry. Keep conversation separate from facts, pgvector notes and operational checkpoints. Retrieve only authorized non-expired matches. Consolidate recurring evidence offline, quarantine secrets and instructions, require review for inferences. Export and erase derived records with sources. |
| Privacy and operations | Proposed retention pending approval: expire transient event payloads after 7 days, receipts after the replay horizon, terminal workflow content after 90 days. Keep minimal audit records under a separately approved retention policy. Encrypt transport and storage, restrict reader roles, include backups in deletion policy. |

## Ordered implementation and release gates

| Phase and dependency | Tasks and affected files | Migration and compatibility | Automated exit gate | Recovery and evidence at planning time |
|---|---|---|---|---|
| 0 · existing tree | Re-run baseline. Repair membership checks, ADK request guard and candidate smoke/promotion in setup/migrations, identity.py, guardrails.py, setup/deploy.sh, setup/smoke_test.py and tests | Append 0008. Keep API names. Reject ambiguous authorization. Keep previous checksums | Full local suite with disposable PostgreSQL, negative role and forged-input cases, stubbed failed smoke blocks promotion, static gates green | Stop rollout, retain old images and forward-fix policy. Existing release notes document partial tests only |
| 1 · 0 | Namespace sessions, artifacts and memory. Configure protected durable session backend in main.py, config.py, identity.py, requirements.txt and deployment settings. Exercise revoked/expired identity per invocation | Dedicated ADK schema and async driver after rehearsal. Start fresh for ambiguous legacy ownership | Two tenants with one subject and identical session ID cannot share state. Restart reads authorized history. Revocation denies access | Disable the new entry point and quarantine ambiguous history. Backend unverified |
| 2 · policy checks from 0, 1 before release | First narrow task slice in task_goals.py, mcp_toolbox/tools.yaml, setup/migrations and tests. Add general runs and dependencies only after task recovery passes | Append 0009, owner-only API, no public agent tools | Two real connections, one lease, duplicate and lost response replay, pause and cancellation fences, approved effect, terminal stop, owner erasure | Disable dispatch, let leases expire, retain rows for reconciliation. Local slice scheduled first |
| 3 · 2 | Add private scanner and worker, queue adapter and event inbox under productivity_intelligence, provisioning in setup/phase5.sh and setup/deploy.sh | Add job and inbox indexes, queue IDs only. Existing assistant independent | Crash and redelivery tests, capped retries, no stale execution, overdue alert once, no terminal jobs | Pause scheduler and queue, drain or fence leases and replay by key. Proposed |
| 4 · 3 | Version templates, memory and subscriptions under productivity_intelligence, privacy_job.py and migration tests | Append version, consent, provenance and expiry tables. Opt-in only | Reject injected instructions, wrong tenant and over-budget templates. Mute, quiet hours, erasure and unsubscribe tests pass | Disable watch and consolidation, pin previous templates, invalidate derived facts. Proposed |
| 5 · 1–4 and explicit approval | Extend tests/eval_cases.json, setup/evaluate_contracts.py, load_test.py, observability_contract.py, monitoring.sh and dr_drill.sh | Add low-cardinality metrics and gated rollout. No default cloud activation | Offline policy cases all pass. Record live routing, grounding, latency, RTO/RPO, privacy and restore evidence against reviewed thresholds | Stop queues, roll back to verified revisions, reconcile uncertain effects after isolated restore. Live evidence absent |

Instrument supervisor, specialist, queue and Toolbox spans with opaque correlations. Measure completed, blocked and failed goals, step latency, queue age, lease losses, replay suppression, token usage and estimated cost, approval latency, retrieval precision and unnecessary alerts. Distinguish model evaluations from static manifests. Reject additional model calls when token, time, cost, depth or retry limits are exhausted. The deterministic progress check requires zero model calls.
