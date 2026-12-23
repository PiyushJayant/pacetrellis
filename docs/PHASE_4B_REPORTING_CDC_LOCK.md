# Phase 4B — Reporting correctness and CDC lock

Updated 23 December 2026. **HOLD pending independent review and sign-off.** Branched `codex/phase-4b-reporting-cdc-lock` from merged `master` (`a50b5ff`, [PR #7](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/7)). Records the **4B.1–4B.4** defect fixes, shadow-candidate isolation and credential-rollover procedure, and offline verification evidence required by [IMPLEMENTATION_PHASES.md](IMPLEMENTATION_PHASES.md#phase-4b--reporting-correctness-and-cdc-lock) and [ADR 003](adr/003-analytics-evolution-and-billing-boundary.md). Federated v2 remains the release target; native v3 remains a dormant counts-only contract. All GCP services remain suspended; no cloud calls, Datastream resources, publications, replication slots or CDC connections were created.

See also: [ADR 003](adr/003-analytics-evolution-and-billing-boundary.md), [Phase 0 baseline](PHASE_0_BASELINE.md), [Phase 1 identity](PHASE_1_IDENTITY_ACCESS.md), [Phase 2 AI quality & quotas](PHASE_2_AI_QUALITY_LIMITS.md), [Phase 3 workflows & dispatch](PHASE_3_WORKFLOWS_DISPATCH.md), [Phase 4A privacy maintenance](PHASE_4A_PRIVACY_MAINTENANCE.md) and [release readiness](RELEASE_READINESS.md).

## Summary of defects fixed

### 4B.3 — CDC evidence after the Phase 0–10 review

The [evaluator](../setup/evaluate_cdc_trigger.py) uses schema 4. It has no activation path. Retain the raw measurement source and signed review separately from the JSON. A matching SHA-256 identifies the reviewed bytes. The independent approval for `cdc-start` binds that checksum and the authorized resources.

- Set `source` to the exact `PROJECT_ID/REGION/ANALYTICS_ALLOYDB_INSTANCE` used by the reporting workload. The verification CLI requires `--expected-source` and [the wrapper](../setup/datastream_setup.sh) supplies the configured value.
- Supply aggregate `p95_seconds`, `p99_seconds`, `read_pool_cpu_percent`, `crud_degradation_percent`, `concurrent_users`, `sample_count` and `sustained_days`. Add a `daily_metrics` array. Each object repeats those fields except `sustained_days` and supplies its own timezone-aware `window_start`. Each row represents 24 hours. Ordered UTC intervals must cover the full window without gaps or overlaps. Require at least 100 samples per row and an aggregate count equal to their sum.
- Every claimed trigger must hold each day for at least seven consecutive days. The limits remain p95 >5 s, p99 >10 s, read-pool CPU >70%, CRUD degradation >10% and concurrency ≥10. Alternating triggers and transient spikes cannot authorize activation. Counts require integers, measurements must be finite, and p99 cannot be lower than p95.
- Require `window_end ≤ measured_at ≤ reviewed_at ≤ now`, a measurement window ending within the past 24 hours and a separate reviewer. Repackaging or reviewing stale measurements cannot extend their validity. The evaluation CLI accepts `--measured-at` and otherwise uses the window end. Older evidence must be collected again. The threshold only signals a need for review.

### 4B.4 — Datastream recovery after interrupted preparation

[Stream handling](../setup/datastream_setup.sh) inspects the stream before any database preparation. A single explicit `NOT_FOUND` status permits creation. Uncertain status, permission failures and mixed diagnostics stop the operation. [Database preparation](../setup/cdc_database.py) inspects both objects before any writes. For an existing stream it only checks the existing publication and inactive local pgoutput slot. For a new stream it requires both names to be unused, creates a dedicated pair and verifies their scope, run ID and initial confirmed slot position. The only permitted table is `public.analytics_export_events`.

The script records stream ownership only after successful creation and matching run-label readback. On failure it deletes only its own confirmed `CREATED` stream. It must read back absence before asking the separately scoped cleanup job to remove the pair. Cleanup rechecks the publication, run ID, inactive slot and exact position and confirms both objects are gone. A pre-existing stream, uncertain result, changed slot, failed deletion or ambiguous readback leaves the operation on **HOLD**. The script reports the stream, publication, slot and run ID for reconciliation.

Logical slots can survive transaction rollback. After any interrupted or uncertain preparation, preserve the job record, inspect the stream, verify ownership against the publication marker and slot inventory, and monitor retained WAL. Obtain independent authorization for manual recovery. Never infer ownership from a name or retry by deleting a pre-existing pair. A process kill may prevent the exit trap from running. Reconcile every incomplete execution before retrying.

### 4B.2 — Reversible reporting changes

The [installer](../setup/bigquery_setup.py) requires the guarded `analytics` action. Use the same candidate configuration and procedure name through all steps. Set `ANALYTICS_SNAPSHOT_DIR` to a protected absolute path outside the repository on each runner. Keep every path component free of symlinks. Each change needs an independent approval for its operation. Keep the prior connection and role usable and serialize all changes to this routine.

1. Set `ANALYTICS_OPERATION=shadow` with a fresh, protected directory path. The installer checks the existing five-input scoped v2 routine, saves its DDL to `prior.sql` and creates a distinct shadow without replacing existing routines or changing views. A successful readback of both definitions produces `prior.json`, which binds the random run ID, live and shadow names, region and checksums. On a different protected runner transfer the exact bytes of `prior.json` and `prior.sql` without newline or encoding changes. A new installation records the absence of an earlier routine. Reconcile any incompatible signature or dataset encryption mismatch separately.
2. Test current and candidate client calls against this shadow using the limited read-only fixture below. Review the saved SQL, candidate connection, output and rollback evidence independently. Record the exact SHA-256 of `prior.json` as `ANALYTICS_APPROVAL_SHA256` in the approved promotion. The local `--preflight-promotion` check validates the bundle and regenerated candidate without contacting a provider.
3. Set `ANALYTICS_OPERATION=promote`. The installer checks the approved shadow, the live state and the approved snapshot before retiring unscoped views and switching the routine. A bootstrap uses create-only DDL. Deployment and full release require this approved promotion. Readback must match the approved result.
4. On interruption, preserve the original bundle. With a fresh rollback approval for its digest, set `ANALYTICS_OPERATION=rollback` and use the guarded `analytics` action. This restores the previous definition or removes a verified new installation with no predecessor. It verifies the resulting state and refuses unrelated live changes. A retry after successful rollback makes no further change. Never restore `task_summary` or `daily_activity`. Keep the bundle and shadow for the rollback window, then retire the verified shadow with separate owner approval.

### Staged analytics credential rollover

These steps require a separately approved live window. Offline tests use simulated connections only. Keep `ANALYTICS_BACKEND=federated` and store no password in logs, history or evidence.

1. Record the prior connection, login and enabled numeric secret version. [Migration](../setup/migrate.py) sets a reporting password only when it creates the role. An interrupted bootstrap can leave a disabled role. Have the database owner reconcile it before any promotion.
2. Have the database owner provision a separate restricted candidate login inheriting the reporting grants. Explicitly set read-only defaults and bounded timeouts on that login. Verify the absence of elevated privileges, direct subject-table access and write grants. Preserve the original login and secret. A second secret version alone cannot keep two passwords valid on one PostgreSQL login.
3. Use a new `BIGQUERY_CONNECTION_ID` and the approved create-only `analytics-connection` action with `ANALYTICS_OPERATION=shadow`, a distinct `ANALYTICS_CONNECTION_USER` beginning with `reporting_`, a dedicated `ANALYTICS_CONNECTION_SECRET` beginning with `reporting-` and a pinned positive numeric `ANALYTICS_CONNECTION_SECRET_VERSION`. Then install the shadow using that connection. Keep `ANALYTICS_DB_USER` unchanged in the migration job.
4. Exercise the candidate and current client using bounded calls with `job_retry=None`, cache disabled and explicit byte and time ceilings. Require the expected `personal_v1:<timezone>` result for an active synthetic member, zero rows for revoked and cross-tenant requests, and permission denial for writes and direct `public.subjects` reads. Record only resource identifiers, numeric versions and outcomes. Stop before promotion on any failure.
5. Promote the reviewed routine, check readers again and retain both working credentials during the rollback window. Roll back the routine to its previous connection on failure. Verify readers again before retiring either connection, login or secret under separate approval. The [offline test](../tests/test_bigquery_setup.py) exercises application calls, version selection, switchback and secret-output checks with fake clients. Database permissions, credential validity, provider readback and live costs remain unverified.

## Phase 4B.1 — Reporting verification matrix

| Contract | Verified in |
|---|---|
| Daily & monthly outcomes, timezone boundaries (`Asia/Kolkata`), older task completion vs period cohort rate | [test_bigquery_setup.py](../tests/test_bigquery_setup.py) (`test_federated_payload_is_private_and_distinguishes_cohorts_from_activity`, `test_federated_monthly_grain_and_empty_future_window` on PG 16.16) |
| Server-bound tenant/subject, peer/other-tenant exclusion, synthetic exclusion, disabled & revoked member exclusion | [test_bigquery_setup.py](../tests/test_bigquery_setup.py), [test_analytics_tools.py](../tests/test_analytics_tools.py) (`test_verified_identity_binds_each_report_even_with_a_shared_client`) |
| Retained whole days, inverted ranges, byte/time limits, single-job retries (`job_retry=None`) | [test_analytics_tools.py](../tests/test_analytics_tools.py) |
| Empty activity & future date window return `[]` without invented counts or rates | [test_analytics_tools.py](../tests/test_analytics_tools.py) (`test_empty_and_future_ranges_return_empty_rows_without_invented_rates`), [test_bigquery_setup.py](../tests/test_bigquery_setup.py) |
| Native v3 counts-only boundary (cannot imply cohort parity or return `completion_rate`) | [test_analytics_tools.py](../tests/test_analytics_tools.py) (`test_native_mode_cannot_return_cohort_columns`), [test_cdc_contract.py](../tests/test_cdc_contract.py) (empty two-source comparison rejected, `CDC_ACCEPT_COUNTS_ONLY=true` required) |
| Shadow candidate install, prior DDL snapshot, checksum rollback & unscoped view refusal | [test_bigquery_setup.py](../tests/test_bigquery_setup.py) (`test_candidate_shadow_install_leaves_live_routine_and_views_untouched`, `test_snapshot_and_verified_rollback_refuse_tampering_and_views`) |
| CDC evidence evaluator v4 (missing/sparse `sample_count`, 7-day requirement for all 5 hard triggers, finite/typed/ordered metrics, source/window/freshness/review binding, strict JSON) | [test_cdc_contract.py](../tests/test_cdc_contract.py), [test_enterprise_phases.py](../tests/test_enterprise_phases.py) |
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
