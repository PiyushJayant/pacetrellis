# Phase 6 — Sessions, memory and write recovery

Updated 23 December 2026. **HOLD pending independent review and sign-off.** Branched `codex/phase-6-sessions-recovery` from merged `master` (`20ff051`, [PR #9](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/9)). Records the audit, minor error-message update, PostgreSQL 16 regression evidence, and remaining boundaries required by [IMPLEMENTATION_PHASES.md](IMPLEMENTATION_PHASES.md#phase-6--sessions-memory-and-write-recovery). All GCP services remain suspended; migrations 0001–0038 are unchanged (`8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`).

See also: [architecture](ARCHITECTURE.md), [privacy maintenance](PRIVACY_MAINTENANCE.md), [Phase 4A retention & erasure](PHASE_4A_PRIVACY_MAINTENANCE.md), [Phase 5 authorization controls](PHASE_5_AUTH_CONTROLS.md) and [release readiness](RELEASE_READINESS.md).

## Client contract for ambiguous creation results

Record the original request, operation key, signed-in account, tenant and
first submission time together. After a timeout or HTTP 503, a caller can
retry the **same** creation request with the **same** key and identity during
the 720-hour receipt window. Changing the key risks creating a second item.
If the window has ended or the original submission time is unknown, inspect
the stored tasks and notes before deciding whether to submit again. Escalate
ambiguous matches for user review. Receipts can expire while the created
items remain, so the server offers no exactly-once guarantee beyond 720 hours.

## Audit findings and changes

- **Zero production defects found** in [session_store.py](../productivity_intelligence/session_store.py), [artifact_store.py](../productivity_intelligence/artifact_store.py), [0026_session_pages.sql](../setup/migrations/0026_session_pages.sql), [0028_create_receipts.sql](../setup/migrations/0028_create_receipts.sql), [0032_bulk_creates.sql](../setup/migrations/0032_bulk_creates.sql), [0035_chat_retention.sql](../setup/migrations/0035_chat_retention.sql) or [0038_session_summaries.sql](../setup/migrations/0038_session_summaries.sql).
- **Clarified reconciliation guidance ([action_api.py](../productivity_intelligence/action_api.py#L135-L140)):** Updated the `POST /api/creations` HTTP `503` detail to state explicitly that callers may retry with the original `Idempotency-Key` only within the 720-hour receipt window and must reconcile stored items after receipt expiry.
- **Added 5 PostgreSQL 16 regression tests:**
  - [test_session_postgres.py](../tests/test_session_postgres.py): `test_expired_session_younger_artifact_and_cross_account_isolation` and `test_two_connection_append_race_and_256_event_ceiling`.
  - [test_create_receipts_postgres.py](../tests/test_create_receipts_postgres.py): `test_receipt_expiry_window_requires_reconciliation`.
  - [test_bulk_creates.py](../tests/test_bulk_creates.py): `test_mid_batch_embedding_failure_and_revoked_replay` and `test_batch_receipt_expiry_retains_source_records`.

## Phase 6.1 — Sessions, artifacts and bounded reads

| Requirement | Verified behavior and test coverage |
|---|---|
| Restart recovery in a fresh process | Subprocess reads committed ADK session state, events and artifact text after reopening PostgreSQL (`test_restart_reused_ids_and_delete_are_scoped` in [test_session_postgres.py](../tests/test_session_postgres.py)). |
| Isolated tenant namespaces for the same user | Same `OWNER` subject in `TENANT` vs `OTHER_TENANT` and peer `BOB` stay isolated across sessions, `user:` artifacts, listings, deletes and `canonical_uri` values (`test_restart_reused_ids_and_delete_are_scoped`, `test_expired_session_younger_artifact_and_cross_account_isolation`). |
| Sparse history and non-monotonic timestamps | Keyset cursor pagination over 4,096 non-consecutive revisions with tied timestamps (`test_sparse_history_over_thousands_of_nonconsecutive_revisions`, `test_sql_event_windows_filter_before_limiting_and_preserve_append_order`). |
| Concurrent revisions | Per-object asyncio serialization ([test_session_store.py](../tests/test_session_store.py)), mid-page change rejection (`test_read_rejects_mid_page_change_and_checks_new_membership`), recreated-session stale marker denial (`test_stale_writes_fail_even_after_recreating_the_same_session_id`), and **real two-connection PostgreSQL append race** (`test_two_connection_append_race_and_256_event_ceiling`). |
| Artifact retrieval and expired state | Expired session (>720h) returns `None`, denies `append_event`, `create_session` reuse and `save_artifact`, while preserving read/list/delete of younger artifacts; expired artifact on a live session is hidden from `load`, `keys` and `versions` (`test_expired_session_younger_artifact_and_cross_account_isolation`). |
| Bounds: 16-event page, 64 default, 256 ceiling, 100 summaries | Verified on PostgreSQL 16: `[16, 16, 4]` and `[16] * 4` default 64-event window over 4,096 rows, 256-event ceiling across 16 pages of 16 (`257` rejected before DB call), and 100 metadata-only summaries from 126 sessions (`test_bounded_history_and_summary_projection_at_volume`, `test_two_connection_append_race_and_256_event_ceiling`). |

## Phase 6.2 — Single and bulk write recovery

| Requirement | Verified behavior and test coverage |
|---|---|
| Missing response, same key and payload | Single (`0028`) and ordered bulk (`0032`) return `replayed=true` with original IDs even after source deletion or dropping `google_ml.embedding` (`test_replay_conflicts_deletion_and_export_are_atomic`, `test_batch_rollback_replay_and_single_key_namespace`, [test_create_api.py](../tests/test_create_api.py)). |
| Changed payload or order | Single and bulk return `{"error": "conflict"}` / HTTP `409` (`test_replay_conflicts_deletion_and_export_are_atomic`, `test_batch_rollback_replay_and_single_key_namespace`, `test_batch_http_owner_and_retry_contract`). |
| Mixed single / batch keys | Shared `(tenant_id, owner_id, request_key)` namespace rejects reusing a single-item key for a batch or vice versa (`test_batch_rollback_replay_and_single_key_namespace`). |
| Partial failure (atomic rollback) | Invalid item (`due_date='2030-02-31'`) and **mid-batch `google_ml.embedding` exception** roll back all prior items, `activity_events`, `analytics_export_events` and child receipts (`test_batch_rollback_replay_and_single_key_namespace`, `test_mid_batch_embedding_failure_and_revoked_replay`). |
| Concurrent retries | Two-connection races produce exactly one non-replayed write and one replay with matching IDs (`test_concurrent_duplicate_requests_have_one_effect`, `test_concurrent_batch_delivery_commits_each_position_once`). |
| Revoked access (no replay disclosure) | Downgrade to `viewer`, erasure and full `revoke_tenant_member` deny both SQL (`{"error": "forbidden"}`) and HTTP (`403`) single and bulk replays with zero prior IDs leaked (`test_keys_are_tenant_and_owner_bound_membership_checked_and_erased`, `test_receipt_expiry_window_requires_reconciliation`, `test_mid_batch_embedding_failure_and_revoked_replay`). |
| Receipt expiry (720h) and reconciliation | `purge_expired_state` retains receipts at `719h 59m` (`replayed=true`) and removes them at `720h 01m` while keeping source `tasks`/`notes`. Blind resubmission after expiry creates a duplicate task, proving clients must reconcile stored items instead of unconditionally resubmitting (`test_receipt_expiry_window_requires_reconciliation`, `test_batch_receipt_expiry_retains_source_records`). |

## Offline verification record · 23 December 2026

| Check | Result |
|---|---|
| Environment & static analysis | Isolated Python 3.11.18 venv (159 packages, `PYTHON_DOTENV_DISABLED=1`, suspension flags set, `GOOGLE_APPLICATION_CREDENTIALS=/nonexistent`, proxy/metadata blackholed to `127.0.0.1:9`); disposable PostgreSQL 16.16 (`127.0.0.1:43357`, `pid=134531`, ownership verified via `host(inet_server_addr())` and `current_setting('data_directory')`). `pip check`, `setup.verify_environment`, `ruff check .` (`All checks passed!`), `mypy main.py productivity_intelligence setup` (`Success: no issues found in 80 source files`). |
| Targeted Phase 6 pytest (`task-800`) | **86 passed, 0 failed, 0 errors, 0 skips, 1 warning in 125.92s** (`StarletteDeprecationWarning` from `fastapi/testclient.py`) across `test_session_postgres.py`, `test_session_store.py`, `test_create_receipts_postgres.py`, `test_bulk_creates.py`, `test_create_api.py`, `test_privacy_maintenance_postgres.py`, `test_upgrade_postgres.py` and `test_repository_contracts.py`. Full suite runs in PR #10 GitHub Actions CI. |
| Contracts, probe & source checks | `setup.evaluate_contracts` (22 cases OK); `setup.phase3_validate` (`pass`, 38 migrations, SHA-256 `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`, `cloud_accessed=False`); `setup.runtime_probe` (`mode=plan`, `passed=False`, `cloud_accessed=False`); YAML (8/8); `bash -n` & `shellcheck -x` (9/9); `node --check productivity_intelligence/console/console.js` (`NODE_OK`); `git diff --check` (`DIFF_OK`); `gitleaks` (working tree & 88 commits: `no leaks found`). |

## Open live gates

- PostgreSQL test fixture substitutes `google_ml.embedding` and the `vector` type; real AlloyDB extension behavior, SDK transport retries and representative production histories remain open under Phase 11.3/11.4.
- Independent review and sign-off remain open; Phase 7 has not started.
