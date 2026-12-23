# Phase 7 — Consent, scheduling and calendar accuracy

Updated 23 December 2026. **HOLD pending independent review and sign-off.** Branched `codex/phase-7-consent-calendar` from merged `master` (`6625e21`, [PR #10](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/10)). Records the audit, added PostgreSQL 16 and API regression tests, and verification evidence required by [IMPLEMENTATION_PHASES.md](IMPLEMENTATION_PHASES.md#phase-7--consent-scheduling-and-calendar-accuracy). All GCP services remain suspended; migrations 0001–0038 are unchanged (`8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`).

See also: [Phase 6 sessions & write recovery](PHASE_6_SESSIONS_RECOVERY.md), [architecture](ARCHITECTURE.md), [release readiness](RELEASE_READINESS.md) and [operator checklist](OPERATOR_CHECKLIST.md).

## Post-review consent regression

[The booking matrix](../tests/test_booking_postgres.py) starts from a fresh
pending study proposal for each title, status, goal version, deadline,
work-hours or time-zone change. Each change must prevent approval and leave
the calendar empty. A matching untouched proposal must succeed. Resetting a
task field cannot undo the trigger's calendar revision, so reusing one
proposal across these cases would hide missing checks.

## Audit findings and changes

- **Zero production defects found** in [action_api.py](../productivity_intelligence/action_api.py), [learning_api.py](../productivity_intelligence/learning_api.py), [booking_api.py](../productivity_intelligence/booking_api.py), [0017_action_approvals.sql](../setup/migrations/0017_action_approvals.sql), [0034_calendar_provenance.sql](../setup/migrations/0034_calendar_provenance.sql) or [0037_calendar_review.sql](../setup/migrations/0037_calendar_review.sql).
- **Added 4 targeted regression tests (plus 2 chat-only confirmation cases):**
  - [test_action_approvals_postgres.py](../tests/test_action_approvals_postgres.py): `test_five_minute_expiry_edit_then_undo_and_competing_approve_decline` (bounds the 5-minute expiry window against `clock_timestamp()`, invalidates pending consent after title edit-then-undo via `xmin:ctid`, and races `approve` vs `decline` across two PostgreSQL connections so exactly one wins).
  - [test_action_api.py](../tests/test_action_api.py): Added explicit `confirmation="APPROVE"` chat-only arguments on `update_task_status` and `delete_task` in `test_invalid_targets_never_execute`.
  - [test_booking_postgres.py](../tests/test_booking_postgres.py): `test_competing_booking_approve_vs_decline_and_cross_tenant_legacy_isolation` (two-connection booking `approve` vs `decline` race yielding 1 event iff approved, and same `OWNER` subject in a second tenant denied `legacy`/`resolve` access).
  - [test_learning_postgres.py](../tests/test_learning_postgres.py): `test_unresolved_legacy_event_flags_only_overlapping_window_read_only` (legacy event outside the conservative ±24h window leaves preview clear; overlapping legacy event sets `unresolved_calendar: true`; zero bookings, resolved timestamps, or `checks_used` mutated).

## Phase 7.1 — Consent and competing decisions

| Requirement | Verified behavior and test coverage |
|---|---|
| Approved, declined, expired, and competing decisions | Exact target/status binding, single event/mutation on retry, 5-minute expiry window, decline blocking approve, competing `approve` vs `approve` and `approve` vs `decline` races serialized atomically ([test_action_approvals_postgres.py](../tests/test_action_approvals_postgres.py), [test_booking_postgres.py](../tests/test_booking_postgres.py)). |
| Reject chat-only confirmation | ADK `before_tool_callback` (`intercept_mutations`, `propose_event`) never executes raw mutations in authenticated mode, even if chat args include `confirmation="APPROVE"` or `confirmation="BOOK_EVENT"` ([test_action_api.py](../tests/test_action_api.py), [test_booking_api.py](../tests/test_booking_api.py)). |
| Stale target versions & edit-then-undo | `action_approvals` binds `xmin:ctid`; `calendar_bookings` uses `calendar_revisions` + `study_task_revision` trigger; legacy resolution uses `review_version` trigger. Task, deadline, preference (`work_hours`, `timezone`), calendar and edit-then-undo mutations all force `conflict` and require a fresh proposal ([test_action_approvals_postgres.py](../tests/test_action_approvals_postgres.py), [test_booking_postgres.py](../tests/test_booking_postgres.py)). |
| Revocation & tenant/owner isolation | Membership revocation, viewer downgrade, and cross-tenant requests (including same `OWNER` in a second tenant) deny pending proposals and legacy event reads/resolutions with zero leakage ([test_action_approvals_postgres.py](../tests/test_action_approvals_postgres.py), [test_booking_postgres.py](../tests/test_booking_postgres.py)). |

## Phase 7.2 — Scheduling, DST and legacy provenance

| Requirement | Verified behavior and test coverage |
|---|---|
| Realistic availability, conflicts, partial capacity | Overlapping events, daily limits, 30-local-date/31-day bounded horizon, last-minute slot fitting, overdue/missing/check-budget blockers, and 500-event cap without truncation ([test_learning_api.py](../tests/test_learning_api.py), [test_learning_postgres.py](../tests/test_learning_postgres.py), [test_learning_journey.py](../tests/test_learning_journey.py)). |
| Time zones & DST gap/fold | `Asia/Kolkata` and `America/New_York` transitions; planner visits UTC instants minute-by-minute and splits at offset changes so elapsed and displayed durations agree; chat rejects gap/fold wall times; legacy resolution rejects gaps and requires explicit offset to select a fold ([test_learning_api.py](../tests/test_learning_api.py), [test_booking_api.py](../tests/test_booking_api.py), [test_booking_postgres.py](../tests/test_booking_postgres.py)). |
| Read-only previews | `learning_inputs` and `/api/learning/plan` create zero bookings, modify zero events, and leave `checks_used = 0` ([test_learning_postgres.py](../tests/test_learning_postgres.py), [test_booking_api.py](../tests/test_booking_api.py)). |
| Legacy event confirmation against displayed revision | Keyset-paged `/api/bookings/legacy` returns `review_version`; `/resolve` requires `CONFIRM_TIMEZONE`, valid IANA zone, matching offset, and exact displayed version; competing offsets commit only one occurrence; never guesses legacy times ([test_booking_postgres.py](../tests/test_booking_postgres.py), [test_booking_api.py](../tests/test_booking_api.py)). |

## Offline verification record · 23 December 2026

| Check | Result |
|---|---|
| Environment & static analysis | Isolated Python 3.11.18 venv (159 packages, `PYTHON_DOTENV_DISABLED=1`, suspension flags set, `GOOGLE_APPLICATION_CREDENTIALS=/nonexistent`, proxy/metadata blackholed to `127.0.0.1:9`); disposable PostgreSQL 16.16 (`127.0.0.1:51903`, `pid=138498`, ownership verified). `pip check`, `setup.verify_environment`, `ruff check .` (`All checks passed!`), `mypy main.py productivity_intelligence setup` (`Success: no issues found in 80 source files`). |
| Targeted Phase 7 pytest (`task-842`) | **81 passed, 0 failed, 0 errors, 0 skips, 4 expected warnings in 44.15s** (`StarletteDeprecationWarning`, loopback HTTP `toolbox_core` warning, and 2 experimental ADK credential-service warnings) across `test_action_approvals_postgres.py`, `test_action_api.py`, `test_booking_postgres.py`, `test_booking_api.py`, `test_learning_postgres.py`, `test_learning_api.py` and `test_learning_journey.py`. Full suite runs in PR #11 GitHub Actions CI. |
| Contracts, probe & source checks | `setup.evaluate_contracts` (22 cases OK); `setup.phase3_validate` (`pass`, 38 migrations, SHA-256 `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`, `cloud_accessed=False`); `setup.runtime_probe` (`mode=plan`, `passed=False`, `cloud_accessed=False`); YAML (8/8); `bash -n` & `shellcheck -x` (9/9); `node --check productivity_intelligence/console/console.js` (`NODE_OK`); `git diff --check` (`DIFF_OK`); `gitleaks` (working tree & 89 commits: `no leaks found`). |

## Open live gates

- Resolving any real legacy event timestamps with the authorized owner remains open under Phase 11.4.
- Independent review and sign-off remain open; Phase 8 has not started.
