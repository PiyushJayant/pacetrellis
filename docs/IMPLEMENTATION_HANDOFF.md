# Historical working tree review · 22 December 2026

This handoff predates the merge at [15eb059](https://github.com/PiyushJayant/productivity-intelligence-platform/commit/15eb0595c832623f0154b4f7bc778bb443db7637). Use [offline hardening](OFFLINE_HARDENING.md) for current changes. The branch names, counts and proposed commits below describe the previous checkout.

**Release on hold.** The working branch is `feature/production-readiness` at `a6ac79e08ef1b05afdc2ec389eeaa35f93ba1bdc`. Read-only GitHub inspection found the same tip on [master](https://github.com/PiyushJayant/productivity-intelligence-platform/commit/a6ac79e08ef1b05afdc2ec389eeaa35f93ba1bdc), [PR 1](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/1) merged and [CI 50867552068](https://github.com/PiyushJayant/productivity-intelligence-platform/actions/runs/50867552068) successful for that tip. The older `b8cffee` reference belongs to a prior assessment. No new commit, push, review or deployment was made.

At intake 73 tracked files had changes and 20 files were untracked. The tracked diff had 2,992 additions and 626 deletions. The index was empty. Local work already included 0023–0029, workflow/manual lease handling, ownership checks, privacy batches, session paging, creation and booking receipts, console picker, two browser tests, architecture, monitoring, release and CI changes. These extend the merged runtime through 0022. The continuation builds on those changes with five additional migrations, new API and provider paths, release checks and regressions. At handoff 85 tracked files have changes and 45 are untracked, with nothing staged. Review shared files by hunk. A tracked diff alone omits every new migration.

## Phase evidence

Local status means regression coverage with synthetic inputs. The [evidence ledger](RELEASE_READINESS.md) records the full run. Targeted counts below overlap. They describe checkpoints during implementation.

| Phase | Previous behavior | Change and implementation | Evidence | Status and dependency |
|---|---|---|---|---|
| 0 | Stale checkout venv, pytest denied access to shared temp history, browser actions raced | Verify pins with [verify](../setup/verify_environment.py), choose a fresh temp child, wait on `aria-busy` in [waitForAction](../tests/test_console_browser.py). Preserve the migration prefix. | Both original browser scenarios passed repeatedly. [Populated upgrade](../tests/test_upgrade_postgres.py) and [fresh database](../tests/test_release_postgres.py) passed. | Local pass. Repeat on a reviewed SHA in CI. |
| 1 | Membership enforcement existed without an end-to-end invitation exchange | [sign_in and refresh](../productivity_intelligence/session_api.py), [authorize](../productivity_intelligence/identity.py) and [0030](../setup/migrations/0030_membership_invitations.sql) bind provider claims to an active grant. | 57 identity and membership checks, including [partial issuance](../tests/test_identity_sessions.py) and [invitation replay](../tests/test_invitation_postgres.py). | Local pass. Confirm lookup, claim writer, ingress protections and revocation with the provider. |
| 8 | Console lacked provider lifecycle and streamed chat recovery | [Console](../productivity_intelligence/console/console.js) rotates tokens in memory, bounds streaming, supports keyboard submission, cancels work and clears state at sign-out. | [Seven browser scenarios](../tests/test_console_browser.py) in installed Chrome and Chromium, including legacy review. | Local pass. Verify supported devices, accessibility and the provider. Sign-out is browser-local. |
| 2 | Turn controls could not coordinate replicas | [reserve_model, reserve_tool and settle_model](../productivity_intelligence/tenant_quota.py) call [quota_command](../setup/migrations/0031_tenant_quotas.sql). | 78 targeted checks included [one unit across two processes](../tests/test_quota_postgres.py), cancelled holds, redelivery and corrections. | Local pass. Review [provisional daily limits](QUOTAS.md) and provider accounting. |
| 6 | Single creates replayed, ordered bulk replay was undefined | [create_batch](../productivity_intelligence/action_api.py), [0032](../setup/migrations/0032_bulk_creates.sql) and existing `session_page` preserve ordered effects and revisions. | 34 targeted checks including [concurrent creates and rollback](../tests/test_bulk_creates.py) and [4,096 sparse revisions](../tests/test_session_postgres.py). | Local pass. Check SDK transport retries and representative histories. |
| 4A | Pending self-erasure could lose its authorized actor. Expired receipts accumulated. | [run_retention](../setup/privacy_job.py) and [0033](../setup/migrations/0033_privacy_maintenance.sql) add bounded state deletion and privileged reconfirmation. | 43 targeted checks including [expiry and resumption](../tests/test_privacy_maintenance_postgres.py) and [revoked requests](../tests/test_membership_postgres.py). | Local pass. Review [retention](PRIVACY_MAINTENANCE.md), backlog and backup reconciliation. |
| 7 | Calendar revision checks existed. Legacy local time and task edit reversal could invalidate consent. | [resolve_legacy](../productivity_intelligence/booking_api.py), `learning_command` and `invalidate_study_offers` in [0034](../setup/migrations/0034_calendar_provenance.sql) prevent inferred conflicts and stale approvals. | [Booking tests](../tests/test_booking_postgres.py) cover both DST transitions, five-minute expiry and edit reversal. [Review tests](../tests/test_review_postgres.py) cover unresolved conflicts. | Local pass. Owners must identify original zones and offsets. No automatic legacy conversion. |
| 3 | Lease handling needed stronger concurrency and role evidence | Exercise the existing [scan and work](../productivity_intelligence/dispatch.py) paths with competing deliveries, manual checks, crash recovery, cancellation and revocation. | [Dispatch role, lease and duplicate tests](../tests/test_dispatch_postgres.py), [idle scan](../tests/test_dispatch.py) and [runtime restart](../tests/test_runtime_acceptance.py). | Local pass. Verify queue retries, private IAM and worker isolation under load. |
| 4B | Retrying a failed poll could resubmit a query | [require_query_budget](../productivity_intelligence/analytics_contract.py) validates before submission. [Analytics](../productivity_intelligence/analytics_tools.py) polls the same job. [Reconciliation](../setup/cdc_reconcile.py) requires bounded nonempty evidence. | 120 reporting checks including [subject boundaries and retries](../tests/test_analytics_tools.py) and [CDC evidence](../tests/test_cdc_contract.py). | Local pass. Federation remains default. Validate provider bytes, routine rollback and any separately authorized CDC. |
| 9 | Free-form diagnostics and nominal fixture counts were unreliable | [configure_logging](../productivity_intelligence/observability.py) restricts fields. [run_query and evaluate](../setup/load_test.py) check personal volume, errors and percentiles. | 136 logging and tracing checks plus [synthetic load evidence](../tests/test_load_evidence.py). | Local pass. Review [export metadata](TELEMETRY.md), verify seed inventory, sustained latency, real costs and alert delivery. |
| 10 | A full assistant switch could leave shared services changed | [plan](../setup/rollout.py) verifies protected inputs, current stage, digests, target, load bounds, prior windows, restore and individual rollback. | 200 combined [rollout](../tests/test_rollout.py), load, release and probe checks, including seven additional cases for inconsistent load reports. | Offline pass. Protect evidence origins and rehearse [separate component recovery](ROLLOUT.md). Partial traffic execution remains gated. |
| 5 and 11 | Live operations require separate authority | [Operator checklist](OPERATOR_CHECKLIST.md) assigns evidence, stop conditions and shutdown. [runtime_probe](../setup/runtime_probe.py) runs in plan mode. | Offline plan reports `cloud_accessed=false` and `passed=false`. | **Hold.** No live verification or traffic action. |

## Learner journey

[The journey test](../tests/test_learning_journey.py) fixes the planning clock at Monday 7 January 2030, 08:00 in Asia/Kolkata. The deadline is Friday 11 January at 18:00. SQL uses its own clock for expiry. Synthetic setup supplies three owned tasks and a private note. [main.py](../main.py) mounts the APIs. [root_agent](../productivity_intelligence/agent.py) and the task, notes and calendar specialists suggest actions through [bound tools](../productivity_intelligence/tools.py). The test substitutes identity verification and private transport, exercises HTTP and executes the [actual statements](../mcp_toolbox/tools.yaml) under the application role. Separate browser, callback and dispatch tests cover the stream, agent policy and terminal states. No model or external calendar is involved.

```mermaid
sequenceDiagram
    actor L as Learner
    participant A as FastAPI
    participant D as Toolbox and PostgreSQL
    participant W as Private dispatch
    L->>A: Search Sharding and plan three exercises by Friday
    A->>D: Check live membership, owned notes, tasks and busy times
    D-->>A: Sharding, Caching, Replication
    A-->>L: Preview Monday 09:00 IST
    L->>A: Request that exact slot
    A->>D: Save five-minute proposal, no event
    Note over A,D: Peer and second tenant cannot read or approve
    L->>A: BOOK_EVENT with key K
    A->>D: Recheck grant and versions, commit event and receipt
    D--xL: Response lost
    L->>A: Retry approval with K
    A->>D: Replay same receipt
    A-->>L: Same booking, one event
    Note over A,D: Another proposal is pending when membership is revoked
    L->>A: Approve pending proposal
    A-->>L: 403
    W->>D: Scan for eligible work
    D-->>W: No work, zero model calls
```

Completion and cancellation separately stop future dispatch. A changed task, calendar or expired proposal requires a new preview and explicit consent.

## Reproduction and evidence boundaries

The [current release sequence](IMPLEMENTATION_PHASES.md#local-acceptance-sequence) requires CPython 3.15. The results here are historical. The development interpreter was a verified isolated Python 3.12.16 installation. The original checkout environment was left intact. An independent fresh virtual environment passed installation of `requirements-dev.txt`, direct pin validation and `pip check`. Only disposable PowerShell processes received test settings. The five `TEST_POSTGRES_*` variables pointed to a private loopback PostgreSQL 18 cluster. Use one database suite at a time. Credentials and private deployment files do not belong in this record.

The following commands describe the local checks. Resolve `$python` to the verified interpreter, use a fresh disposable database and set `TEST_CHROMIUM` to an installed browser in that process. Stop on any nonzero exit code. The Windows suite used Chromium headless shell 1243. The standalone browser check also ran with installed Chrome.

```powershell
function New-PytestScratchPath {
    $base = Join-Path ([IO.Path]::GetTempPath()) ('pip-test-' + [guid]::NewGuid().ToString('N'))
    if (Test-Path -LiteralPath $base) { throw 'Choose another pytest path' }
    return $base
}
& $python -m pip check
& $python -m setup.verify_environment --expected 3.12
& $python -B -m pytest -p no:cacheprovider -o 'addopts=-q' --tb=short -ra --basetemp (New-PytestScratchPath) tests/test_console_browser.py
& $python -m ruff check .
& $python -m mypy main.py productivity_intelligence setup
& $python -B -m pytest -ra --tb=short --basetemp (New-PytestScratchPath)
& $python -m setup.evaluate_contracts
& $python -m setup.phase3_validate
& $python -m setup.runtime_probe
& $python -m pip_audit -r requirements.txt --timeout 10 --progress-spinner off
& $python -m pip_audit -r requirements-migrate.txt --timeout 10 --progress-spinner off
node --check productivity_intelligence/console/console.js
git diff --check
git diff --cached --check
```

The Python test fixtures substitute the vector type and embedding provider. They exercise SQL transactions, grants, migrations and separate processes. Chromium uses a temporary profile, loopback server and synthetic HTTP replies. The identity and reporting adapters use local doubles. The plan-mode probe must return `passed=false` and `cloud_accessed=false`. The [ledger](RELEASE_READINESS.md) records the counts and coverage boundary.

Additional checks used PyYAML `safe_load`, local Markdown link checks, Git Bash `bash -n`, ShellCheck and `gitleaks dir --redact=100 --no-banner`. The secret scan and Docker contexts used copies of tracked and nonignored untracked files from `git ls-files --cached --others --exclude-standard`. The local scan covers source contents, excluding private files and Git history. Four Dockerfiles were built with `docker --context desktop-linux build --pull=false` and local tags. Toolbox builds used cached bases and `--network=none`. The migration build initially lacked cached pip dependencies. The Python builds used the public package index. Inspections used `docker run --rm --network none` for both Python images and `docker create --network none` with `docker cp` for each Toolbox configuration. The stopped inspection containers were removed. Rebuild from a reviewed clean SHA for release digests.

| Local tag suffix `localcheck-8a7d4ed8` | Local image ID prefix | Inspection |
|---|---|---|
| `productivity-intelligence` | `a72942dbd4fc` | One agent package, 52 matching files, no private environment file, pip consistency |
| `productivity-migrate` | `7cb580c0e539` | 45 matching files, expected job imports, seed, full migration fingerprint, no private environment file, pip consistency |
| `productivity-toolbox` | `b5c33de1eb73` | Exact application tools manifest |
| `productivity-dispatch-toolbox` | `7ade86232013` | Exact private worker manifest |

## Proposed commits

No staging has taken place. Keep migrations contiguous. Include the matching tests, grants, migration inventory, configuration and documentation in each change. Split cross-cutting files such as `main.py`, `tools.yaml`, CI, the upgrade fixture and environment example by hunk. Keep the prefix checksum constant and advance the latest-version assertion at each migration. Revalidate the assembled commits before any push.

| Order | Proposed subject | Scope and origin |
|---|---|---|
| 1 | `build: verify direct pins and preserve the merged SQL prefix` | Inherited environment checks, migration ordering, deterministic CI checks and baseline tests. Add the Windows test instructions. |
| 2 | `fix: serialize manual and queued workflow checks` | Inherited 0023, workflow and dispatch code. Add race, terminal state, idle scan, crash and privilege regressions. |
| 3 | `fix: enforce personal ownership and bound privacy work` | Inherited specialist SQL binding and actor policy, 0024–0025, export batches, revoked-member erasure and grant tests. |
| 4 | `feat: page durable sessions and open tasks` | Inherited 0026–0027, session store, bounded task API and picker. Add long sparse revision tests and deterministic browser wait. |
| 5 | `feat: bind creates and exact bookings to durable receipts` | Inherited 0028–0029, action and booking APIs, approval UI, original browser assertions, workflow and replay tests. |
| 6 | `feat: verify invitations and live sessions through the console` | Continuation 0030, provider adapter, HTTP sessions, membership checks, authenticated console stream, keyboard and cleanup tests, learner journey. |
| 7 | `feat: serialize tenant quota admission and reconcile usage` | Continuation 0031, agent callbacks, multi-process tests and operational limits. |
| 8 | `feat: replay an ordered batch of task and note creates atomically` | Continuation 0032, explicit endpoint, normalized limits, collision, partial failure and concurrency coverage. |
| 9 | `fix: bound receipt retention and reconfirm revoked erasures` | Continuation 0033, maintenance counters, role policy, retry boundary tests and resumption. |
| 10 | `fix: require owner-confirmed calendar provenance` | Continuation 0034, review and planner checks, task revision invalidation, legacy console, DST and upgrade regressions. |
| 11 | `fix: bound personal analytics and reconcile without resubmission` | Extend inherited federation, cohort, CDC and budget contracts with preflight admission and single-job polling. |
| 12 | `fix: redact runtime diagnostics and validate measured load` | Extend inherited monitoring changes with logging, trace controls, sample and fixture evidence, tests and telemetry guide. |
| 13 | `feat: verify candidate provenance and rehearse component rollback` | Inherited build manifests, probe, recovery validation, shell and workflow protections. Add offline rollout checks, protected inputs, stage and independent recovery tests. |
| 14 | `docs: reconcile architecture, local evidence and gated operations` | Consolidate the existing ADRs, phase roadmap, operator checklist and verified working tree record. |

## Draft pull request

**Harden personal learning workflows, exact calendar consent and release verification through 0034**

### Motivation

Users need to recover a learning plan after a lost response, trust that private notes and time slots remain personal and avoid duplicate writes. Operators need a repeatable way to evaluate the same candidate across services before any live change.

### Behavior and compatibility

- Preserve the 0001–0022 history. Extend PostgreSQL and the private application and dispatch contracts. Keep Python, FastAPI, ADK, Toolbox, the internal events table and federated reporting.
- Require a live matching grant for personal operations. Accept invitations only after claim synchronization and verification. Bound console streaming and clear browser state on sign-out.
- Serialize tenant allowance reservations, preserve turn limits, page histories, replay ordered writes and fence stale work. Require exact calendar consent. Resolve ambiguous legacy times through an explicit owner decision.
- Bound expired-state maintenance, support privileged erasure after revocation and validate query costs before submission when an estimate is available.
- Redact diagnostics and bind load, recovery and per-component rollback review to the selected release. Keep the live promotion command unchanged.

### Verification and risks

See the [local acceptance record](RELEASE_READINESS.md) for browser, PostgreSQL, coverage, image and scan results. The previous master checks apply only to that master revision. Key risks include provider account permissions, orphaned claims, stale mixed-version services, quota holds after cancellation, retries beyond retention, unresolved legacy times, metadata exported by third parties and the provenance of operator-supplied evidence. External embedding costs can survive a rolled-back batch. Review policy defaults before release.

### Rollout and rollback

Hold production. After separate authorization, verify clean-commit CI, protected artifacts, restore and prior versions. Apply SQL before dependent Toolbox and app versions. Drain incompatible assistants before changing grants. Keep workers paused while testing independent roles and releases. Verify reviewed canary steps with external evidence. The existing shell promotion moves all assistant traffic. It cannot perform a partial step.

Stop on unauthorized access, duplicate effects, stale evidence, unexpected cost or failed objectives. Pause scheduling, then queue delivery, drain workers and restore each affected service or prior reporting routine independently. Reversing assistant traffic leaves schema, records, grant changes, receipts, jobs, Toolbox versions and reporting intact. If database recovery is required, restore out of place and reconcile erasures, grants and pending effects before serving. Follow the [operator checklist](OPERATOR_CHECKLIST.md) through verified shutdown.
