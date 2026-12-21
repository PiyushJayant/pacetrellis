# Enterprise implementation phases

This repository contains the implementation path and offline scaffolding for
Phases 0–4. A phase is not considered production-validated until its listed
Phase 5 integration checks pass. Phase 5 is the only execution boundary for
operations that require billing.

The [persistent-agent roadmap](architecture/persistent-agents.md) has its own
sequence. Its first [task workflow](PERSISTENT_TASKS.md) uses authenticated,
owner-scoped requests and never wakes cloud resources during local validation.
The [runtime implementation and operations guide](PERSISTENT_RUNTIME.md) tracks
the subsequent local phases and the remaining approval-gated release checks.
See [runtime phases 6–12](RUNTIME_PHASES_6_12.md) for the new console,
dispatch isolation, candidate evidence and explicit promotion procedure.

## Phase 0 release baseline

- Reconcile and commit the complete local implementation.
- Run lint, type, unit, evaluation, dependency, secret, YAML, shell, and image
  build checks.
- Confirm the assistant image contains one ADK application and the migration
  image contains every ordered migration.
- Record validation evidence in `docs/RELEASE_READINESS.md`.

### Release handoff

During an approved Phase 5 window, run the build against the release commit.
The build writes `release-manifest.txt` with the commit and three registry
image digests. Keep that file for migrate, deploy, verify and promote actions.
The earlier local build tag alone is insufficient. Run setup scripts with Bash.

In GitHub Actions, select the same commit and provide the approved build's
workflow run ID as `build_run_id` for migrate, deploy, verify and promote. The job
downloads the matching artifact and checks the registry digests before
resuming AlloyDB. A missing or mismatched manifest stops the action. A full
run builds and consumes the manifest in one job. For rollback, supply the
exact prior assistant revision in `revision`. Rollback only changes traffic.
Identity Platform smoke requires a fresh protected `SMOKE_ID_TOKEN` for the
bootstrap subject and tenant. A separate promotion repeats smoke. Verification
and promotion use the same candidate revision and approved image digest.

## Phase 1 — Identity and tenant ownership

- Identity Platform JWTs are verified for issuer, audience, signature, expiry,
  tenant claim, and subject. Token roles are not trusted for authorization.
- The server derives internal tenant/subject UUIDs; model-visible tools cannot
  provide them.
- AlloyDB membership is checked on every protected request. Revoked, disabled,
  mismatched, or unavailable memberships fail closed before agent execution.
- Owner/admin membership APIs support listing, provisioning, role updates, and
  explicit-confirmation soft revocation. Database functions enforce privileged
  role boundaries and prevent removing the final owner.
- Authorization and administration SQL tools use a private Toolbox toolset that
  is never loaded into an LLM agent. Model-visible CRUD tools independently
  require active membership as defense in depth.
- `setup/identity_setup.py` configures email/password authentication, disables
  duplicate identities, enforces a password policy, validates the bootstrap
  UID, and installs tenant bootstrap claims. Controlled registration is only
  reported as active when a `beforeCreate` blocking-function URL is configured.

## Phase 2 — Federation, security, and AI guardrails

- `get_productivity_trends_v2` embeds validated date, tenant, and subject
  boundaries inside PostgreSQL SQL executed by `EXTERNAL_QUERY`.
- Analytics has a fixed two-year maximum, strict date/grain validation, safe
  errors, database and BigQuery timeouts, a maximum-bytes-billed ceiling,
  transient-only bounded retry, result-cardinality checks, job labels, and no
  model-authored SQL.
- The analytics role is database-enforced read-only, has statement and idle
  transaction timeouts, and receives query-path indexes for bounded periods and
  latest task status.
- An optional AlloyDB read pool isolates analytical cache/CPU pressure. Routing,
  manual suspension, and scheduled lifecycle automation manage the primary and
  read pool as one configured unit.
- Optional CMEK and VPC Service Controls are implemented by
  `setup/security_setup.sh`; disabled by default. VPC-SC begins in dry-run mode
  and enforcement requires a separate lockout-risk acknowledgement.

## Phase 3 — Delivery, resilience, and evidence

- `setup/migration_runner.py` provides ordered checksummed migrations, an
  advisory lock, immutable-history and database-ahead-of-image detection,
  per-migration atomic transactions, idempotent re-entry, and a manifest hash.
- Migration jobs emit versioned JSON evidence containing the before/after
  migration state without credentials or database contents.
- Offline CI runs linting, types, unit tests, security scans, YAML checks,
  ShellCheck, all container builds, and `python -m setup.phase3_validate`. CI retains
  the resulting delivery-evidence artifact.
- Authenticated load and DR tooling live in `setup/load_test.py` and
  `setup/dr_drill.sh`. Load tests enforce bounded concurrency, duration, error,
  p95, and p99 contracts. DR separates HA failover from out-of-place PITR and
  refuses source-cluster overwrite. Live actions require the Phase 5 gate.
- `setup/observability_contract.py` validates health endpoints, alert policies,
  log metrics, and thresholds offline. Monitoring covers Cloud Run 5xx/latency,
  AlloyDB connections/read-pool CPU, startup failures, Toolbox authorization,
  MCP failures, and BigQuery errors.
- The manual cloud workflow uses an approval-protected GitHub environment and
  Workload Identity Federation, not a downloaded service-account key.

## Phase 4A — Semantic enrichment and privacy

- Migrations `0002_privacy_taxonomy.sql` and `0005_privacy_operations.sql`
  create a versioned, non-identifying taxonomy and classify tasks, notes, and
  events at ingestion time. Ledger events inherit the classified topic.
- `POST /api/privacy/erasure-requests` is authenticated, tenant-scoped, and
  requires the exact `ERASE_SUBJECT_DATA` confirmation. Tenant identity always
  comes from verified request context, never request or model parameters.
- A dedicated `productivity_privacy` database role can execute only fixed
  security-definer maintenance functions. It cannot select operational tables.
- The bounded privacy job generates tenant-scoped HMAC subject tokens, rolls up
  anonymous daily metrics, and purges expired raw ledger events. Its scheduler
  is disabled by default and is paused whenever the application is suspended.
- Erasure removes the subject's tenant data, membership, and raw ledger facts;
  the external identity is irreversibly scrubbed only after its final tenant
  membership is removed. The final tenant owner cannot be erased.
- The migration has a PostgreSQL integration contract that applies it twice and
  validates classification, ledger propagation, erasure, and identifier scrub.
- Raw text and embeddings remain in AlloyDB; they are not part of the native
  warehouse contract.

## Phase 4B — CDC and native BigQuery

- Migration `0006_cdc_export_contract.sql` creates a dedicated export table
  containing HMAC tenant/subject tokens and non-identifying event dimensions.
  Raw IDs, operational text, entity IDs, and embeddings are excluded.
- `productivity_cdc` has replication and read access only to that table. The
  ordinary migration creates neither a publication nor a logical replication
  slot, preventing dormant slots from retaining WAL.
- `setup/datastream_setup.sh plan` renders the one-table merge-mode contract
  offline. `provision` creates only private connectivity and Secret Manager
  authentication. It cannot create a stream or backfill.
- `start` is a distinct charged change. It requires the global Phase 5 gate,
  `ENABLE_DATASTREAM=true`, a CDC-specific acknowledgement, and current
  SHA-256-verified measurement evidence containing a sustained hard threshold.
- Datastream creates the native table with daily partitioning and clustering by
  tenant token, subject token, and event type. Native setup validates its schema,
  enforces a required partition filter, and installs the v3 TVF.
- Runtime `ANALYTICS_BACKEND=federated|native` swaps the implementation without
  changing the model tool signature. The native path receives only server-derived
  HMAC tokens; the model cannot supply identifiers or tokens.
- `setup/evaluate_cdc_trigger.py` evaluates approved latency, CPU, CRUD, and
  concurrency thresholds. Evidence expires after 24 hours, has a minimum sample
  count, and never performs a cloud change. Resource existence is not evidence.

Activation remains a manual change-management decision. A paused stream can
retain PostgreSQL WAL and must be monitored or deliberately removed. Cutover to
`ANALYTICS_BACKEND=native` happens only after backfill reconciliation and a
separate deployment; it is never switched implicitly. `cdc-reconcile` compares
bounded v2/v3 results and emits checksum-verifiable evidence. Native mode is
rejected unless that evidence is current, non-empty, and an exact match.

## Phase 5 — Billing-enabled cloud execution

All cloud provisioning, builds, database migrations, deployments, authenticated
smoke tests, load tests, DR drills, Identity Platform mutations, and CDC setup
belong here. Execute only after change approval:

1. Keep the checked-in/default configuration at:
   `ENABLE_BILLABLE_PHASE=false` and `BILLING_ACK=NOT_ACKNOWLEDGED`.
2. Populate the git-ignored `.env` SOT with reviewed production values.
3. Enable billing and set the explicit acknowledgement:
   `ENABLE_BILLABLE_PHASE=true` and
   `BILLING_ACK=I_ACKNOWLEDGE_GCP_CHARGES`.
4. Use `setup/phase5.sh plan`.
5. Use the smallest approved action, or trigger the manual
   `Phase 5 - Billing-gated cloud validation` workflow.
6. Return AlloyDB activation to `NEVER` and Cloud Run minimum instances to zero
   after validation when the environment must remain suspended.

`setup/provision.sh`, `setup/deploy.sh`, native setup, security setup, and CDC
setup all reject direct execution unless the Phase 5 gate is active.

## Current suspension contract

The repository does not enable billing, start AlloyDB, deploy revisions, execute
migrations, or run authenticated cloud tests during ordinary development or CI.
The local SOT must retain `ALLOYDB_ACTIVATION_POLICY=NEVER`, service minimum
instances of zero, scheduled lifecycle disabled, and the Phase 5 gate disabled
until an operator explicitly approves a charged validation window.
