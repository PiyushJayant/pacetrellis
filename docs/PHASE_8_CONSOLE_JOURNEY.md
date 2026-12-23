# Phase 8 — Console and complete user journey

Updated 23 December 2026. **HOLD pending independent review and sign-off.** Branched `codex/phase-8-console-journey` from merged `master` (`4973f44`, [PR #11](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/11)). Records the console, user-journey, and smoke-test audit, fixes, regression coverage, accessibility defects, and verification evidence required by [IMPLEMENTATION_PHASES.md](IMPLEMENTATION_PHASES.md#phase-8--console-and-complete-user-journey). All GCP services remain suspended; migrations 0001–0038 are unchanged (`8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`).

See also: [Phase 7 consent & calendar accuracy](PHASE_7_CONSENT_CALENDAR.md), [architecture](ARCHITECTURE.md), [release readiness](RELEASE_READINESS.md) and [operator checklist](OPERATOR_CHECKLIST.md).

## Audit findings and changes

- **`setup/smoke_test.py` hardening and bug fix ([smoke_test.py](../setup/smoke_test.py)):**
  - Added `_require(condition, message)` (raises `RuntimeError`, unaffected by `python -O`) and `_sanitize_error(exc, secrets)` (redacts tokens and `PSEUDONYMIZATION_KEY`, truncates to 300 characters).
  - Replaced all 7 `assert` statements and 2 `AssertionError` raises (in `decode_rows` and the federation wait loop) with `_require(...)` or `RuntimeError`, and added non-empty row checks before `[0]` indexing.
  - Fixed a real defect where `main()` omitted `**invoker_kwargs` when calling `verify_chat_tool_completion(...)` on private production routes.
  - Separated `primary_error` and `cleanup_errors` in both `verify_chat_tool_completion()` and `main()` so cleanup failures never mask the primary failure, uncleaned partial writes are reported as `tool:id:ErrorType`, `[OK] ... smoke tests passed` prints **only** when both primary execution and cleanup succeed, and non-exit/non-interrupt primary errors are always sanitized with `from None` (suppressing raw secrets in `__cause__` tracebacks).
- **`setup/load_test.py` ([load_test.py](../setup/load_test.py#L272-L273)):** Replaced `assert isinstance(violations, list)` with an explicit `if not isinstance(violations, list): raise RuntimeError(...)`.
- **Added 6 smoke-test optimization and error-handling tests ([test_smoke_optimization.py](../tests/test_smoke_optimization.py)):** Covers `python -O` survival of `_require` and `decode_rows`, cleanup error omitting `[OK]`, partial-write reporting with sanitized primary error and secret redaction, `invoker_token` forwarding with `DELETE` cleanup error, combined primary + session cleanup failure with `__cause__ is None`, and primary error sanitization when cleanup succeeds.
- **Extended browser coverage ([test_console_browser.py](../tests/test_console_browser.py#L708-L731)):** Added `test_error_focus_and_live_status_announcements` verifying `#notice` (`role="status"`, `aria-live="polite"`), `#reply` (`aria-live="polite"`, `aria-atomic="true"`), duplicate-ID validation alert inside `#create` preserving user input, and sanitized 503 `#notice` keeping focus on `#refresh` (13 browser scenarios total).
- **Extended end-to-end API/SQL journey ([test_learning_journey.py](../tests/test_learning_journey.py)):** Guarded the shared `pg8000` connection in `bind_tools` with a `threading.Lock` so concurrent `review_tasks` and `review_calendar` calls in `POST /api/reviews/{id}/advance` do not race on one DB connection; added `test_complete_authenticated_journey_and_report_separation` using the real HTTP/SQL API contract and pure `bigquery_setup.render_procedure_sql(...)`.

## Phase 8.1 — Browser coverage, supported browsers and accessibility defects

All 13 scenarios in [test_console_browser.py](../tests/test_console_browser.py) run offline against static console assets ([index.html](../productivity_intelligence/console/index.html), [console.js](../productivity_intelligence/console/console.js)) with synthetic routes:

- **Task selection, pagination and cleanup:** `test_task_picker_order_limits_and_data_cleanup`.
- **Consent, competing tabs and receipts:** `test_booking_requires_confirmation_for_exact_displayed_slot`, `test_booking_lost_and_invalid_receipts_reuse_key_until_verified`, `test_two_tabs_cannot_approve_one_booking_twice`, `test_approval_decision_matches_displayed_targets_and_status`, `test_malformed_inbox_and_old_legacy_versions_cannot_authorize_changes`, `test_study_proposal_must_match_preview_and_remain_pending`, `test_legacy_time_requires_explicit_zone_offset_and_confirmation`.
- **Session, token expiry, stream interruption and sign-out:** `test_signin_rotation_rejection_and_cleanup`, `test_expired_signin_and_rejected_refresh_fail_closed`, `test_keyboard_stream_final_text_retry_and_signout_mid_turn`, `test_stream_rejects_partial_malformed_and_oversize_responses`.
- **Focus and live announcements:** `test_error_focus_and_live_status_announcements` (confirms final answer rendering without intermediate tool traces is covered by `test_keyboard_stream_final_text_retry_and_signout_mid_turn`).

### Supported browsers

| Browser / platform | Offline status | Live status |
|---|---|---|
| Google Chrome headless (sandbox enabled, Linux x86_64) | Verified (13/13 scenarios) | Pending Phase 11.4 |
| Firefox (desktop) | Unverified offline | Pending Phase 11.4 |
| Safari / WebKit (desktop and mobile) | Unverified offline | Pending Phase 11.4 |

### Recorded accessibility defects on existing screens (no redesign in Phase 8)

1. **[console.js:652-655](../productivity_intelligence/console/console.js#L652-L655) (`legacyForm`):** Displays `[role=alert]` when the timezone, offset, or DST gap is invalid without moving focus to the invalid input.
2. **[console.js:839-842](../productivity_intelligence/console/console.js#L839-L842) (`#new-goal`):** Calls `notice(..., true)` (rendering into the open `#create` dialog `[role=alert]`) on invalid outcome or task IDs without moving focus to `#outcome` or `#ids`.
3. **[index.html:30](../productivity_intelligence/console/index.html#L30) (`#notice`):** Uses `role="status"` (`aria-live="polite"`) even for errors rather than an assertive `role="alert"` region.
4. **[index.html:118](../productivity_intelligence/console/index.html#L118) and [console.js:844](../productivity_intelligence/console/console.js#L844) (`#deadline`):** Uses `datetime-local` parsed in the browser's local timezone (`new Date(el('deadline').value).toISOString()`) without displaying the user's configured IANA timezone.

## Phase 8.2 — Repeatable API journey vs infrastructure smoke

- **User-level API journey (`test_complete_authenticated_journey_and_report_separation`):** Exercises `/auth/me`, `POST /api/creations` with lost-response replay, `POST /api/context/search`, `POST /api/task-goals`, `POST /api/reviews` + `/advance`, read-only `POST /api/learning/plan` (zero events inserted), `POST /api/bookings/study` + `/approve` + replay, task completion via `action_propose` + `POST /api/approvals/{id}/approve` (no direct SQL task mutation), federated `personal_v1:Asia/Kolkata` report query via `render_procedure_sql(...)`, peer and cross-tenant denials across every scoped route, and revoked-user denials plus empty revoked report.
- **Report separation:** Inserts a synthetic `task_completed` row (`is_synthetic=true`, `entity_id=999999`) alongside the learner's real API records and asserts the exact 11-column row `(total_tasks=1, completed=1, pending=0, in_progress=0, completion_rate=1.0, tasks_created=1, tasks_completed=1, notes_created=1, events_scheduled=1, reporting_contract="personal_v1:Asia/Kolkata")`, confirming smoke records are excluded while eligible artificial fixture records are counted.
- **Separate infrastructure smoke ([smoke_test.py](../setup/smoke_test.py)):** Remains explicitly separated because it performs direct Toolbox writes and queries raw `is_synthetic=true` rows through BigQuery federation.

## Phase 8.3 — Optimized mode, cleanup failures and remaining `assert` triage

All release-critical assertions in `setup/smoke_test.py` and `setup/load_test.py` now use explicit runtime checks. Remaining `assert` / `AssertionError` occurrences across `main.py`, `productivity_intelligence/`, and `setup/`:

- **[common.sh:292,316,543](../setup/common.sh#L292):** Inline `python -c` validators guarded by shell `|| exit`. Left unchanged in Phase 8 to preserve Phase 5 shell coverage; note that setting `PYTHONOPTIMIZE` in the operator environment would strip these inline `assert` statements unless explicitly unset or converted in a follow-up.
- **[evaluation.py:298](../productivity_intelligence/evaluation.py#L298):** `assert result.usage is not None` inside evaluation helper (non-runtime path).
- **[resilience.py:37](../productivity_intelligence/resilience.py#L37):** Unreachable `raise AssertionError("retry loop did not return or raise")` fallback guard.

## Offline verification record · 23 December 2026

| Check | Result |
|---|---|
| Environment & static analysis | Isolated Python 3.11.18 venv (`PYTHON_DOTENV_DISABLED=1`, suspension flags set, `GOOGLE_APPLICATION_CREDENTIALS=/nonexistent`, proxy/metadata blackholed to `127.0.0.1:9`); disposable PostgreSQL 16.16 (`127.0.0.1:45341`, `pid=157486`, ownership verified); sandboxed Google Chrome (`/usr/bin/google-chrome`). `pip check`, `setup.verify_environment`, `ruff check .` (`All checks passed!`), `mypy main.py productivity_intelligence setup` (`Success: no issues found in 80 source files`). |
| Targeted Phase 8 pytest (`task-966`) | **171 passed, 0 failed, 0 errors, 0 skips, 8 warnings in 40.33s** (`StarletteDeprecationWarning`, loopback HTTP `toolbox_core` warning, and 6 experimental ADK credential-service warnings across 3 tests) covering `test_console_browser.py` (13), `test_learning_journey.py` (2), `test_smoke_optimization.py` (6), `test_phase0_release.py`, `test_operator_gates.py`, `test_bigquery_setup.py`, and `test_console_api.py`. Full suite runs in PR #12 GitHub Actions CI. |
| Contracts, probe & source checks | `setup.evaluate_contracts` (22 cases OK); `setup.phase3_validate` (`pass`, 38 migrations, SHA-256 `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`, `cloud_accessed=False`); `setup.runtime_probe` (`mode=plan`, `passed=False`, `cloud_accessed=False`); YAML (8/8); `bash -n` & `shellcheck -x` (9/9); `node --check productivity_intelligence/console/console.js` (OK); `git diff --check` (OK); `gitleaks` (90 commits: `no leaks found`). |

## Open live gates

- Cross-browser verification on Firefox, Safari, and mobile WebKit, plus live Identity Platform sign-in and end-to-end Toolbox/BigQuery smoke execution, remain open under Phase 11.4.
- Remediation of the 4 recorded accessibility defects (and the `PYTHONOPTIMIZE` note on inline `assert`s in `setup/common.sh`) remains deferred outside Phase 8's feature freeze.
- Independent review and sign-off remain open; Phase 9 has not started.
