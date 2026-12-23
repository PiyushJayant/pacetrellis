# Phase 4B — Reporting correctness and CDC lock

Updated 23 December 2026. **HOLD pending independent review and sign-off.** Branched `codex/phase-4b-reporting-cdc-lock` from merged `master` (`a50b5ff`, [PR #7](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/7)). Records the **4B.1–4B.4** defect fixes, shadow-candidate isolation and credential-rollover procedure, and offline verification evidence required by [IMPLEMENTATION_PHASES.md](IMPLEMENTATION_PHASES.md#phase-4b--reporting-correctness-and-cdc-lock) and [ADR 003](adr/003-analytics-evolution-and-billing-boundary.md). Federated v2 remains the release target; native v3 remains a dormant counts-only contract. All GCP services remain suspended; no cloud calls, Datastream resources, publications, replication slots or CDC connections were created.

See also: [ADR 003](adr/003-analytics-evolution-and-billing-boundary.md), [Phase 0 baseline](PHASE_0_BASELINE.md), [Phase 1 identity](PHASE_1_IDENTITY_ACCESS.md), [Phase 2 AI quality & quotas](PHASE_2_AI_QUALITY_LIMITS.md), [Phase 3 workflows & dispatch](PHASE_3_WORKFLOWS_DISPATCH.md), [Phase 4A privacy maintenance](PHASE_4A_PRIVACY_MAINTENANCE.md) and [release readiness](RELEASE_READINESS.md).

## Summary of defects fixed

### 4B.3 — CDC trigger evaluator ([evaluate_cdc_trigger.py](../setup/evaluate_cdc_trigger.py))
- **Before:** Missing `sample_count` silently defaulted to `100`, `p99 > 10s` triggered `migrate_to_native` without 7 sustained days, non-finite/bool/unordered values were accepted, and evidence lacked source/window binding and independent review.
- **After (`schema_version = 3`):**
  - `sample_count` is mandatory (`type is int`, `>= 100`).
  - **Every** hard trigger (`p95_sustained > 5s`, `p99_sustained > 10s`, `read_pool_cpu_sustained > 70%`, `crud_degradation_sustained > 10%`, `concurrency_sustained >= 10`) requires `sustained_days >= 7` **and** a measurement window (`window_end - window_start`) spanning at least `sustained_days`. Transient spikes (6 days) produce `recommendation = "investigate"` with zero hard triggers.
  - Enforces finite typed numbers (rejects `bool`, `NaN`, `Infinity`, strings, negatives, `cpu > 100`) and ordered percentiles (`p99_seconds >= p95_seconds`).
  - Requires canonical `source` (optional `--expected-source` match), timezone-aware `window_start`, `window_end` and `measured_at` (≤24h old), strict JSON parsing (rejects duplicate keys and `NaN`/`Infinity`), and independent review (`status = "approved"`, non-placeholder `reviewer != producer`, fresh `reviewed_at >= window_end`).
  - Existing warning and hard thresholds are preserved verbatim; `automatic_change_performed` is always `false`.

### 4B.4 — Datastream lifecycle safety ([datastream_setup.sh](../setup/datastream_setup.sh))
- **Before:** `describe >/dev/null 2>&1 || create` treated auth/permission/network failures as absence; `stream_created=true` was set *before* creation succeeded or was read back; rollback blindly ran `streams delete` and `cdc-cleanup`; and `local` trap variables inside `start()` caused `unbound variable` errors under `set -u` once `start()` returned.
- **After:**
  - `describe_or_absent()` captures stderr and distinguishes `exists` (rc `0`), confirmed `absent` (`NOT_FOUND` / `was not found` / `does not exist`), and inspection failures (fails closed without creating or deleting anything).
  - `stream_owned` is set to `true` **only** after `streams create` succeeds **and** a subsequent `streams describe` readback confirms presence.
  - Trap variables (`temporary_directory`, `creation_attempted`, `stream_owned`, `db_objects_owned`, `activation_complete`) are script-scoped so `set -u` never aborts rollback cleanup.
  - Interrupted creation prints an operator warning and never deletes unknown/shared streams. Pre-existing streams are never deleted on update failure. `cdc-cleanup` remains guarded behind `db_objects_owned=true` (false by default until ownership is confirmed), preserving per-execution `APPROVED_JOB_SCOPE` verification in [test_job_guard.py](../tests/test_job_guard.py) without risking shared publications or replication slots.

### 4B.2 — Isolated candidate routine & verified rollback ([bigquery_setup.py](../setup/bigquery_setup.py))
- Extracted `render_procedure_sql()` and `routine_checksum()` (SHA-256).
- Added `--candidate-procedure` (`candidate_procedure_id`): installs an isolated shadow routine (must differ from `BIGQUERY_ANALYTICS_PROCEDURE`) **without** dropping legacy views or modifying the live routine.
- Added `--snapshot-dir` (`snapshot_dir`): reads the existing routine via `get_routine()` (handling `StandardSqlDataType.type_kind` enum names safely) and persists `prior.sql` and `prior.json` (`target`, `ddl_sha256`, aligned with [rollout.py](../setup/rollout.py#L227-L233)) before replacing a live routine.
- Added `--rollback-sql` / `--expected-sha256` (`rollback_routine()`): verifies checksum and target procedure name, and **rejects** any DDL matching `CREATE VIEW`, `task_summary` or `daily_activity` so unscoped views can never be restored.
- Default 7-argument behavior invoked by [deploy.sh](../setup/deploy.sh#L483-L491) remains unchanged.

## Phase 4B.2 — Staged, reversible analytics-credential rollover

Execute only during an approved Phase 5 / Phase 11 window, with **zero secret values printed** to stdout, stderr, logs or shell history:

1. **Snapshot current state.** Record the current numeric Secret Manager version of `ANALYTICS_DB_SECRET`, the current BigQuery connection resource identifier (`${BIGQUERY_CONNECTION_ID}`), and capture a live routine snapshot (`--snapshot-dir`) containing `prior.sql` and its SHA-256. Keep `ANALYTICS_BACKEND=federated`.
2. **Add candidate DB credential version.** Provision a new secret version (numeric `^[1-9][0-9]*$`, never `latest`) for `ANALYTICS_DB_SECRET` containing the rotated password for the dedicated read-only `ANALYTICS_DB_USER` role (`productivity_analytics` only; `default_transaction_read_only = on`). Do not disable the prior numeric version yet.
3. **Update BigQuery connection or shadow target.** Point a candidate/updated connection credential at the new numeric secret version without altering `productivity_app` or `productivity_privacy` credentials.
4. **Read-only validation point.** Execute a single bounded read-only probe (`CALL` against the isolated candidate procedure with `job_retry=None`, `use_query_cache=false`, explicit byte/timeout limits, and a synthetic active tenant/subject) and verify:
   - expected row schema and `personal_v1:<timezone>` contract,
   - zero rows for a disabled/revoked member and for cross-tenant requests,
   - `42501` denial if the credential attempts writes or `public.subjects` reads,
   - `gcloud` / Python output logs contain only resource names and numeric version IDs, never password material.
5. **Cut over or revert.**
   - **Promote:** Once read-only validation passes and reviewers sign off, switch the active connection/routine target and observe error rate and latency. Retain the prior numeric secret version enabled through the rollback soak window before scheduling disablement.
   - **Rollback:** Immediately revert the connection credential to the prior numeric secret version and (if the procedure changed) run `python -m setup.bigquery_setup --rollback-sql prior.sql --expected-sha256 <ddl_sha256>`. Never restore unscoped views (`task_summary`, `daily_activity`).

## Phase 4B.1 — Reporting verification matrix

| Contract | Verified in |
|---|---|
| Daily & monthly outcomes, timezone boundaries (`Asia/Kolkata`), older task completion vs period cohort rate | [test_bigquery_setup.py](../tests/test_bigquery_setup.py) (`test_federated_payload_is_private_and_distinguishes_cohorts_from_activity`, `test_federated_monthly_grain_and_empty_future_window` on PG 16.16) |
| Server-bound tenant/subject, peer/other-tenant exclusion, synthetic exclusion, disabled & revoked member exclusion | [test_bigquery_setup.py](../tests/test_bigquery_setup.py), [test_analytics_tools.py](../tests/test_analytics_tools.py) (`test_verified_identity_binds_each_report_even_with_a_shared_client`) |
| Retained whole days, inverted ranges, byte/time limits, single-job retries (`job_retry=None`) | [test_analytics_tools.py](../tests/test_analytics_tools.py) |
| Empty activity & future date window return `[]` without invented counts or rates | [test_analytics_tools.py](../tests/test_analytics_tools.py) (`test_empty_and_future_ranges_return_empty_rows_without_invented_rates`), [test_bigquery_setup.py](../tests/test_bigquery_setup.py) |
| Native v3 counts-only boundary (cannot imply cohort parity or return `completion_rate`) | [test_analytics_tools.py](../tests/test_analytics_tools.py) (`test_native_mode_cannot_return_cohort_columns`), [test_cdc_contract.py](../tests/test_cdc_contract.py) (empty two-source comparison rejected, `CDC_ACCEPT_COUNTS_ONLY=true` required) |
| Shadow candidate install, prior DDL snapshot, checksum rollback & unscoped view refusal | [test_bigquery_setup.py](../tests/test_bigquery_setup.py) (`test_candidate_shadow_install_leaves_live_routine_and_views_untouched`, `test_snapshot_and_verified_rollback_refuse_tampering_and_views`) |
| CDC evidence evaluator v3 (missing/sparse `sample_count`, 7-day requirement for all 5 hard triggers, finite/typed/ordered metrics, source/window/freshness/review binding, strict JSON) | [test_cdc_contract.py](../tests/test_cdc_contract.py), [test_enterprise_phases.py](../tests/test_enterprise_phases.py) |
| Datastream `describe_or_absent`, interrupted creation, readback failure, pre-existing stream preservation, owned rollback, `EXIT` trap scope | [test_cdc_contract.py](../tests/test_cdc_contract.py) (`test_datastream_setup_distinguishes_absence_and_protects_unowned_resources`), [test_job_guard.py](../tests/test_job_guard.py), [test_phase5_shell.py](../tests/test_phase5_shell.py) |

## Offline verification record · 23 December 2026

| Check | Result |
|---|---|
| Environment & static analysis | Python 3.11.18 (159-package venv), `pip check` (`No broken requirements found.`), `setup.verify_environment` (`Installed development packages match the direct requirements.`), `ruff check` (`All checks passed!`), `mypy main.py productivity_intelligence setup` (`Success: no issues found in 80 source files`) |
| Phase 4B targeted pytest (`task-613`) | Disposable PG 16.16 (`127.0.0.1:46209`, `pid=112473`, ownership verified via `host(inet_server_addr())`): **400 passed, 0 failed, 0 warnings in 9.55s** across `test_analytics_tools.py`, `test_bigquery_setup.py`, `test_cdc_contract.py`, `test_enterprise_phases.py`, `test_phase5_shell.py`, `test_repository_contracts.py`, `test_operator_gates.py`, `test_rollout.py` and `test_job_guard.py`. Full test suite runs automatically in PR #8 GitHub Actions CI. |
| Contracts, plans & scripts | `setup/evaluate_contracts.py` (22 cases OK); `setup.phase3_validate` (`status=pass`, 38 migrations, SHA-256 `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`, `cloud_accessed=false`, `cloud_change_performed=false`); `setup.runtime_probe` (`mode=plan`, `passed=false`, `cloud_accessed=false`); YAML (8/8); `bash -n` & `shellcheck` (9/9); `node --check productivity_intelligence/console/console.js` (`NODE_OK`) |

## Open live gates

- Live AlloyDB read-pool/federated query plan, actual scan byte cost, and staged `ANALYTICS_DB_SECRET` rollover remain open under Phase 11.5.
- Datastream/CDC remains completely dormant (`ENABLE_DATASTREAM=false`); zero streams, publications, slots or CDC connections exist.
- Independent review and sign-off remain open; Phase 5 has not started.
