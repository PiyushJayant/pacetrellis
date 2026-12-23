# Phase 4A — Privacy maintenance and recovery

Updated 23 December 2026. **HOLD pending independent review and sign-off.** Branched `codex/phase-4a-privacy-maintenance` from merged `master` (`8d49acc`, [PR #6](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/6)). This document records the complete retention clock, deletion authority and recovery matrix (**4A.1**), subject-token key version handling and restore reconciliation checklist (**4A.2**), and offline verification results required by [IMPLEMENTATION_PHASES.md](IMPLEMENTATION_PHASES.md#phase-4a--privacy-maintenance-and-recovery). All GCP services remain suspended; no cloud calls, live credentials or remote jobs ran.

See also: [retention & receipt recovery](PRIVACY_MAINTENANCE.md), [Phase 0 baseline](PHASE_0_BASELINE.md), [Phase 1 identity](PHASE_1_IDENTITY_ACCESS.md), [Phase 2 AI quality & quotas](PHASE_2_AI_QUALITY_LIMITS.md), [Phase 3 workflows & dispatch](PHASE_3_WORKFLOWS_DISPATCH.md) and [release readiness](RELEASE_READINESS.md).

## Phase 4A.1 — Complete retention clock, authority and recovery matrix

Routine maintenance uses [privacy_job.py](../setup/privacy_job.py) (`productivity_privacy` role only) with independent `PRIVACY_MAX_BATCHES` transaction budgets and `PRIVACY_BATCH_SIZE` (1–10,000) per stage: activity rollup/purge, analytics token export, and `purge_expired_state` (12 tables per batch, [0033_privacy_maintenance.sql](../setup/migrations/0033_privacy_maintenance.sql)).

| Table(s) | Retention clock | Routine cleanup authority | Subject erasure behavior | Recovery / retry rule |
|---|---|---|---|---|
| `activity_events` | `occurred_at < now() - PRIVACY_RETENTION_DAYS` (1–3,650 days) | `rollup_and_purge_activity(days, batch)` (`productivity_privacy`); excludes `is_synthetic` from rollup | Explicit `DELETE` in `erase_subject_data` (clears delete-trigger rows too) | Locked rows skipped (`FOR UPDATE SKIP LOCKED`); rolled-back batches never double count |
| `analytics_export_events` | Cascades on `activity_events(id)` delete | Indirect via `rollup_and_purge_activity` | Cascades when `activity_events` row is deleted | `list_pending_analytics_export` skips expired rows so backlog is not re-exported |
| `daily_activity_aggregates` | Retained aggregate counts (no user/text/UUID fields except `tenant_id`) | None (append/increment only) | Not deleted on single-subject erasure (no `subject_id`) | Reconcile against backup point only; never re-run purge on already-deleted events |
| `tasks`, `notes` (incl. `embedding`), `events` | User-owned until deleted | User CRUD or approved action | Explicit `DELETE` in `erase_subject_data` | Source records survive `create_receipts` expiry; restore replays erasures before access |
| `create_receipts` | `created_at < now() - 720 hours` (strict `<`, UTC) | `purge_expired_state` (`productivity_privacy`) | Cascades via `tenant_memberships` | Reconcile original effect before retrying outside the 720h window |
| `calendar_bookings`, `action_approvals` | `expires_at < now() - 720 hours` (strict `<`, UTC); approvals valid 5 min | `purge_expired_state` (`productivity_privacy`); revocation clears pending immediately | Cascades via `tenant_memberships` | Stored decisions support retry inside 720h; never revive pending approvals on restore |
| `calendar_revisions` | Follows membership lifetime | None | Cascades via `tenant_memberships` | Monotonic revision counter prevents stale consent replay after event delete |
| `membership_invitations` | `expires_at <= now()` | `purge_expired_state` (`productivity_privacy`) | Cascades for `actor`; `rotate_membership_claim` trigger deletes `target` & `actor` rows | Prior invitation IDs invalidated immediately on replace, cancel or role change |
| `quota_receipts` | `day_utc < current_date - 7` (UTC, strict `<`) | `purge_expired_state` (`productivity_privacy`) | Cascades via `tenant_memberships` | Drained before `quota_days` so parent FK never breaks |
| `quota_days` | `day_utc < current_date - 7` and `NOT EXISTS quota_receipts` | `purge_expired_state` (`productivity_privacy`) | Retained (tenant aggregate, no `subject_id`) | Only empty expired tenant-day rows are removed |
| `tenant_quotas` | Follows tenant lifetime | None | Retained (tenant config) | Preserves tenant allowance caps across erasure and restore |
| `scoped_memories` | `expires_at <= now()` | `purge_expired_state` (`productivity_privacy`) and `consolidate_memories` (scanner) | Cascades via `tenant_memberships` | Expired values excluded on read; explicit `FORGET_MEMORY` deletes immediately |
| `watch_subscriptions` | Active until unsubscribe or revocation | User `DELETE /api/watches/{source}` or revocation trigger | Cascades via `tenant_memberships` | Revocation deletes subscriptions immediately; never auto-resubscribe on restore |
| `watch_inbox` | `received_at < now() - 720 hours` (strict `<`, UTC) | `purge_expired_state` (`productivity_privacy`) and `process_watches` (scanner) | Cascades via `activity_events` and `watch_subscriptions` | Active subscriptions and `activity_events` survive inbox expiry |
| `chat_state` | `updated_at < now() - 720 hours` (strict `<`, UTC) | `purge_expired_state` (`productivity_privacy`) only ([0035_chat_retention.sql](../setup/migrations/0035_chat_retention.sql)) | Cascades via `tenant_memberships` | Reads exclude expired state without deleting on request or scan |
| `chat_artifacts` | `created_at < now() - 720 hours` (strict `<`, UTC) | `purge_expired_state` (`productivity_privacy`) only | Cascades via `tenant_memberships` | Younger artifact on an expired session remains readable (no new writes) until it expires |
| `chat_events` | Parent `chat_sessions.updated_at < now() - 720 hours` | `purge_expired_state` (`productivity_privacy`), paged `LIMIT batch_size` | Cascades via `chat_sessions` / `tenant_memberships` | Drained in bounded pages before parent session removal |
| `chat_sessions` | `updated_at < now() - 720 hours`, zero `chat_events`, zero `chat_artifacts` | `purge_expired_state` (`productivity_privacy`) only | Cascades via `tenant_memberships` | Expired session rejects appends, new artifacts and ID reuse until deleted |
| `task_goals`, `task_goal_receipts`, `task_goal_notifications` | Terminal goals (`completed`/`cancelled`/`failed`) after 90 days | `purge_runtime_records` (scanner, [0035_chat_retention.sql](../setup/migrations/0035_chat_retention.sql)) | Cascades via `tenant_memberships` | Active/paused goals outlive 90 days; terminal receipts preserved for replay |
| `workflow_runs`, `workflow_steps`, `workflow_receipts`, `goal_reviews`, `review_observations` | Cascade with parent `task_goals` | Indirect via `purge_runtime_records` | Cascades via `task_goals` / `tenant_memberships` | Preserved for idempotent workflow retry and join verification |
| `dispatch_jobs` | `finished_at < now() - 30 days` | `purge_runtime_records` (scanner) | Cascades via `task_goals` / `tenant_memberships` | Reconcile queued jobs before resuming triggers after restore |
| `task_wakeups` | Consumed immediately by scanner | `dispatch_task_command('scan', ...)` | Cascades via `tenant_memberships` | Transient wakeup signal only; no titles or tokens |
| `tenant_memberships` | Lifetime of membership | Explicit revoke / erasure (`guard_membership_change`) | Explicit `DELETE` in `erase_subject_data` | Revocation stays enforced; last active owner cannot be removed (`23514`) |
| `subjects` | Lifetime across all tenants | Anonymized/disabled only when last membership is erased | `issuer='urn:productivity-intelligence:erased'`, `external_subject='erased:<req_uuid>'`, `disabled_at=now()` | Multi-tenant subjects keep `disabled_at IS NULL` until last membership is erased |
| `privacy_erasure_requests` | Retained audit ledger (no automated purge) | Append/state-transition only (`pending` → `processing` → `completed` / `failed`) | Retained with `original_requester_id` and `reconfirmed_at` ([0033](../setup/migrations/0033_privacy_maintenance.sql)) | Failed requests stay auditable; replacement requires a new confirmed request ID |
| `tenants`, `productivity_topics`, `schema_migrations` | System lifetime | Administrative / migration runner only | Never deleted by subject erasure | Never edit applied checksums or roll back additive history |

### Fixture backlog versus batch budget

- `run_retention` runs up to `PRIVACY_MAX_BATCHES` committed transactions per stage; each `purge_expired_state` call deletes at most `PRIVACY_BATCH_SIZE` rows **per table** across 12 tables.
- Observed local fixture drainage:
  - `test_idle_dispatch_leaves_chat_cleanup_to_bounded_privacy_batches` ([test_retention_paths_postgres.py](../tests/test_retention_paths_postgres.py)): 101 expired `chat_events` with `batch_size=40` drain cleanly across 3 sweeps (`40`, `40`, `21` → `0`) while leaving the expired parent intact until its younger artifact expires.
  - `test_bounded_session_deletion_and_unrelated_state_survives` ([test_privacy_maintenance_postgres.py](../tests/test_privacy_maintenance_postgres.py)): 5 expired `chat_events` with `batch_size=2`, `max_batches=1` report `state_limit_reached=1` until drained (`5`, `2`, `2`, `0`).
  - `test_replayed_maintenance_preserves_live_preferences_and_younger_artifacts` ([test_privacy_maintenance_postgres.py](../tests/test_privacy_maintenance_postgres.py)): 2 expired `quota_receipts` sharing 1 `quota_days` row with `batch_size=1`, `max_batches=2` drain receipts first, remove `quota_days` on batch 2 (`expired_state=3`, `state_batches=2`, `state_limit_reached=1`), and report `0` on replay (`state_limit_reached=0`).
  - `test_job_resumes_same_day_without_exporting_expired_backlog` ([test_retention_postgres.py](../tests/test_retention_postgres.py)): 5 seeded rows (1 synthetic, 1 current, 3 expired) with `batch_size=2`, `max_batches=1` purge `2` then `2` → `0`, aggregating exactly `3` non-synthetic rows in `daily_activity_aggregates`.
- Live backlog throughput and lock contention on AlloyDB remain open for Phase 11.5 validation; monitor `state_limit_reached=1` and adjust schedule/limits only after measuring real volume.

## Phase 4A.2 — Subject-token key versions and restore reconciliation

### Subject-token key version handling

[tokenization.py](../productivity_intelligence/tokenization.py) derives deterministic HMAC-SHA256 hex digests using the shared `PSEUDONYMIZATION_KEY` from Secret Manager:

- Tenant token: `HMAC-SHA256(key, "tenant:v1:" + tenant_id)` (64 lowercase hex chars).
- Subject token: `HMAC-SHA256(key, "subject:v1:" + tenant_id + ":" + subject_id)` (tenant-scoped; cross-tenant correlation prevented).

**Critical policy — never rotate the shared key to erase one person:**
- Rotating `PSEUDONYMIZATION_KEY` invalidates historical token linkage in `analytics_export_events` and federated/CDC reporting for **every unrelated tenant and subject** while leaving the target subject's operational rows (`tasks`, `notes`, `events`, `chat_*`, `scoped_memories`, `tenant_memberships`) untouched.
- To erase one person, run the approved `privacy_job.py erase --request-id <uuid>` workflow (`erase_subject_data`), which deletes operational rows, cascades all dependent tables (including `notes.embedding`, `chat_*`, `scoped_memories`, `watch_*`, `*_receipts`, `analytics_export_events` and `membership_invitations`), and disables/anonymizes `subjects` when no membership remains.
- A future deliberate key rotation (e.g., secret compromise or scheduled cryptographic hygiene) requires a **separate approved versioned transition** (`v2` domain prefix alongside a numeric pinned secret version), documenting the cutover timestamp, re-export/join impact, and retiring the old secret version only after reporting consumers finish migration. Do not overwrite `v1` tokens silently.

### Out-of-place restore reconciliation checklist

Execute before allowing any user traffic, worker dispatch, or scheduler writes against a restored database (e.g., PITR drill or incident recovery):

1. **Keep writers and triggers off.** Verify `ENABLE_WORKFLOW_DISPATCH=false`, `ENABLE_SCHEDULED_LIFECYCLE=false`, `ENABLE_SCHEDULED_PRIVACY=false`, `ENABLE_DATASTREAM=false`, Cloud Tasks queue paused, and all Cloud Scheduler jobs paused. Restore into an isolated instance/cluster only.
2. **Collect post-backup privacy delta.** From the authoritative pre-incident audit log / protected `privacy_erasure_requests` ledger (and identity revocation log), list every:
   - completed or pending subject erasure since the restore point timestamp,
   - revoked or downgraded membership (`viewer` / `revoked`) and disabled account since the restore point,
   - explicit `FORGET_MEMORY` / `watch_delete` / account deletion actions recorded after the restore point.
3. **Verify secret version alignment.** Confirm `PSEUDONYMIZATION_KEY` references the exact numeric Secret Manager version active for the recovery window before running `privacy_job.py`.
4. **Reapply erasures and revocations without restoring access.** Reconfirm any pending/interrupted erasure via an active authorized admin/owner (`POST /api/privacy/erasure-requests` with `ERASE_SUBJECT_DATA`; never reactivate a revoked subject to retry). Run `erase_subject_data` under `productivity_privacy`, reapply revocations, and re-delete any forgotten `scoped_memories` or unsubscribed `watch_subscriptions`.
5. **Verify absence of erased data.** Confirm zero rows remain for each erased `(tenant_id, subject_id)` across all 28 user-scoped tables listed in the matrix above (including `notes.embedding`, `analytics_export_events`, `chat_*`, `scoped_memories`, `watch_*`, `task_goals`/`workflow_*`/`dispatch_jobs`/`goal_reviews`, `create_receipts`, `action_approvals`, `calendar_*`, `quota_receipts`, and `membership_invitations` as both `actor` and `target`). Verify `subjects.disabled_at IS NOT NULL` and `issuer='urn:productivity-intelligence:erased'` whenever no tenant membership remains.
6. **Invalidate stale approvals & reconcile jobs/receipts.** Discard uncertain pending `action_approvals`, `calendar_bookings` and goal approvals; pause ambiguous `task_goals`; inspect `dispatch_jobs` and `privacy_erasure_requests` status before cutover. Reconcile `analytics_export_events` tombstones / downstream backups separately if Datastream/CDC was ever active.
7. **Synthetic smoke & approval before cutover.** Run read-only probes plus an isolated synthetic tenant check confirming restored erased identities receive `403` / `forbidden` and unrelated peer/second-tenant data remains intact. Record RTO/RPO versus the 900s / 300s targets and obtain sign-off before re-enabling traffic.

## Changes in this phase

No production code defects were found during the Phase 4A audit. Two regression tests were appended to [test_privacy_maintenance_postgres.py](../tests/test_privacy_maintenance_postgres.py#L201-L492):

- `test_erasure_cascades_all_dependent_records_and_keeps_peer_and_other_tenant`: populates all 28 user-scoped tables for a member in tenant A (including `notes.embedding`, `analytics_export_events` via delete/insert triggers, `watch_inbox`, `task_wakeups`, and `membership_invitations` as both actor and target) alongside a peer in tenant A and a second-tenant membership for the same subject; verifies complete tenant A erasure while preserving the peer, tenant B membership, and global `subjects` row, then erases tenant B and confirms subject anonymization/disablement.
- `test_replayed_maintenance_preserves_live_preferences_and_younger_artifacts`: verifies live `scoped_memories`, an expired `chat_sessions` row held by a younger `chat_artifacts` version, draining two expired `quota_receipts` before removing `quota_days` under `batch_size=1` / `max_batches=2`, and harmless replay returning `0` removed rows.

## Offline verification record · 23 December 2026

| Check | Result |
|---|---|
| Environment & static analysis | Python 3.11.18 (159-package venv), `pip check` (`No broken requirements found.`), `setup.verify_environment` (`Installed development packages match the direct requirements.`), `ruff check` (`All checks passed!`), `mypy main.py productivity_intelligence setup` (`Success: no issues found in 80 source files`) |
| Full local pytest attempt (`task-518`) | Disposable PG 16.16 (`127.0.0.1:55533`, `pid=95649`), sandboxed Chrome: reached past 96% with zero failures before hitting the command timeout (`exit -1`); leftover `/tmp/p4a-full.*` and PG process cleaned up immediately. Full 1,634-test suite runs in PR #7 GitHub Actions CI. |
| Targeted Phase 4A pytest (`task-528`) | Disposable PG 16.16 (`127.0.0.1:43791`, `pid=103714`, ownership verified via `host(inet_server_addr())`): **60 passed, 1 warning in 70.84s** across `test_privacy_maintenance_postgres.py`, `test_retention_paths_postgres.py`, `test_privacy_migration_integration.py`, `test_privacy_job.py`, `test_privacy.py`, `test_memory_postgres.py`, `test_memory_api.py`, `test_retention_postgres.py`, `test_membership_postgres.py` and `test_upgrade_postgres.py` (warning: expected `StarletteDeprecationWarning` in `fastapi/testclient.py:1`) |
| Contracts, plans & scripts | `setup/evaluate_contracts.py` (22 cases OK); `setup.phase3_validate` (`status=pass`, 38 migrations, SHA-256 `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`, `cloud_accessed=false`, `cloud_change_performed=false`); `setup.runtime_probe` (`mode=plan`, `passed=false`, `cloud_accessed=false`); YAML (8/8); `bash -n` & `shellcheck` (9/9); `node --check productivity_intelligence/console/console.js` (`NODE_OK`) |

## Open Phase 11.5 live validation gates

- Live AlloyDB maintenance backlog throughput, `state_limit_reached` monitoring, lock contention, and `privacy_job` execution under `PRIVACY_SA` (`productivity_privacy`).
- Live erasure rehearsal including downstream backup/CDC tombstone reconciliation and out-of-place PITR restore verification against the 900s RTO / 300s RPO targets.
- Independent review and sign-off remain open; Phase 4B has not started.
