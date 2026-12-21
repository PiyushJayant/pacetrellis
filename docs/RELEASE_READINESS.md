# Release readiness

## Runtime release candidate through migration 0022

The [phase 6–12 runbook](RUNTIME_PHASES_6_12.md) describes the new behavior, validation steps and rollback procedure. The earlier measurements below are retained as baselines.

| Area | Evidence from 21 December 2026 | Remaining verification |
|---|---|---|
| Application | The pre-0022 regression run passed 638 tests on Windows, Python 3.12.16, ADK 1.40.0 and disposable PostgreSQL 18.3. Application statement coverage was 91%. The nine warnings concerned the HTTP test transport, test client deprecation and experimental ADK credentials. | Verify the exact candidate in [CI](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/1/checks). |
| Manual progress | After 0022, the 30-test workflow, dispatch, runtime scenario and migration subset passed. It includes three new cases for manual progress, overdue and missing tasks with receipt replay. The counts overlap with the previous regression run. | Confirm manual and scheduled progress on a synthetic deployed goal. |
| Database | The ordered 0001–0022 manifest has SHA-256 `a37f6777ab0e555ae2a632292ec7dd14b8eaece121c71239eb076d96f1b48709`. The fixtures require an empty second pass. | Rehearse an upgrade from the deployed version, least-privilege grants and isolated recovery with revocation reconciliation. |
| Engineering checks | Ruff, mypy on 67 files, pip consistency, Bash syntax and offline Phase 3 validation passed. [CI run 50863517639](https://github.com/PiyushJayant/productivity-intelligence-platform/actions/runs/50863517639) passed the dependency audit, secret scan and four image builds on the console revision. | Require a green run on the latest commit. Review the new dispatch image and service credentials separately. |
| Console | A simulated client signed in, displayed goals and approvals, rendered untrusted text safely, previewed a schedule and signed out without durable token storage. | Test browser layout, accessibility and live authentication. |
| Cloud | The offline candidate plan reports no cloud access and no pass. Simulated promotion tests cover evidence rejection, revision drift, failed smoke, missing files and nonproduction settings. | Obtain separate approval for provisioning, real identity and load checks, backup restoration, release and traffic switching. |

## Persistent runtime baseline through migration 0015

**21 December 2026 local regression** — 460 passed, zero skipped and eight warnings in 231.65 seconds. Measured Python statement coverage was 90% on Windows, Python 3.12.16 and isolated loopback PostgreSQL 18.3. The warnings concerned the intercepted HTTP test transport and ADK's experimental in-memory credential service. PostgreSQL initialization also printed restricted-token warnings. The test server ran in the foreground, shut down and its temporary data was discarded.

An earlier run exceeded the Windows Git Bash fixture's 15-second timeout. The test now allows 60 seconds on Windows for its native subprocesses. All release assertions remain in place. The queue retry test separately validates the per-attempt W3C tracing header and checks that every other request parameter is identical.

Ruff, mypy on 60 source files, pip consistency, Bash syntax, six YAML parses, local Markdown links, the offline Phase 3 contract and Git whitespace checks passed. The monitoring plan produced ten log metrics and 14 widgets. On eight synthetic queries the topic selector scored 1.0 precision and recall. These small offline labels do not measure Gemini quality.

The [implementation ledger and runbook](PERSISTENT_RUNTIME.md) describes the current local phases. The earlier Phase 0 record below preserves the baseline before migrations 0010–0015.

The ordered 0001–0015 manifest has SHA-256
`7abe6cf649cd868708cf6017e4bb9e0b9b44d460372dc3797e47358ce7ba9e68`.
The disposable PostgreSQL fixture applies the migrations twice and requires an empty second pass.

| Evidence | Result and boundary |
|---|---|
| Learning goal | A separate process received a queued job. SQL recorded one overdue alert, one progress notice and one completion. A changed approval target was rejected. Replaying a committed approval and redelivering each job caused no duplicate effect. Revocation blocked subsequent access. |
| Failure recovery | Tests exercised stale deliveries after graph attachment, a crashed worker, explicit versioned retry and a single budget shared by flat and attached goals. |
| Local concurrency sample | Four workers submitted 32 transactions across eight two-step goals. All 16 repeated deliveries were identified as duplicates. One sample measured 21.154 ms p50 and 39.302 ms p95 including commit and excluding connection setup. This measures a small loopback workload only. |
| Evaluation | The existing 18 routing and tool cases remain manifest checks. Additional fixtures exercise real SQL and deterministic memory filtering, plan selection and injection rejection. Live model accuracy and user-perceived relevance remain unmeasured. |
| Provider boundary | The queue, OIDC verification and network calls use test doubles. The dashboard and deployment tools generate offline JSON. No cloud resources, IAM, migration history outside the disposable cluster or traffic were changed. |

## Phase 0 baseline

**Local verification on 21 December 2026** — 280 tests passed, none skipped,
eight warnings, 87% measured Python statement coverage. Release approval is
still outstanding. Cloud validation remains gated by Phase 5.

The Phase 0 baseline establishes a reproducible repository and image boundary.
It does not assert that AlloyDB, Identity Platform, BigQuery federation, CMEK,
VPC Service Controls, or Datastream have passed live integration testing.

### Validation record for the Phase 0 changes

| Area | Change | Evidence and remaining work |
| --- | --- | --- |
| Baseline | The intake run had 176 passes, one Bash digest fixture failure and two PostgreSQL skips. | The fixture used a variable shadowed by the function under test. The corrected fixture and database cases passed in the final run. |
| Startup and access | Pinned SDK transport tests exercise full specialist registration and per-invocation bindings. Reject forged session history, state, mixed aliases, untrusted tool results and ambiguous destructive requests. | `tests/test_toolbox_binding.py`, `test_health.py`, `test_guardrails.py`, `test_identity.py` and `test_observability.py` passed. Token, membership and network calls are simulated. Chat storage is still missing tenant-specific durable namespaces. |
| SQL and privacy | Applied 0001–0009 through the migration runner, followed by an empty second pass. Rechecked administrative roles, owner survival and erasure. | `tests/test_release_postgres.py`, `test_membership_postgres.py` and `test_privacy_migration_integration.py` passed on disposable PostgreSQL 18. Vector and embedding operations use test substitutes. No live migrations ran. |
| Task workflow | A separate Python process claimed persisted work. Two connections competed for a lease. Expiry, pause, revocation, changed tasks, duplicate writes, lost responses and erasure were exercised. | `tests/test_task_goal_postgres.py`, `test_task_goals.py` and `test_task_goal_evaluations.py` passed. The [runbook](PERSISTENT_TASKS.md) explains the HTTP-to-SQL test boundary. No independent agent or cloud worker ran. |
| Release controls | Standalone promotion revalidates the approved digest, candidate revision and authenticated smoke. Migration verification evidence follows postchecks. | `tests/test_phase0_release.py`, `test_repository_contracts.py`, `test_migrate_config.py` and `test_phase3_delivery.py` passed locally with stubbed cloud commands. Initial deployment isolation and independent Toolbox rollback are unresolved. |
| Static and evaluation | Ruff, mypy across 49 source files, pip check, Bash syntax, six YAML files, git diff checks and the offline Phase 3 contract passed. | The existing manifest validated 18 cases without a model. Five new scenarios evaluated 15 real SQL steps for progress, blockers and notification relevance. No live accuracy or load results. |
| Remaining gates | CI uses Python 3.11 and PostgreSQL 16. Local validation used Windows, Python 3.12.16 and PostgreSQL 18. | Docker daemon access was denied. ShellCheck and Gitleaks were unavailable on PATH. Image builds, dependency advisory and secret scans, GitHub CI, cloud IAM, real embeddings, smoke and recovery measurements remain unverified. |

The direct-dependency pip-audit attempt was stopped after more than 90 seconds
without a result. The dependency consistency check passed. Advisory status
remains unknown.

The migration manifest SHA-256 for this run was
`f08bcd6cbb7f686aae09d6e67f341055b0a22a92513231fa43007b45327999e5`.
The warnings were from the local HTTP test transport and ADK experimental
in-memory credentials. PostgreSQL initialization printed Windows restricted
token warnings. A loopback-only foreground server started, ran the tests,
and shut down. The temporary cluster was discarded.

The commands below use a Python 3.11 environment with `requirements-dev.txt`
installed. Without a disposable PostgreSQL service configured as in
`.github/workflows/ci.yml`, the PostgreSQL tests skip. Check the skip count.

```bash
python -m ruff check .
python -m mypy main.py productivity_intelligence setup
python -m pytest -ra
python setup/evaluate_contracts.py
python -m setup.phase3_validate
```

Use the disposable database instructions in the [task workflow runbook](PERSISTENT_TASKS.md).
The tests create roles and random databases. Run them only on an isolated test instance.

### Release boundaries

- `.env` remains git-ignored and is the operator configuration SOT.
- `.env.example` contains placeholders only.
- Billable execution requires `setup/phase5.sh` and explicit acknowledgement.
- `suspend` and `cost-status` remain available without enabling the billable
  phase.
- Cloud integration results must be added here after an approved Phase 5 run.

## Phase 1 identity and tenant ownership

Status: implemented and validated locally; cloud mutation intentionally deferred
to Phase 5.

- Protected requests validate Identity Platform JWTs and then authorize against
  live, active AlloyDB membership; database roles override stale token claims.
- Versioned migration `0003_tenant_membership_lifecycle.sql` introduces
  revocation and role administration. Migration `0008_membership_policy.sql`
  hardens null-role checks, protected targets, disabled subjects, erasure
  authorization and concurrent final-owner changes.
- Tenant membership APIs never accept a tenant identifier from the client and
  require explicit confirmation for revocation.
- Private identity administration Toolbox tools are excluded from all agent
  toolsets.
- Password-policy and controlled-registration configuration is implemented but
  cannot be claimed active until the Phase 5 Identity Platform call succeeds.

### Deferred integration checks

- Identity Platform configuration and token lifecycle
- AlloyDB migration idempotency and proprietary extension smoke tests
- IAM-protected Toolbox invocation
- Federated BigQuery stored-procedure validation
- Candidate revision, authenticated end-to-end smoke test, and promotion
- Privacy retention and erasure job execution
- Read-pool load benchmark and DR/PITR evidence
- Native BigQuery/Datastream shadow reconciliation

## Phase 2 federation and security guardrails

Status: implemented and validated locally; cloud validation remains Phase 5.

- Federated SQL applies typed date bounds and active tenant membership before
  aggregation inside AlloyDB.
- Migration `0004_federation_guardrails.sql` adds analytics query-path indexes
  and enforces read-only and application-name defaults on the analytics
  principal. The migration runner reconciles statement and idle timeouts from
  `.env` on every run so configuration changes do not depend on replaying an
  immutable migration.
- BigQuery jobs use maximum-bytes-billed, timeouts, labels, bounded output, and
  retries only for transient API failures. Dependency exception details are not
  written to application logs or returned to users.
- Read-pool routing is configuration-validated and both database instances are
  handled by suspend/resume and scheduled lifecycle automation.
- VPC-SC uses dry-run by default. Enforced mode requires an independent explicit
  acknowledgement because a bad perimeter can lock out deployment and runtime
  identities.
- VPC-SC protects supported Google API boundaries; AlloyDB data-plane isolation
  still depends on private IP, service identity, and database privileges.

## Phase 3 delivery resilience and evidence

Status: implemented for offline validation; authenticated cloud measurements
remain intentionally deferred to Phase 5.

- Database migrations are serialized, checksummed, atomic with their history
  record, reject unknown future history, and emit a versioned evidence manifest.
- CI builds a retained Phase 3 artifact covering migration hashes, load SLOs,
  DR safety boundaries, observability controls, and billable gates.
- Analytics load tests are bounded to 20 workers and 200 samples, suppress
  provider error internals, and fail when p95, p99, or error-rate budgets fail.
- HA failover and PITR are distinct drills. PITR can only create an explicitly
  suffixed out-of-place cluster; cleanup is separately acknowledged.
- Hosted monitoring targets `/health`, Cloud Run latency/5xx, AlloyDB connections and
  read-pool CPU, plus startup, authorization, MCP, and BigQuery log metrics.

### Deferred Phase 5 evidence

- Migration rehearsal against AlloyDB extensions, including a second no-op run
- Load results at approved 1M and 10M ledger-event fixtures
- Measured HA RTO and application recovery verification
- Isolated PITR marker verification, measured RTO/RPO, and restore cleanup
- Exported Cloud Monitoring inventory matched against the offline contract
