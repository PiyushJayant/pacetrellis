# PaceTrellis architecture

The assistant helps learners organize their own work. A learner can create
tasks and notes, choose a goal, review progress, preview a schedule and decide
whether to add an event. The system measures task completion from stored
status. It cannot assess mastery of the material.

The diagram shows configured integration paths. Dashed edges indicate optional
services. See [release readiness](RELEASE_READINESS.md) for operational restrictions.

## Components and trust boundaries

```mermaid
flowchart TD
    UI["Console and API clients"] --> API["FastAPI and identity middleware"]
    API --> ID["Identity Platform"]
    API --> ADK["ADK orchestrator and specialists"]
    ADK --> Model["Gemini on Vertex AI"]
    ADK --> Policy["Tool policy and consent checks"]
    API --> Store["Private runtime commands"]
    Store --> AppTools["Application Toolbox"]
    Policy --> AppTools
    AppTools --> DB[("AlloyDB")]
    ADK --> Reports["Personal reporting tool"]
    Reports --> BQ["BigQuery"]
    BQ -->|Federated procedure| DB
    DB -. Pseudonymous export .-> CDC["Datastream"]
    CDC -. Native counts .-> BQ
    Clock["Cloud Scheduler"] -. Scan .-> Worker["Private dispatch service"]
    Worker -. Enqueue job ID .-> Queue["Cloud Tasks"]
    Queue -. Deliver job ID .-> Worker
    Worker -. Scheduled checks .-> Dispatch["Dispatch Toolbox"]
    Dispatch -. Bounded SQL command .-> DB
    Jobs["Migration and privacy jobs"] --> DB
```

[FastAPI startup](../main.py) loads [configuration](../pacetrellis/config.py)
and constructs the [orchestrator](../pacetrellis/agent.py) before
serving requests. `/healthz` reports process liveness. `/readyz` returns
503 when expected agents are missing. Registration alone cannot establish
provider connectivity, credentials or data availability.

| Setting | Result |
|---|---|
| `APP_MODE=analytics_only` | The only expected specialist is analytics. |
| `APP_MODE=full` | The expected specialists are tasks, notes, calendar and analytics. The orchestrator advertises available agents. |
| `AUTH_MODE=identity_platform` | ADK registers private session, artifact and memory storage. Development, builder, debug, evaluation and live-development routes are removed. Full mode adds the [console](CONSOLE.md), account exchanges, goals, context, reviews and decision APIs. |
| `AUTH_MODE=disabled` | Local demo identity, ADK development interface and local storage. Staging and production reject this mode in either the environment or the cost profile. |

## Authorization follows the caller

1. [Identity middleware](../pacetrellis/identity.py) verifies the
   end-user token, provider account and realm. The issuer and external subject
   determine an internal UUID. Active database membership must agree with the
   signed claims. Missing authority denies access. Unavailable membership
   verification stops the request.
2. The middleware rejects foreign ADK user paths and client attempts to supply
   history, forge tool responses or modify protected state. Request-local
   context carries the verified tenant and subject across agent transfers.
3. [Tool binding](../pacetrellis/tools.py) checks the remote
   inventory and the arguments exposed to the model. The service supplies
   tenant and subject at invocation. [Application SQL](../mcp_toolbox/tools.yaml)
   scopes personal rows by tenant and creator. Owners and admins manage grants
   without gaining implicit access to peers' records.
4. [Private commands](../pacetrellis/runtime_store.py) route
   operations such as quota, sessions and approvals separately from model
   tools. SQL rechecks authority when changing state. A dedicated
   [dispatch Toolbox](../mcp_toolbox/dispatch.yaml) exposes only the worker
   entry point. Direct end-user access to either Toolbox would bypass trusted
   identity binding and must remain closed.

See [identity and permissions](IDENTITY.md) for the private ingress design,
provider credentials, invitation protocol and principal boundaries.

## Durable state and effects

ADK coordinates a conversation. A model transfer does not create a scheduled
job, and replaying chat history cannot establish whether a write committed.
[PostgreSQL](../setup/alloydb_schema.sql) owns the durable records. Process
memory holds request budgets, SDK clients and token refresh state.

| State | Authority and recovery |
|---|---|
| Personal data | `tenant_memberships` links subjects to tenants. Tasks, notes and calendar events carry `tenant_id` and `created_by_subject_id`. Revocation and erasure have different effects. |
| Conversation | Session events, shared state and artifact versions use the authenticated membership scope. Version cursors bound reads. An obsolete handle cannot append to a recreated session. |
| Personalization | Confirmed preferences, unconfirmed observations, watch subscriptions and delivered notices have separate lifetimes. A recorded observation alone cannot authorize personalization or notifications. |
| Effects | Creation receipts bind an owner, key and input fingerprint. Approval records bind the reviewed targets and revisions. A retry can recover a result without authorizing another effect. |
| Workflows | Goals retain ordered task IDs, budgets and versions. Steps retain dependencies, attempts and leases. Checkpoints and inbox notices commit together. |
| Usage | Per-turn admission precedes the shared tenant reservation. The database keeps daily totals, receipts and unsettled token holds. See [quota accounting](QUOTAS.md). |

### Writes and decisions

[Creation handling](../pacetrellis/action_api.py) intercepts
authenticated chat writes before the raw tool executes. Independent tool calls
can commit separately. For atomic multi-item work use `POST /api/creations`.
The [batch transaction](../setup/migrations/0032_bulk_creates.sql) limits
normalized inputs to 512 KiB and preserves their order. Equal items at distinct
positions intentionally create separate records. A rollback undoes database
effects, although an external embedding request may still incur cost.

Status changes, deletions and calendar additions from chat require a separate
user decision. Goal-specific completion uses a versioned goal command.
The study booking path illustrates why the service distinguishes preview,
proposal and execution.

```mermaid
sequenceDiagram
    actor L as Learner
    participant C as Console
    participant A as Assistant API
    participant D as Toolbox and database
    L->>C: Preview the goal
    C->>A: POST /api/learning/plan
    A->>D: Read tasks, preferences and busy intervals
    D-->>A: Scoped planning inputs
    A-->>C: Slots and blockers
    L->>C: Select a slot
    C->>A: POST /api/bookings/study
    A->>A: Recompute availability
    A->>D: Save matching pending proposal
    L->>C: Review the exact slot and approve
    C->>A: Submit decision with UUID key
    A->>D: Check membership, versions, conflicts and expiry
    alt Valid approval
        D-->>A: Commit event and receipt
    else Changed or expired
        D-->>A: Reject without a calendar write
    end
    A-->>C: Decision or refresh required
```

[Session and consent contracts](PERSISTENT_RUNTIME.md) cover key reuse,
unverified replies, stale proposals and unresolved calendar time zones.
The [response filter](../pacetrellis/chat_output.py) controls
what appears in chat. A filtered reply cannot undo an earlier commit.
[Offline evaluation](EVALUATION.md) describes the routing and output rules.

### Work after a request ends

A user explicitly launches a workflow or [versioned skill](../pacetrellis/skills.py).
The database owns time, next checks and completion criteria. Manual and
scheduled claims share the goal budget. The [dispatch function](../setup/migrations/0023_workflow_dispatch.sql)
checks manual leases before charging or failing queued work. Task changes can
wake an eligible goal. Paused and terminal goals stop polling.

The optional worker receives opaque job IDs through an at-least-once queue.
Each delivery reloads authorization and current facts. A queue acknowledgment
alone cannot establish progress. Leases fence stale workers and the final
join verifies the steps before completing the parent. The worker observes
task status without invoking a model. [Goal and dispatch operations](PERSISTENT_TASKS.md)
describe retry, recovery and independent worker shutdown.

## Evidence and reporting

Note retrieval and aggregate reporting have different disclosure rules.
[Context search](../pacetrellis/context_api.py) returns bounded
owner-scoped excerpts. Treat those excerpts as untrusted input. The
`ENABLE_CONTEXT_EMBEDDINGS` flag controls semantic context queries only.
The [Notes tools](../mcp_toolbox/tools.yaml) separately invoke embeddings
for note creation and semantic search.

The model supplies dates and grain to [one reporting tool](../pacetrellis/analytics_tools.py).
The assistant binds the tenant, subject, reporting timezone and backend. The
federated procedure fixes the connection at deployment. Both backends count
task creations, task completions, notes created and events scheduled. They
exclude synthetic activity. The [result contract](../pacetrellis/analytics_contract.py)
rejects wrong timezone markers, duplicate or invalid periods, unsupported
columns and inconsistent counts.

| Backend | Design and trade-off |
|---|---|
| Federated v2 (default) | The [stored procedure](../setup/bigquery_setup.py) accepts typed dates, allowlisted grain and server-bound tenant and subject IDs. It selects fixed SQL templates and renders `EXTERNAL_QUERY` arguments with `%T`. AlloyDB filters by scope and time before aggregation, avoiding reliance on optimizer pushdown. [Reporting authorization](../setup/migrations/0036_reporting_authority.sql) checks active membership without exposing the subject table. This path depends on database availability and consumes source capacity. Include any reporting read pool in suspension and recovery. |
| Native v3 (disabled) | The [native function](../setup/native_bigquery_setup.py) consumes a pseudonymous export with tenant and subject tokens. The export omits operational entity IDs and free text. It cannot join completion events to individual creation cohorts. It adds a replication, storage and recovery boundary. |

Federation computes the latest status through the report end for tasks
created in each bucket. A completion event for an older task contributes to
activity without changing that bucket's creation cohort. Counts-only
reconciliation cannot establish cohort parity.

### Query admission

- Convert inclusive dates to a half-open interval in the reporting timezone.
  Reject even a partial starting day outside raw retention. A wider reporting
  setting cannot recover deleted facts.
- Configure `ANALYTICS_MAX_RANGE_DAYS` within 1–730 days,
  `ANALYTICS_QUERY_TIMEOUT_SECONDS` within 1–300 seconds and
  `ANALYTICS_MAX_BYTES_BILLED` within 1 byte–10 GiB. Use a measured positive
  `ANALYTICS_SCAN_BYTES_PER_DAY` for optional preflight admission. Multiply by
  inclusive days even for monthly grouping. This estimate cannot predict the
  final charge.
- Submit once and retry transient reads of the same job. Disable SDK replacement
  jobs and reconcile an ambiguous submission before sending another. Apply
  database read-only and timeout limits separately. A CDC comparison uses two
  bounded jobs.

[Reporting controls](REPORTING.md) cover source-bound measurements, shadow
routines and rollback. Crossing a threshold initiates review only.
[Privacy maintenance](PRIVACY_MAINTENANCE.md) covers token versions, erasure
and restoration of retained state.

## Packaging and release boundaries

The [version policy](../pyproject.toml) requires stable CPython 3.15 for
development, [CI](../.github/workflows/ci.yml) and release. Runtime, migration, operator and development dependencies are
declared in [requirements.txt](../requirements.txt),
[requirements-migrate.txt](../requirements-migrate.txt),
[requirements-setup.txt](../requirements-setup.txt) and
[requirements-dev.txt](../requirements-dev.txt).

| Image | Contents and use |
|---|---|
| [Assistant](../Dockerfile) | FastAPI entry point and packaged agent implementation. The optional worker uses this image with its own entry point and identity. |
| [Application Toolbox](../Dockerfile.toolbox) | Private application statements and runtime commands. |
| [Dispatch Toolbox](../Dockerfile.dispatch-toolbox) | Restricted worker manifest and separate database login. |
| [Migration](../Dockerfile.migrate) | SQL manifest and scoped job modules, including privacy and lifecycle operations. |

Start PaceTrellis with an empty database. Its SQL templates use the
`pacetrellis_app`, `pacetrellis_analytics`, `pacetrellis_privacy` and
`pacetrellis_cdc` roles. An existing database with different template
checksums requires a separate migration plan. Never edit its history to
force a match.

The [migration runner](../setup/migration_runner.py) checks contiguous names,
immutable checksums and the applied prefix. A database advisory lock
serializes runners. Each migration and its history row commit atomically.
[Release checks](../setup/runtime_release.py) bind the build and migration
manifests to the reviewed candidate. Changes to shared SQL, reporting and
Toolbox contracts must remain compatible with serving callers. Switching
assistant traffic alone cannot reverse them.

[Telemetry](TELEMETRY.md) describes safe correlation and export limits.
[Release controls](RELEASE_AND_RECOVERY.md) distinguish bootstrap from
upgrades. [Rollout](ROLLOUT.md) covers traffic stages and component rollback.
[Shutdown](SHUTDOWN.md) covers trigger and worker drain requirements.
[Release acceptance](RELEASE_ACCEPTANCE.md) separates offline
qualification from any independently authorized live operation.
