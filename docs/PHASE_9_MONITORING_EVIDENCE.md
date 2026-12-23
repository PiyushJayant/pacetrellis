# Phase 9 — Monitoring, performance and evidence

Updated 23 December 2026. **HOLD pending independent review and sign-off.** Branched `codex/phase-9-monitoring-evidence` from merged `master` (`6dee774`, [PR #12](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/12)). Records the telemetry, monitoring, load-evidence, and staging-probe audit, security fixes, Phase 11 preparation artifacts (fixture inventory, load profiles, cleanup manifest, and measurement worksheet), and offline verification required by [IMPLEMENTATION_PHASES.md](IMPLEMENTATION_PHASES.md#phase-9--monitoring-performance-and-evidence). All GCP services remain suspended; migrations 0001–0038 are unchanged (`8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`).

See also: [telemetry policy](TELEMETRY.md), [Phase 8 console & user journey](PHASE_8_CONSOLE_JOURNEY.md), [operator checklist](OPERATOR_CHECKLIST.md), [rollout guide](ROLLOUT.md) and [release readiness](RELEASE_READINESS.md).

## Audit findings and changes

- **Fixed CLI token-stripping inconsistency (Phase 9.1):**
  - [observability_inventory.py](../setup/observability_inventory.py#L142-L145) and [monitoring_apply.py](../setup/monitoring_apply.py#L41-L44) previously removed only `SMOKE_ID_TOKEN` from subprocess `env`, leaving `ASSISTANT_INVOKER_TOKEN` exposed to child CLI processes (unlike [runtime_probe.py](../setup/runtime_probe.py#L53-L56)). Both now strip `{"SMOKE_ID_TOKEN", "ASSISTANT_INVOKER_TOKEN"}`.
  - Extended [test_inventory_drift.py](../tests/test_inventory_drift.py) (`test_gcloud_json_strips_tokens_and_redacts_errors`) and [test_monitoring_apply.py](../tests/test_monitoring_apply.py) (`test_create_missing_resources_from_full_spec_in_dependency_order`) to assert both tokens are stripped and subprocess errors never leak secrets or raw `__cause__`.
- **Cross-path log redaction coverage (Phase 9.1):** Added `test_phase9_path_redaction_across_runtime_paths` in [test_observability.py](../tests/test_observability.py) exercising success, failure, and `TimeoutError` redaction across API (`productivity.request`), model (`productivity.model`), Toolbox (`productivity_intelligence.tools`), reporting (`productivity_intelligence.analytics_tools`), worker (`productivity_intelligence.dispatch`), and privacy (`setup.privacy_job`, mapped to `"dependency"` / `"diagnostic details withheld"`) loggers.
- **Added non-promotable staging read probe (Phase 9.3):** Created [staging_probe.py](../setup/staging_probe.py) leaving [runtime_probe.py](../setup/runtime_probe.py) completely untouched and strict. Reuses `runtime_probe.PATHS`, `_read`, and `_shape` with separate `ENVIRONMENT=staging`, `COST_PROFILE=staging`, `STAGING_PROJECT`, `STAGING_ASSISTANT_HOST`, `STAGING_SMOKE_ID_TOKEN`, and optional `STAGING_ASSISTANT_INVOKER_TOKEN`, rejects collisions with `PRODUCTION_PROJECT` / `PRODUCTION_ASSISTANT_HOST`, never falls back to `SMOKE_ID_TOKEN`, and hardcodes `"evidence_type": "staging_runtime_probe"`, `"environment": "staging"`, `"promotion_eligible": False`. Verified in [test_staging_probe.py](../tests/test_staging_probe.py) including proving `runtime_release._probe(...)` rejects staging output even with copied matching release SHA, manifest SHA-256, and revision.

## Phase 9.1 — Telemetry, alerts and redaction matrix

| Signal area | Current coverage | Open gap / Phase 11 gate |
|---|---|---|
| Readiness & startup | `productivity_startup_failures` (`STARTUP TCP probe failed`) across assistant, Toolbox, and optional worker ([monitoring_spec.py](../setup/monitoring_spec.py#L57-L59)). | External alert channel delivery untested. |
| Latency & 5xx | `p95 latency` (`run.googleapis.com/request_latencies`) and `5xx rate` (`run.googleapis.com/request_count`, `5xx`). | Real Cloud Run distribution alignment unverified. |
| Authorization | `productivity_toolbox_authorization_failures` (Toolbox `401`/`403`). | Cross-service IAM denial alerts unverified live. |
| Query & MCP failures | `productivity_bigquery_errors` and `productivity_mcp_failures` matched to real emitted logs ([test_runtime_monitoring.py](../tests/test_runtime_monitoring.py)). | Live log-based metric ingestion unverified. |
| Database saturation | `AlloyDB connections` (`total_connections`) and `analytics read pool CPU` (`maximum_utilization`). | Real instance metrics unverified while suspended. |
| Worker & dispatch | Alert on sustained positive queue depth and excessive delivery delay. A read-only [SQL snapshot](../setup/runtime_metrics.sql) measures queue age and expired goal/workflow leases. | Use `python -m setup.runtime_monitoring --service NAME --queue QUEUE --region REGION --backlog-snapshot FILE` on the numeric dispatch backlog column. A separately approved global-resource log ingestion path is required for snapshot alerts. The formatter does not upload. |
| Quota stops & privacy jobs | Policies select structured tenant quota, unavailable quota and model budget denials, plus failed Cloud Run privacy job executions. | Verify delivery and recovery separately. |
| Redaction & exporters | Allowlisted JSON/text log fields, hashed `request_id`, constant span names, ADK/GenAI content capture disabled ([test_runtime_tracing.py](../tests/test_runtime_tracing.py), [test_observability.py](../tests/test_observability.py)). | External OTLP and provider exporters remain off pending collector-side verification in Phase 11. |

## Phase 9.2 — Evidence separation, fixture inventory, load profiles and measurement worksheet

### Evidence-class separation

| Class | Source | Proves | Promotion eligible? |
|---|---|---|---|
| Liveness & readiness | `/health`, `/healthz`, `/readyz` | Process and DB readiness only. | No |
| Registered agents | App/ADK agent registry | Loaded agent graph metadata only. | No |
| Staging 5-read rehearsal | [staging_probe.py](../setup/staging_probe.py) | Five protected reads on separate staging target (`staging_runtime_probe`). | **No** (`promotion_eligible: false`) |
| Production 5-read probe | [runtime_probe.py](../setup/runtime_probe.py) | Pinned production candidate before/after 5 authenticated reads (`runtime_probe` v2, ≤1 h old). | Yes (paired with restore + load) |
| End-to-end smoke | [smoke_test.py](../setup/smoke_test.py) | Direct Toolbox CRUD, synthetic ledger (`is_synthetic=true`), optional chat check. | No (infrastructure check only) |
| Diagnostic load | [load_test.py](../setup/load_test.py) default (`20` samples) | Runner wiring and rough local timing only. | **No** (rejected by [rollout.py](../setup/rollout.py#L155)) |
| Sustained load | [load_test.py](../setup/load_test.py) with promotion profile | Exact 1M or 10M personal events, ≥100 successes / ≤200 attempts, peak ≥5, elapsed ≥30 s, p95 ≤5 s, p99 ≤10 s, error rate ≤1%, ≤1 h old. | Yes (validated by [rollout.py](../setup/rollout.py#L130-L175)) |

### Independent owner inventory and promotion checks

[load_inventory.py](../setup/load_inventory.py) generates a deterministic seed specification for a fresh UUID run, tenant, subject and inclusive date range. It performs no inserts. A separately approved fixture operator must observe zero prior rows and verify the four counts independently from the base tables before a load run. The protected record is an exact JSON object with `schema_version=1`, `evidence_type=base_table_inventory`, timezone-aware `generated_at` within one hour, `release_sha`, `project`, `region`, `timezone`, `isolated_owner=true`, `before_rows=0`, `plan`, `seed_sha256` and `observed`. Hash the compact sorted JSON bytes of `fixture_plan(...)` for `seed_sha256`. Both `plan.expected` and `observed` require one quarter of the total in each of `tasks_created`, `tasks_completed`, `notes_created` and `events_scheduled`. Equal totals with a different mix fail.

Pass `LOAD_INVENTORY_PATH` outside the checkout and its separately reviewed `LOAD_INVENTORY_SHA256` in the operation records for both `load` and `runtime-promote`. Set `RELEASE_SHA` or use the protected workflow commit. Keep raw owner identifiers in the restricted inventory only. Load evidence contains its digest and the independently observed counts.

Each rollout change pins the SHA-256 of the exact private `cleanup.json` bytes in `load_cleanup_sha256`. Supply `schema_version=1`, `evidence_type=load_cleanup`, `inventory_sha256`, `load_sha256`, the same `run` UUID, and a timezone-aware `generated_at` after the load and before approval. Include exact `removed` and zero `remaining` counts for `tasks`, `notes`, `events` and `activity_events`, plus zero `open_jobs` and `temporary_paths_remaining`. Preserve the detailed job and path ledger separately. Every traffic stage reopens the separately approved inventory and checks the owner, counts, fixture size, range, release, timestamps and cleanup. Reject any owner that coincides with the demo or bootstrap identities. The independent observer remains responsible for the actual readback.


- **Isolation:** Dedicated synthetic `tenant_id` (UUID) and `subject_id` (UUID) provisioned solely for the approved load window. Set `is_synthetic=false` only on isolated fixture rows eligible for personal reporting; keep smoke rows marked `is_synthetic=true`.
- **Independent pre-run inventory:** Record before running `load_test.py`: `seed_run_id`, `release_sha`, `project`, `region`, `tenant_id` (stored out-of-band, never in evidence JSON), `subject_id` (out-of-band), `date_window_start`, `date_window_end`, `timezone`, expected counts by `event_type` (`task_created`, `task_completed`, `note_created`, `event_scheduled`), total `expected_fixture_events` (`1_000_000` or `10_000_000`), and SHA-256 of the seed manifest.
- **Evidence rejection rules enforced offline:** [rollout.py](../setup/rollout.py#L130-L175) and [runtime_release.py](../setup/runtime_release.py#L41-L89) reject missing files, symlinks, duplicate JSON keys, extra/missing fields, non-finite numbers, wrong commit/manifest/migration SHA, wrong fixture size, `<100` or `>200` samples, peak concurrency `<5`, elapsed `<30 s`, inconsistent `mean_seconds * ok <= peak * elapsed`, `p95 > p99`, expired timestamps (`>1 h` for probe/load, `>30 d` for restore), and future timestamps.

### Load profiles & cleanup manifest template

| Profile | `fixture_events` | `samples` | `concurrency` | `range_days` | `p95 / p99` limit | `max_error_rate_percent` | `maximum_bytes_billed` |
|---|---|---|---|---|---|---|---|
| Diagnostic (non-promoting) | `1_000_000` | `20` | `5` | `90` | `5.0 s / 10.0 s` | `1.0%` | `1 GiB` (`1073741824`) |
| Sustained 1M (promotion) | `1_000_000` | `100–200` | `5–20` | `90` | `≤5.0 s / ≤10.0 s` | `≤1.0%` | `≤10 GiB` |
| Sustained 10M (promotion) | `10_000_000` | `100–200` | `5–20` | `90` | `≤5.0 s / ≤10.0 s` | `≤1.0%` | `≤10 GiB` |

- **Run-owned cleanup manifest (never use bulk cleanup):** Record exact `seed_run_id`, `tenant_id`, `subject_id`, created table rows per entity (`tasks`, `notes`, `events`, `activity_events`), BigQuery evidence job IDs, and temporary storage paths; verify post-cleanup zero-row readback (`SELECT count(*) ... WHERE tenant_id = $1 AND subject_id = $2` = `0`) before closing the window.

### Phase 11 measurement worksheet (template — unpopulated)

| Field | Value / Target | Observed | Verified by / Timestamp |
|---|---|---|---|
| `release_sha` / `release_manifest_sha256` | exact 40-hex / 64-hex | *(pending Phase 11)* | *(pending)* |
| `migration_manifest_sha256` | `8dab73cb…9e791b428` | *(pending Phase 11)* | *(pending)* |
| Staging 5-read rehearsal (`staging_probe.py`) | 5× HTTP 200, valid, `promotion_eligible=false` | *(pending Phase 11)* | *(pending)* |
| Production 5-read probe (`runtime_probe.py`) | 5× HTTP 200, ≤ configured ms, ≤1 h | *(pending Phase 11)* | *(pending)* |
| Sustained load (`load_test.py` + `rollout.py`) | 1M or 10M exact, ≥100 ok, p95 ≤5 s, p99 ≤10 s, err ≤1% | *(pending Phase 11)* | *(pending)* |
| BigQuery bytes billed / query cost | ≤ `maximum_bytes_billed`, budget approved | *(pending Phase 11)* | *(pending)* |
| Alert delivery & acknowledgement | all required policies fired/acked/recovered | *(pending Phase 11)* | *(pending)* |
| Collector/exporter redaction review | 0 IDs/tokens/URLs/prompts/exceptions | *(pending Phase 11)* | *(pending)* |
| Independent fixture cleanup readback | 0 rows remaining for `seed_run_id` | *(pending Phase 11)* | *(pending)* |

## Phase 9.3 — Production vs staging probes

- **Production probe unchanged:** [runtime_probe.py](../setup/runtime_probe.py) still enforces `ENVIRONMENT=production`, `COST_PROFILE=production`, `AUTH_MODE=identity_platform`, `APP_MODE=full`, pinned 4-image `release-manifest.txt`, clean checkout SHA, candidate revision before/after reads, and `evidence_type="runtime_probe"` schema v2.
- **Staging probe isolated:** [staging_probe.py](../setup/staging_probe.py) requires `ENVIRONMENT=staging`, `COST_PROFILE=staging`, distinct `STAGING_PROJECT` and `STAGING_ASSISTANT_HOST`, `PRODUCTION_PROJECT`, `PRODUCTION_ASSISTANT_HOST`, and separate `STAGING_SMOKE_ID_TOKEN` and `STAGING_ASSISTANT_INVOKER_TOKEN` credentials bound in the independent approval. The `staging-probe` wrapper emits `evidence_type="staging_runtime_probe"` schema v1 with `environment="staging"` and `promotion_eligible=False`, which `runtime_release._probe` unconditionally rejects.

## Offline verification record · 23 December 2026

| Check | Result |
|---|---|
| Environment & static analysis | Isolated Python 3.11.18 venv (159 packages, `PYTHON_DOTENV_DISABLED=1`, suspension flags set, `GOOGLE_APPLICATION_CREDENTIALS=/nonexistent`, proxy/metadata blackholed to `127.0.0.1:9`); disposable PostgreSQL 16.16 (`127.0.0.1:47179`, `pid=169703`, ownership verified). `pip check`, `setup.verify_environment`, `ruff check .` (`All checks passed!`), `mypy main.py productivity_intelligence setup` (`Success: no issues found in 81 source files`). |
| Targeted Phase 9 pytest (`task-1062`) | **474 passed, 0 failed, 0 errors, 0 skips, 4 expected warnings in 18.63s** (`StarletteDeprecationWarning`, loopback HTTP `toolbox_core` warning, and 2 experimental ADK credential-service warnings) across `test_inventory_drift.py`, `test_runtime_tracing.py`, `test_runtime_probe.py`, `test_staging_probe.py`, `test_load_evidence.py`, `test_runtime_load.py`, `test_runtime_monitoring.py`, `test_monitoring_spec.py`, `test_monitoring_apply.py`, `test_observability.py`, `test_runtime_release.py`, `test_rollout.py`, `test_stage_gate.py`, and `test_operator_gates.py`. Full suite runs in PR #13 GitHub Actions CI. |
| Contracts, probes & source checks | `setup.evaluate_contracts` (22 cases OK); `setup.phase3_validate` (`pass`, 38 migrations, SHA-256 `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`, `cloud_accessed=False`); `setup.runtime_probe` (`mode=plan`, `passed=False`, `cloud_accessed=False`); `setup.staging_probe` (`mode=plan`, `environment=staging`, `promotion_eligible=False`, `passed=False`, `cloud_accessed=False`); YAML (8/8); `bash -n` & `shellcheck -x` (9/9); `node --check productivity_intelligence/console/console.js` (OK); `git diff --check` (OK); `gitleaks` (91 commits: `no leaks found`). |

## Open live gates

- Real load measurement (1M/10M fixture), live alert delivery/acknowledgement, external exporter collector-side redaction checks, live staging/production probes, and approval of the backlog snapshot ingestion path remain open under Phase 11.
- No local run above is reported as real load, successful alert delivery, or model accuracy. Independent review and sign-off remain open; Phase 10 has not started.
