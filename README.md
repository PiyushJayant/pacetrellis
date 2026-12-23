# Productivity Intelligence Platform

Use the assistant to organize personal tasks, notes and calendar events. The authenticated console turns owned tasks into a goal, checks progress and proposes study slots for approval. Reports summarize personal activity within the retained history.

**Feature freeze · Cloud execution on hold.** Follow the [release completion plan](docs/IMPLEMENTATION_PHASES.md) from Phase 0. Phases 0–10 are local only. Phase 11 is the sole window for cloud access and any billable activity, with explicit approval required for each action. Phase 5 is the authorization control, not permission to deploy. Keep billing and services suspended. The cloud commands below are reference material only.

The [architecture](docs/ARCHITECTURE.md) and [verification record](docs/RELEASE_READINESS.md) describe the application through migration 0038. The [offline hardening work](docs/OFFLINE_HARDENING.md) was merged in `e50cfcd`. Use synthetic data for testing.

## Architecture

```mermaid
flowchart TD
    User["Console or chat"] --> API["FastAPI and identity"]
    API --> Agents["ADK supervisor and specialists"]
    API --> Commands["Personal commands and approvals"]
    Agents --> Commands
    Commands --> Tools["Private Toolbox"]
    Tools --> DB[("AlloyDB")]
    Agents --> Analytics["Personal analytics"]
    Analytics --> BQ["BigQuery federation"]
    BQ --> DB
    DB --> Queue["Durable work and receipts"]
    Worker["Optional private worker"] --> Queue
    Worker --> Tasks["Cloud Tasks"]
    Tasks --> Worker
```

[main.py](main.py) starts the assistant. [dispatch.py](productivity_intelligence/dispatch.py) is a separately deployed worker with an isolated Toolbox role. [The goal API](docs/PERSISTENT_TASKS.md) and [persistent runtime guide](docs/PERSISTENT_RUNTIME.md) explain the state transitions. [The release runbook](docs/RUNTIME_PHASES_6_12.md) covers candidate checks, promotion and recovery.

Development and CI do not need a cloud project for the offline suite. See [local validation](#local-validation) and use a disposable PostgreSQL cluster to exercise the SQL tests. The settings below apply to a separately approved cloud deployment.

## Cloud prerequisites

- A billing-enabled Google Cloud project.
- Permissions to administer IAM, AlloyDB, Cloud Run, networking, Secret Manager,
  BigQuery, Artifact Registry, Cloud Build, Monitoring, and billing budgets.
- `gcloud`, `bq`, `curl`, Git, Bash, and stable CPython 3.15.
- The active gcloud project must exactly match `GOOGLE_CLOUD_PROJECT`.

Create the one local environment file:

```bash
gcloud auth login
gcloud auth application-default login
python setup/init_env.py --project YOUR_PROJECT_ID
gcloud config set project YOUR_PROJECT_ID
```

Review every value in `.env` before provisioning. `.env.example` is documentation
and a template, not a runtime source. The initializer generates independent random
passwords and applies restrictive file permissions on POSIX systems. Never commit,
upload, print, or share `.env`.

Preflight fails on missing values, placeholders, invalid profiles, unsafe scaling,
project mismatch, or disabled billing.

## Cost profiles

`COST_PROFILE` selects validated safety constraints:

- `demo`: zonal AlloyDB, zero minimum and exactly one maximum Cloud Run instance
  for both services. The default `c4a-highmem-1` database is for demos and
  development, not a production SLA.
- `lean`: requires at least two AlloyDB vCPUs and permits independently configured
  Cloud Run scaling without requiring regional availability.
- `production`: requires at least two AlloyDB vCPUs and regional availability.

The default template creates an INR 1,000 project budget with 25%, 50%, 75%, 90%, and
100% thresholds. Budgets alert but do not cap spending. Resource sizes, estimates,
limits, retention, generation budgets, and monitoring toggles remain configurable
in `.env`.

## Local validation

The release target is CPython 3.15. Use the [offline acceptance sequence](docs/IMPLEMENTATION_PHASES.md#local-acceptance-sequence) for isolation, fixture ownership and cleanup. The compatibility checks cover 3.11 through 3.14 independently. A passing compatibility run cannot qualify a release.

Select an installed interpreter explicitly. On Windows, use the full path to the installed 3.15 executable if `python` selects another version. Use the new environment's `Scripts\python.exe` for each command. The operator scripts prefer a checkout's existing `.venv`, so verify that interpreter separately before any future authorized operation.

In a disposable Bash session with a new environment path and a local wheel directory, start with these checks.

```bash
set -eu
python3.15 -m venv "${VENV_DIR:?set a fresh temporary path}"
source "$VENV_DIR/bin/activate"
python -I -B setup/check_python.py
python -m unittest discover -s tests -p test_python_baseline.py
python -m pip install --no-index --find-links "${WHEEL_DIR:?set the local wheel directory}" --only-binary=:all: -r requirements-dev.txt
python -m pip check
python -m setup.verify_environment
python -m ruff check .
python -m mypy main.py productivity_intelligence setup
```

Continue with checkpoints 2–5 of the plan for PostgreSQL, headless Chrome, pytest, evaluation, contract checks, offline audit and cleanup. The [interpreter check](setup/check_python.py) defaults to the release version. In a compatibility environment, use the same explicit minor for both checks, for example `python -I -B setup/check_python.py --expected 3.13` and `python -m setup.verify_environment --expected 3.13`.

The [Phase 3 contract](setup/phase3_validate.py), load plan and smoke receipt checks can run without the BigQuery and Toolbox SDKs. For a dependency-free diagnostic from the repository root use `python -B -S -m setup.phase3_validate`. Full acceptance still requires the complete dependency graph. Audit each resolved environment, including pip and the setuptools version used on 3.11, against the staged advisory records.

Container build references for a separately authorized build environment. During the freeze use only local cached images and dependencies with network access disabled.

```bash
docker build -t productivity-intelligence:test .
docker build -f Dockerfile.toolbox -t productivity-toolbox:test .
docker build -f Dockerfile.dispatch-toolbox -t productivity-dispatch-toolbox:test .
docker build -f Dockerfile.migrate -t productivity-migrate:test .
```

For local agent development, start Toolbox and run `adk web .`. Private AlloyDB is
not normally reachable from an ordinary workstation.

## Deployment

Phase 5 deployment requires Google Cloud Identity Platform. Create the first user and put
that user's Identity Platform UID in `BOOTSTRAP_IDP_SUBJECT` before
provisioning. Production must use `AUTH_MODE=identity_platform`;
`AUTH_MODE=disabled` is restricted to local/demo development and is rejected
for either `ENVIRONMENT=production` or `COST_PROFILE=production`.

The console uses [provider sign-in and invitation acceptance](docs/IDENTITY.md). Each protected request checks the active provider account and current role, grant and authentication time. See the [console guide](docs/PERSISTENT_RUNTIME.md) for refresh, streaming, consent and legacy calendar review. [Shared quotas](docs/QUOTAS.md) apply across replicas. Authenticated clients can submit a single ordered, atomic batch of up to 32 tasks and notes to `POST /api/creations` with a UUID `Idempotency-Key`. The [write contract](docs/ARCHITECTURE.md) explains retries.

Clients send `Authorization: Bearer <Identity Platform ID token>`. The assistant
verifies the token and resolves an active AlloyDB membership before application
routes run. The database role is authoritative; stale token role claims cannot
retain access after demotion or revocation. `/health`, `/healthz` and `/readyz` remain
public and do not expose identity or credential details.

Tenant owners and administrators use the authenticated membership contract at
`/api/tenant/members`. Tenant and actor IDs always come from the verified server
context. Revocation is soft, requires `confirm=true`, and cannot remove the last
owner. These administration tools are not exposed to an AI agent.

Set `IDENTITY_BEFORE_CREATE_URL` to a deployed Identity Platform `beforeCreate`
blocking function before running `phase5.sh identity` with controlled
registration enabled. The identity setup also enforces the configured password
length and complexity policy. An empty hook URL is reported as not enforced and
cloud application fails closed; the offline plan never claims signup is blocked.

For separate migrate, deploy, verify and promote actions, retain the approved
build manifest at the same commit. The manual workflow takes its build run ID.
Identity Platform verify, promote and full runs need a fresh, protected
`SMOKE_ID_TOKEN` matching the configured bootstrap user and tenant. Supply it
only to the authorized run. Never put it in the repository, logs or arguments.
The manifest binds four image digests to a clean release commit. Production needs an existing serving baseline. Promotion checks a schema 2 probe and out-of-place recovery report before repeating smoke and confirming the candidate. See [the release sequence](docs/RUNTIME_PHASES_6_12.md#operator-release-sequence) before running any of these actions.

Run phases independently during an approved cloud window.

```bash
bash ./setup/phase5.sh plan
bash ./setup/phase5.sh provision
bash ./setup/phase5.sh identity
bash ./setup/phase5.sh build
bash ./setup/phase5.sh migrate
bash ./setup/phase5.sh deploy
bash ./setup/phase5.sh verify
# Collect evidence separately. Use an independently approved bundle for each stage.
bash ./setup/phase5.sh runtime-probe runtime-probe.json
bash ./setup/phase5.sh runtime-promote "$BUNDLE" "$BUILD_RUN_ID" "$PERCENT"
bash ./setup/deploy.sh cost-status
```

Read the [stage gate and rollback procedure](docs/ROLLOUT.md) before reviewing a promotion. Each approved stage requires pinned evidence for the prior split, candidate build, probe, load and recovery.

Delivery and resilience plans are safe offline. Their live counterparts remain
billing-gated and additionally enforce bounded query cost or action-specific DR
confirmation:

```bash
bash ./setup/phase5.sh monitoring-plan
bash ./setup/phase5.sh dr-plan
# Only during an approved Phase 5 window:
bash ./setup/phase5.sh load
bash ./setup/phase5.sh monitoring-validate
bash ./setup/phase5.sh dr-ha
bash ./setup/phase5.sh dr-pitr
bash ./setup/phase5.sh dr-cleanup
```

Run the load contract once with `LOAD_TEST_FIXTURE_EVENTS=1000000` and again
with `10000000`. HA and PITR are separate evidence records; PITR always restores
to the configured `-dr-restore` cluster and never overwrites the source.

The combined workflow prepares and verifies a production candidate. Production promotion remains separate.

```bash
bash ./setup/phase5.sh full
```

Set `SEED_DEMO=true` in `.env` for idempotent synthetic records for the bootstrap subject. Shell
overrides are intentionally unsupported because `.env` is the SOT.

Federated analytics is bounded by `ANALYTICS_MAX_RANGE_DAYS`,
`ANALYTICS_QUERY_TIMEOUT_SECONDS`, and `ANALYTICS_MAX_BYTES_BILLED`. When
`ENABLE_ALLOYDB_READ_POOL=true`, `ANALYTICS_ALLOYDB_INSTANCE` must name the
configured read pool and lifecycle commands manage both instances. VPC Service
Controls remains opt-in and defaults to `VPC_SC_MODE=dry-run`; enforced mode
also requires `VPC_SC_ENFORCEMENT_ACK=I_ACKNOWLEDGE_VPC_SC_LOCKOUT_RISK`.

The full workflow:

1. Validates the complete configuration contract, project access, and billing.
2. Enables APIs and creates least-privilege service identities.
3. Synchronizes `.env` credentials to Secret Manager.
4. Creates private networking, Artifact Registry, and profile-sized AlloyDB.
5. Applies image cleanup policies and builds only missing full-Git-SHA images.
6. Runs the schema migration and embedding smoke test through a Cloud Run Job.
7. Deploys IAM-protected Toolbox with Direct VPC egress.
8. Creates the encrypted AlloyDB federation connection, rollback-compatible
   views, and the bounded `get_productivity_trends_v2` procedure.
9. Tags the assistant candidate. Existing services use zero new traffic.
   First deployment still needs a separately isolated rollout before public use.
10. Optionally deploys IAM-protected lifecycle jobs and Cloud Scheduler triggers.
11. Verifies IAM, liveness, mode-specific readiness, and a synthetic end-to-end
    CRUD, semantic-search, calendar, analytics, and final-response smoke suite.
12. Applies configured monitoring and log exclusions. Production stops for evidence and authorization. Nonproduction can promote the verified revision.

Production rollback accepts only the previous serving revision marked with the `rollback` tag. It changes assistant traffic alone.

```bash
bash ./setup/phase5.sh rollback productivity-intelligence-00001-abc
```

## Suspend and resume

AlloyDB is the primary idle-cost driver. Suspend the complete request-driven
runtime whenever a demo is not in use:

```bash
bash ./setup/deploy.sh suspend
bash ./setup/deploy.sh cost-status
```

Suspension removes public assistant invocation, pauses lifecycle schedulers,
removes the hosted uptime probe, enforces zero minimum Cloud Run instances, and
stops AlloyDB instance compute. The cluster, backups, container images, logs,
secrets, and BigQuery metadata remain retained and may incur storage charges;
use complete cleanup when a literal zero-resource project is required.

A new deployment resumes AlloyDB and stages the configured services. Production ingress requires a separate IAM review.

```bash
bash ./setup/phase5.sh deploy
bash ./setup/phase5.sh verify
```

`AUTO_SUSPEND_AFTER_DEPLOY=true` suspends AlloyDB after the full workflow. In production this can leave the candidate suspended before promotion. Leave it `false` when the application must remain immediately
usable. Suspending a production profile requires typing the exact project ID.

Optional scheduled lifecycle automation is controlled entirely by `.env`:

```dotenv
ENABLE_SCHEDULED_LIFECYCLE=true
LIFECYCLE_RESUME_CRON="0 9 * * 1-5"
LIFECYCLE_SUSPEND_CRON="0 20 * * *"
LIFECYCLE_TIMEZONE=Asia/Kolkata
```

Apply or remove those jobs idempotently with:

```bash
bash ./setup/phase5.sh deploy
```

The scheduler invokes private Cloud Run Jobs using OAuth. Those jobs can only
change the configured AlloyDB instance activation policy. Scheduled lifecycle
automation is rejected for the `production` cost profile.

## Runtime behavior

- `APP_MODE=full` requires task, notes, calendar, and analytics agents.
- `APP_MODE=prototype` requires only analytics.
- `MODEL` controls every agent model.
- Router, specialist, and analytics output-token and thinking budgets are
  independently configurable.
- `DEFAULT_TIMEZONE` controls deterministic resolution of phrases such as
  "tomorrow", "Friday", and "in two weeks", preserves task times as exact
  timezone-aware deadlines, and controls analytics day boundaries.
- `AGENT_CONTEXT_MAX_EVENTS` bounds specialist context. Compaction keeps the
  latest real user turn and relevant tool exchange while removing duplicated ADK
  transfer narration.
- `DEFAULT_PAGE_SIZE` caps database list results before they enter the model
  context.
- Demo defaults disable thinking for routing and CRUD while retaining a small
  analytics budget.
- Agents retry transient Vertex AI 429 and 5xx responses with bounded backoff.
- A shared presentation contract requires a final user-visible response after
  every tool call and rejects exposed ADK event, trace, and function-call metadata.
- The authenticated assistant requests an explicit owner decision for status changes, deletions and calendar bookings. An event proposal expires in five minutes. Chat confirmation alone has no effect.
- A UUID `Idempotency-Key` on an authenticated chat request protects one task or note create across retries. Without it, identical calls are deduplicated within that request.
- The console can select up to 32 open tasks, preview slots and send one slot to the booking inbox. Approvals recheck calendar changes and ownership. The worker observes task state with no model calls.
- Request policy permits up to 24 tools and two identical recognized reads. Model-call, time, token and optional cost budgets also apply.
- Multi-record updates and deletes use atomic bulk tools instead of repeated
  model/tool round trips.
- Responses use consistent Markdown headings and tables across every specialist.
- `/healthz` reports process liveness without dependency details.
- `/readyz` reports expected, loaded, and missing agents and returns 503 until
  required capabilities are available.
- Structured usage telemetry includes agent, token and tool counts. Keep prompt and response bodies out of operational logs.

The hosted uptime check uses ADK's `GET /health`. Candidate verification
also uses this endpoint if the frontend responds with 404 on `/healthz`.
Both return only the process status. Readiness measures registered agents.
Live BigQuery access is evaluated when a query runs.

## Agent evaluation

`tests/eval_cases.json` contains generic task, note, calendar, and analytics
scenarios plus regressions derived from a 44-event production session. It covers
routing, expected and forbidden tool use, combined date/time resolution,
ambiguous time and reporting-period clarification, note-content fidelity,
response structure, and confirmation before destructive operations.

The deterministic evaluation gate validates the manifest without calling a
model:

```bash
python setup/evaluate_contracts.py
```

Captured live results can be checked before promotion:

```bash
python setup/evaluate_contracts.py --results path/to/captured-results.json
```

Deployment smoke testing also verifies that semantic note search produces both
the expected tool call and a grounded final response without internal metadata.

## Data and analytics

AlloyDB stores typed tasks, notes, and events. Tasks preserve both a typed due
date and an optional exact timezone-aware deadline. Task status changes maintain
`updated_at` and `completed_at`. Notes use the configured `EMBEDDING_MODEL` and
`EMBEDDING_DIMENSIONS` through `google_ml.embedding` and exact cosine search.
An append-only activity ledger records only entity IDs, event types, priority,
synthetic-test markers, and timestamps—never titles, descriptions, tags, or note
content. This preserves aggregate analytics after operational records are deleted.
Synthetic deployment checks are excluded from user analytics.

BigQuery dataset, connection, and procedure names come from `.env`. Unscoped
`task_summary` and `daily_activity` views are removed during setup. Runtime
analytics calls the versioned, tenant-and-subject-scoped `get_productivity_trends_v2`
procedure. It validates the requested range, embeds canonical date and
server-injected tenant and subject boundaries in the PostgreSQL statement, filters the
activity ledger before aggregation, and returns only bounded results through
`EXTERNAL_QUERY`. Day boundaries use
`DEFAULT_TIMEZONE`; `ANALYTICS_MAX_RANGE_DAYS` and
`ANALYTICS_QUERY_TIMEOUT_SECONDS` provide application guardrails.

The model cannot author SQL: the analytics agent exposes one domain tool with
typed date and grain parameters. Tenant and subject IDs come only from verified
request context. Toolbox bound parameters remove both fields from model-visible
tool schemas, and every SQL operation checks active membership. A dedicated
AlloyDB read pool and native BigQuery CDC remain scale-triggered production
upgrades rather than default demo costs. See the architecture ADRs in `docs`.

Phase 4B is disabled by default. Its source is the privacy-safe
`analytics_export_events` table, not an operational table. Use
`setup/phase5.sh cdc-plan` for an offline contract review. Connectivity
provisioning and activation use separate acknowledgements; activation also
requires fresh, checksum-verified performance evidence. The CDC password is a
numeric Secret Manager version reference and is never passed as plaintext.
Resource existence alone never activates CDC.
After an approved backfill, `setup/phase5.sh cdc-reconcile START END OUTPUT`
must produce a current nonempty match for the four personal daily event counts. Native analytics cannot compute task cohorts. Activation requires the evidence path, SHA-256 and explicit `CDC_ACCEPT_COUNTS_ONLY=true`. Both backends enforce the raw retention window and the reporting timezone.

## Security and operations

- Toolbox never allows unauthenticated invocation.
- The assistant supplies refreshable Google-signed ID tokens to Toolbox.
- BigQuery client credentials refresh through Application Default Credentials.
- Secret values originate in the local SOT and are synchronized to Secret Manager;
  deployments resolve numeric versions.
- Runtime identities have no Cloud Build or Artifact Registry administration.
- Authenticated specialist deletion requires an unexpired decision bound to the exact record revisions. Demo mode uses conversational ID confirmation.
- Demo identity cannot read or request privacy operations. An active authorized administrator can request erasure of a revoked member without restoring their access.
- Successful health requests can be excluded from stored logs.
- Request logs are structured JSON with a configurable correlation header,
  method, path, status, and latency. Bodies, query strings, credentials, and
  authentication headers are not logged by application middleware.
- Uptime checks and categorized log metrics are independently configurable.
- Artifact Registry keeps the configured number of recent images and deletes
  versions older than the configured retention period.

See `SECURITY.md` for dependency advisory exceptions.

### Privacy operations

Authenticated users submit subject-scoped erasure requests through
`POST /api/privacy/erasure-requests` with the exact
`ERASE_SUBJECT_DATA` confirmation. The server injects the verified tenant and
subject identities; these values are never delegated to the model. A separate
least-privilege database role performs bounded HMAC pseudonymization, retention,
and confirmed erasure through fixed SQL functions.

Privacy scheduling is off by default (`ENABLE_SCHEDULED_PRIVACY=false`). Cloud
deployment or execution is restricted to the billing-gated Phase 5 entry point:
`setup/phase5.sh privacy` deploys the job without running it, and
`setup/phase5.sh privacy-erase REQUEST_UUID` requires an interactive exact-value
confirmation before the irreversible job execution.

## Cleanup

Use `suspend` for a reusable environment. For complete irreversible removal:

```bash
./cleanup/cleanup_all.sh
```

Cleanup prints every target and requires the exact project ID. It removes services,
migration and lifecycle jobs, scheduler triggers, analytics dataset and connection,
AlloyDB, images, secrets, runtime identities, monitoring, budget,
private-service peering, subnet, and VPC.
