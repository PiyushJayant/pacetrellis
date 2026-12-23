# Phase 10 — Release, rollback and shutdown rehearsal

Updated 23 December 2026. **HOLD pending independent review and sign-off.** Branched `codex/phase-10-release-rollback-shutdown` from merged `master` (`3b5c0ec`, [PR #13](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/13)). Records the bootstrap/upgrade separation design, release-evidence binding review, `cleanup/cleanup_all.sh` failure-handling fix, CI coverage comparison, and offline acceptance evidence required by [IMPLEMENTATION_PHASES.md](IMPLEMENTATION_PHASES.md#phase-10--release-rollback-and-shutdown-rehearsal). All GCP services remain suspended; migrations 0001–0038 are unchanged (`8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`).

> **Mandatory stop:** Do **not** label this candidate `OFFLINE-QUALIFIED / LIVE-UNVERIFIED` until independent reviewers sign off on the candidate, scope, action list, and cleanup plan. Phase 11 remains **LOCKED**.

See also: [Phase 9 monitoring & evidence](PHASE_9_MONITORING_EVIDENCE.md), [rollout guide](ROLLOUT.md), [verified suspension](SHUTDOWN.md), [operator checklist](OPERATOR_CHECKLIST.md) and [release readiness](RELEASE_READINESS.md).

### Post-review implementation

- The explicit `bootstrap-assistant` action verifies absence through a successful scoped list, requires an immutable image, zero minimum and private invoker IAM, then checks IAM, the candidate digest and the initial 100% revision. A failed or interrupted install remains pending reconciliation. No automatic retry, traffic switch or teardown follows an ambiguous result.
- The [operation record](PHASE_5_AUTH_CONTROLS.md#post-review-operation-records) also applies to emergency suspension with a zero spend allowance. Maintain an independently reviewed emergency record for the exact checkout. No live operation was exercised here.
- [Image checks](../setup/image_contract.py) now compare all four local image payloads against the release inputs, including the two separate Toolbox manifests. The existing offline migration import and manifest smoke also remains in CI. The hosted audit consumes `requirements-dev.txt`, which includes runtime, migration and operator requirements. Source tests exercise archive and cleanup failures. A real four-image build, inspection, historical layer review and offline advisory audit still require their own evidence.

## Phase 10.1 — Separate bootstrap vs upgrade paths

| Path | Entry condition | Guardrails & ordering | Recovery |
|---|---|---|---|
| **Ordinary upgrade** (`deploy.sh full` / `assistant` / `runtime-promote`) | Requires one known ready baseline revision serving **100%** (`production_release` in [deploy.sh](../setup/deploy.sh)). Missing baseline blocks deployment. | Verify exact commit & 5-line `release-manifest.txt` → apply SQL migrations 0001–0038 (`migration_runner`) → deploy compatible shared Toolboxes (`app`, optional `dispatch`) & reporting routine → stage assistant candidate at 0% with rollback tag on baseline → probe/smoke → promote 5% → 25% → 100% via [stage_gate.py](../setup/stage_gate.py). | Roll back per component via [rollout.py](../setup/rollout.py) (traffic reversal never undoes writes, schema, IAM, or queues; keep scheduler/queue paused until reconciled). |
| **Restricted first install (bootstrap)** | Separate, explicitly approved window when no baseline exists. Never opens anonymous access (`allUsers` / `allAuthenticatedUsers` denied; invoker IAM check enabled). | Provision private VPC/AlloyDB (`NEVER`), least-privilege SAs, pinned Secret Manager versions, Identity Platform config → apply SQL 0001–0038 → deploy both Toolboxes private → deploy assistant private at 100% (no prior rollback tag) → run staging/production smoke → record initial `rollout_baseline` digest for all future upgrades. | Delete only verified run-owned bootstrap resources (never bulk cleanup for partial temp tests); verify absence via readback before closing the window. |
| **Compatibility & rollover** | Verified offline across SQL 0001–0038 clean + populated `0022` upgrade ([test_upgrade_postgres.py](../tests/test_upgrade_postgres.py)), dual Toolboxes, reporting routine rollback, jobs, optional worker, and assistant. | Keep previous-version client compatibility when evolving schema/contracts; stage DB credentials/secrets with pinned versions and verify readback before retiring prior versions; treat interrupted upgrades as uncertain until readback reconciles state. | Component-scoped rollback (`assistant`, `worker`, `toolbox`, `dispatch-toolbox`, `reporting`) verified in [test_rollout.py](../tests/test_rollout.py). |

## Phase 10.2 — Release, evidence and approval binding

Verified across [stage_gate.py](../setup/stage_gate.py), [rollout.py](../setup/rollout.py), [runtime_release.py](../setup/runtime_release.py), and their offline suites (`test_stage_gate.py`, `test_rollout.py`, `test_runtime_release.py`):

- Single-release binding enforces exact 40-hex commit SHA, protected workflow build record, 5-line `release-manifest.txt`, 4 immutable image digests (`assistant`, `toolbox`, `migrate`, `toolbox-dispatch`), 38-migration SHA-256 (`8dab73cb…9e791b428`), `baseline.json`, `change.json`, `probe.json`, `restore.json`, and `load.json`.
- Separate approval hashes (`ROLLOUT_BASELINE_SHA256`, `ROLLOUT_CHANGE_SHA256`), JSON uniqueness/finiteness/size checks, freshness bounds (≤1 h probe/load, ≤30 d restore), single traffic writer assumption, wrong-revision denial, missing-record denial, partial-update stop, and post-smoke candidate drift checks all passed offline.
- Rollback target (`rollback` tag) remains pinned to the prior baseline; traffic reversal leaves SQL history, persisted writes, IAM, and queues unchanged.

## Phase 10.3 — Cleanup failure handling and independent shutdown escalation

### Changes to [cleanup_all.sh](../cleanup/cleanup_all.sh) (superseding the Phase 5 note in [PHASE_5_AUTH_CONTROLS.md](PHASE_5_AUTH_CONTROLS.md))

- Added an explicit header warning: **`Full project teardown only. Never use cleanup_all.sh for temporary-resource cleanup.`**
- Require the [independently approved teardown inventory](TEARDOWN_INVENTORY.md), project and billing ownership, and exact managed IDs before the first deletion. Ambiguous matches or failed listings stop the operation.
- Accept only recognized single-command absence diagnostics. Both BigQuery output streams are checked. Permission failures, bare HTTP codes, mixed diagnostics and missing readback prevent success.
- Added optional dispatch cleanup and readback for `WORKER_SERVICE_NAME`, `${TOOLBOX_SERVICE_NAME}-dispatch`, `DISPATCH_SCHEDULER_NAME`, and `DISPATCH_QUEUE` when configured.
- Read back services, jobs, queues, policies, uptime checks, dashboards, log metrics and exclusions, BigQuery, Datastream, AlloyDB, Artifact Registry, secrets, service accounts, project grants, custom role, network resources and the managed budget. Scheduled KMS destruction needs separate follow-up.
- Prints `[OK] ... absence verified` **only** when `${#FAILURES[@]} -eq 0`; otherwise prints `[FAIL] Cleanup incomplete or uncertain (N issues): ...` and exits `1`.
- [Offline teardown regressions](../tests/test_cleanup_all.py) cover cancellation, scope drift, duplicate and cross-project budgets, failed and conflicting CLI responses, partial deletion and incomplete readback.

### Shutdown rehearsal, operator deadline and escalation path

- [shutdown.py](../setup/shutdown.py) and [test_shutdown.py](../tests/test_shutdown.py) verified failed/cancelled job checks (`check_executions`), scheduler pause before queue pause, drain evidence freshness (≤10 min UTC) and independent digest binding, worker revision inspection, leftover tags, positive `minScale` / manual scaling blockers, public IAM removal, and `STOPPED`/`NEVER` readback for both primary and read pool.
- **Why `full` auto-suspension is insufficient:** If a runner dies, times out, loses credentials, or fails after `deploy.sh full` moves state, `AUTO_SUSPEND_AFTER_DEPLOY=true` may never run or finish.
- **Independent operator deadline & escalation (mandatory for Phase 11):** Before any live window starts, record a hard UTC stop time (`window_end - shutdown_reserve`), a named human operator with independent console/CLI authority to disable billing and suspend resources if the runner disappears, and an escalation owner. Treat any unverified readback as an open incident requiring manual verification before closing the window.

## Phase 10.4 — CI coverage comparison and local acceptance

### CI coverage vs release requirements ([.github/workflows/ci.yml](../.github/workflows/ci.yml))

| Area | CI coverage | Gap / Phase 11.1 flag |
|---|---|---|
| Python pins, lint, types, tests | CPython 3.15 for release and 3.11–3.14 for compatibility. Each checks the interpreter, pins, Ruff, mypy, full pytest with PG 16 and headless Chrome. | Record results for each interpreter independently. Keep missing wheels or interpreters blocked. |
| Dependency advisories | CI specifies `pip-audit -r requirements-dev.txt`, including runtime, setup and migration pins. | Local qualification requires a complete offline advisory database. |
| Secret, shell, YAML checks | ShellCheck (`./setup ./cleanup`), Gitleaks, 8 YAML files. | Matches offline suite. |
| Local container images (4) | The release job specifies all four builds and [inspections](../setup/image_contract.py), including both Toolbox manifests. Both Python builds target `python:3.15-slim`. | Require actual local builds and inspections before sign-off. |
| External assurance | None (unsigned local builds, no hosted provenance/SBOM). | Flagged for Phase 11.1 / 11.2. |

### Offline verification record · 23 December 2026

| Check | Result |
|---|---|
| Environment & static analysis | Isolated Python 3.11.18 venv (159 packages, `PYTHON_DOTENV_DISABLED=1`, suspension flags set, `GOOGLE_APPLICATION_CREDENTIALS=/nonexistent`, proxy/metadata blackholed to `127.0.0.1:9`); disposable PostgreSQL 16.16 (`127.0.0.1:42917`, `pid=176107`, ownership verified); sandboxed Google Chrome (`/usr/bin/google-chrome`). `pip check`, `setup.verify_environment`, `ruff check .` (`All checks passed!`), `mypy main.py productivity_intelligence setup` (`Success: no issues found in 81 source files`). |
| Targeted Phase 10 pytest (`task-1120`) | **525 passed, 0 failed, 0 errors, 0 skips, 1 warning in 54.02s** (`StarletteDeprecationWarning`) across `test_stage_gate.py`, `test_rollout.py`, `test_runtime_release.py`, `test_upgrade_postgres.py`, `test_shutdown.py`, `test_cleanup_all.py`, `test_repository_contracts.py`, `test_phase5_shell.py`, `test_phase0_release.py`, `test_operator_gates.py`, and `test_console_browser.py`. Full suite runs in PR #14 GitHub Actions CI. |
| Contracts, probes & source checks | `setup.evaluate_contracts` (22 cases OK); `setup.phase3_validate` (`pass`, 38 migrations, SHA-256 `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`, `cloud_accessed=False`); `setup.runtime_probe` (`mode=plan`, `passed=False`, `cloud_accessed=False`); `setup.staging_probe` (`mode=plan`, `environment=staging`, `promotion_eligible=False`, `passed=False`, `cloud_accessed=False`); YAML (8/8); `bash -n` & `shellcheck -x` (9/9); `node --check productivity_intelligence/console/console.js` (OK); `git diff --check` (OK); `gitleaks` (92 commits: `no leaks found`). |
| Unavailable offline external checks | `docker images` was empty on this VM (no cached base layers), so offline `--network=none` rebuild/inspection of all 4 images could not run here (all 4 build in PR #14 CI; prior cached inspection recorded in [PHASE_0_BASELINE.md](PHASE_0_BASELINE.md)). Offline `pip-audit` DB was unavailable with egress blocked (runs for `requirements.txt` in PR #14 CI; full multi-file advisory check flagged for Phase 11.1). |

## Open gates before Phase 11

- Independent human review and sign-off of candidate, scope, action list, and cleanup plan (required before applying `OFFLINE-QUALIFIED / LIVE-UNVERIFIED`).
- External assurance flagged for Phase 11.1: `pip-audit` across `requirements-migrate.txt` and `requirements-setup.txt`, offline inspection of both Toolbox images in CI, signed build provenance/SBOM, and live suspension/billing readback.
- All offline phases (0–10) are now drafted through PR #14; Phase 11 remains **LOCKED** with zero live actions approved.
