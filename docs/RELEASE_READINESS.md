# Release readiness

## Python dependency and advisory rerun · 23 December 2026

**Python validation passed. Release decision remains HOLD. Phase 11 is locked.** Release engineering owns [0.3, 0.4 and 10.4](IMPLEMENTATION_PHASES.md). Independent review and sign-off remain pending. The tested candidate on `codex/offline-dependency-compatibility` was `79fdc8300002535e7be53cf41ae2bb81d868041b`, tree `f2c20f70be4d27abaa857df890e1f32a611ca332`. The only subsequent repository change in this rerun is this evidence entry.

### Resolved checks

- The first fresh 3.15, 3.14 and 3.11 installs stopped at PyYAML 6.0.2. The owner installed CPython 3.14.11 and authorized separate staging of public PyPI files and safety reports. No package index, external advisory service, remote workflow or provider was used during offline validation. There were no GCP reads, starts, deployments or billing changes. Live suspension was not queried.
- The [runtime requirements](../requirements.txt) now pin PyYAML 6.0.5. The pure Python mypy 1.17.0 wheel worked on 3.15. The [development requirements](../requirements-dev.txt) include pytest 9.0.3, pip 26.3, setuptools 84.1.0 on 3.11 and msgpack 1.2.4. Runtime and setup both pin aiohttp 3.14.5 and multidict 7.3.0. These changes cover the earlier pytest and setuptools findings and the additional findings in the original 3.13 environment.
- Load plans, Phase 3 evidence and smoke receipt validation ran without provider SDKs. Client imports remain behind authorization for execution. The regression test runs with BigQuery and Toolbox unavailable. All 188 Python files compiled with warnings treated as errors on each interpreter. All six standalone baseline tests passed per interpreter and are included in the full counts below.

### Five fresh offline environments

Every run used the same 301-file snapshot. The SHA-256 over sorted names, a NUL per name and each file's binary SHA-256 was `89b2d4b92dcaaa262149121e0ea47291f9c356f3960551a98321f0ab4354f04a`. Each full suite ran separately with a new private test directory, disabled dotenv, suspension settings, isolated credential paths, restricted network and subprocess access, an exclusive loopback PostgreSQL 18 fixture and sandboxed Chromium headless shell 1243. Each verified all five database settings and process ownership.

| CPython | Role | Packages audited | Tests passed | Warnings | Seconds | Fixture |
|---|---|---:|---:|---:|---:|---|
| 3.15.3 | Release | 160 | 1,976 | 115 | 537.10 | `pip-dev-app-kk1agc_l` |
| 3.14.11 | Compatibility | 160 | 1,976 | 115 | 604.84 | `pip-dev-app-_eh42inw` |
| 3.13.14 | Compatibility | 161 | 1,976 | 21 | 696.06 | `pip-dev-app-ztjk0362` |
| 3.12.16 | Compatibility | 160 | 1,976 | 21 | 464.98 | `pip-dev-app-3zsz2clw` |
| 3.11.9 | Compatibility | 161 | 1,976 | 21 | 673.72 | `pip-dev-app-4qprew98` |

Each final run passed five subtests with zero failures and zero skips. Coverage was 93% for statements in `main` and `productivity_intelligence`. This excludes SQL, setup and JavaScript. Common warnings concerned Starlette's test transport, HTTP Toolbox doubles and experimental ADK credential services. On 3.14 and 3.15, Google Gen AI and Toolbox also warned about deprecated typing and asyncio APIs. Track these with the SDK owners. The earlier grpcio warning did not recur.

All versions passed binary-only installation with index access disabled, `pip check`, direct-pin verification, Ruff, mypy on 86 source files, 22 evaluation cases and Phase 3 validation. The 38-migration manifest remained `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`. Both offline probes returned `passed=false`, `cloud_accessed=false` and `cloud_change_performed=false`. Staging remained ineligible for promotion. Dispatch stayed disabled with both triggers paused in the synthetic plan. Monitoring produced 15 local metrics. Eight YAML files, nine scripts under Bash syntax checks and ShellCheck, Node syntax and Git whitespace passed. Gitleaks found no leaks in the candidate snapshot or 104 commits.

### Advisory coverage and reusable bundle

Offline pip-audit 2.9.0 processed the installed distributions against hash-checked PyPI release responses staged from 16:47 to 16:51 UTC on 23 December 2026. The local response reader rejected network access and missing records. It detected the earlier aiohttp findings as a positive control. Across 802 installed distributions covering 176 distinct name and version pairs, there were **zero reported findings and zero skips** in the final graphs. This is a dated assessment. It cannot cover future advisories or Linux image contents.

All 267 candidate wheels for those versions matched the published file hashes. Each installed distribution's WHEEL and METADATA matched one verified file. The retained Windows x64 ZIP contains the 252 distinct wheel files actually used, five sets of hash-pinned installation lists, exact advisory responses and inventories, instructions and a local verifier. It is outside Git by request.

| Evidence | SHA-256 |
|---|---|
| `python-offline-windows-x64-79fdc83.zip` | `23a2e5f9e58e8c3abcdfe1a6fa4ec1d26f4e712ac3a033fe5985bf9b7fb54aac` |
| Final advisory record index | `fcd6b48d118d1bcfbd7b2b168a3fe0383518e66a37f315c207787a1d16dd96ed` |
| Combined audit summary | `f3197a336c9a1338feece1cfe7c1c149e73a0e27559a20a105df3ed2cb877aa8` |

After extraction, all 448 listed files passed digest checks. All five inventories matched. Pip resolved each bootstrap and full lock with hashes enforced and index access disabled. An additional fresh 3.15 install from the ZIP alone passed `pip check` and matched the audited 160 packages.

### Cleanup and remaining gates

The initial 3.15 run passed the tests but the harness received Windows error 5 while querying the exiting PostgreSQL process. A separate check confirmed no PostgreSQL processes and no fixture directory. The harness now opens a handle to the verified process before shutdown and waits for that process to exit. The complete 3.15 rerun and all four compatibility runs verified database and role cleanup, process exit, and removal of temporary data and browser profiles. All test environments, temporary copies, staging inputs and extracted directories were removed. The requested ZIP and the pre-existing installations remain.

**Container qualification is blocked.** Docker Desktop was stopped, neither local engine pipe was present and no usable offline base images or image archives were available. The Toolbox base references Google Artifact Registry. No registry request or engine startup occurred. The synthetic image tests passed. All four actual builds and inspections, including the migration image import and manifest smoke test, remain unverified. The operational and independent approval gates recorded below still apply. Keep services suspended and Phase 11 on hold.

## CPython 3.15 baseline and compatibility checks · 23 December 2026

**HOLD · Phase 11 locked.** Release engineering owns items [0.3 and 10.4](IMPLEMENTATION_PHASES.md) on `codex/python-315-baseline`. Independent review and sign-off are pending. The candidate is `e5f9d329e04da145b7574a20b8a09894a47d7833` (tree `72ddf74e715fb71cd9b506e70f19e228fdd2281e`). This entry follows the tested commit. The checks used local inputs only. No provider calls, remote workflows, downloads, deployment or billing changes occurred during validation. Keep all services suspended. Live state remains unverified.

### Expected outcome

Stable CPython 3.15 must pass [ordered acceptance](IMPLEMENTATION_PHASES.md#local-acceptance-sequence) with a fresh local install. Both Python image definitions and the protected workflow target that minor. The [CI definition](../.github/workflows/ci.yml) specifies checks on 3.11 through 3.15, combines their results in `test` and publishes Phase 3 evidence only from 3.15. The local `python` alias selected 3.13.14. Both preflight and direct-pin verification rejected that version in release mode, accepted it explicitly for compatibility, and left the alias unchanged.

### Observed offline results

The source snapshot contained 301 files. The SHA-256 over sorted file names, a NUL per name and each file's binary SHA-256 was `e2922ebcacd43520034a4371c7f8985e651e99d6f9e0d650ecac38f50b0196b1`. Dependency pins stayed unchanged. Fresh Windows installs used a directory of 333 wheels reconstructed from local pip caches. Pip required binary packages and had index access disabled.

| CPython | Role | Fresh development install | Observed coverage |
|---|---|---|---|
| 3.15.3 | Release | **Blocked** at `PyYAML==6.0.2` | 398 diagnostic tests passed. Full suite blocked. |
| 3.14 | Compatibility | **Blocked** | No local interpreter. |
| 3.13.14 | Compatibility | Passed | 1,975 passed, zero skipped, 26 warnings, 93% coverage in 923.41 seconds. |
| 3.12.16 | Compatibility | Passed | 1,975 passed, zero skipped, 21 warnings, 93% coverage in 838.69 seconds. |
| 3.11.9 | Compatibility | **Blocked** at `PyYAML==6.0.2` | 398 diagnostic tests passed. Full suite blocked. |

- Each installed version compiled all 188 Python files with warnings treated as errors and passed the five dependency-free baseline tests. Counts overlap pytest. Each reproduced the 38-migration manifest `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`. The runtime and staging probes returned `cloud_accessed=false`, `cloud_change_performed=false` and `passed=false`. Promotion remained disabled. The synthetic dispatch plan kept the queue and scheduler paused and dispatch disabled. The monitoring plan generated 15 metrics.
- The 3.15 and 3.11 subsets used cached pytest 8.4.1, its dependencies, tzdata 2026.3 and python-dotenv 1.2.2. Each covered 384 non-shell cases from `test_{python_baseline,config,date_tools,dispatch_plan,guardrails,init_env,inventory_drift,monitoring_apply,monitoring_spec,operation_record,runtime_probe,runtime_release,staging_probe,status}.py`, ten wrapper denials from `test_operation_record.py` and all four rotation cases from `test_phase5_shell.py`. Provider commands were local stubs. These subsets exclude PostgreSQL, the browser and dependency-heavy paths.
- On 3.12 and 3.13, `pip check`, direct pins, Ruff, mypy (86 files per target), 22 deterministic evaluation cases and the Phase 3 contract passed. The latter recorded the exact patch, compatibility role and no provider access. Mypy also checked the 3.15 target from 3.12. Ruff 0.12.4 uses the oldest compatibility target, `py311`. Static results cannot establish a working 3.15 installation.
- Shared checks passed for eight YAML files, Bash syntax and ShellCheck on nine scripts, Node syntax, Git whitespace and Gitleaks on the snapshot and 102 commits. No leaks were reported.

### Reproduction and cleanup

Each full suite ran by itself in a fresh environment with temporary home and credential locations, disabled dotenv, suspension defaults, restricted process execution and blocked provider egress. The Windows harness checked all five test settings, the exclusive loopback PostgreSQL 18 instance and data directory, and sandboxed Chromium headless shell 1243. Statement coverage measures `main` and `productivity_intelligence`. SQL, JavaScript and setup scripts are outside that percentage.

| Python | Local fixture | Harness SHA-256 | Environment SHA-256 |
|---|---|---|---|
| 3.12.16 | `pip-dev-app-hkg5dw44` | `1c84fed5edafc4f4a24fac1f4a80f80e87cf8c4a5acafdcd42bc21c8a3becf99` | `ccae6bf37ab833653b55660d63a860d9f90409452412ebd0707164a2f08397a2` |
| 3.13.14 | `pip-dev-app-0mgg5fjv` | `19995ded347b8b5e93ade2d8804f16af056f5d33d6ddd860f69e2739af6b792a` | `8a75109382e8550add27e65efaa6f0d5a553a0119bad09ae0c5b9f15fc7f56f2` |

Environment hashes cover sorted lowercase distribution names with `==version` and a line feed for each installed distribution. Shared warnings concerned Starlette's test client, local HTTP Toolbox doubles and experimental ADK credential services. The 3.13 dependency graph selected grpcio 1.82.1 and emitted additional Google library compatibility warnings. The 3.12 graph selected 1.86.1. Retain this difference for dependency review.

The first Windows pass at `77f7fee` passed 1,975 tests on 3.12.16. On 3.13.14, 1,972 passed and three failed. Store Python created a literal `%SystemDrive%` directory when the rotation test removed that variable. An isolated launch reproduced the directory only when the variable was absent. The fixture now derives the drive from the allowed system root and still requires an empty working directory apart from its call log. An optimized smoke subprocess also timed out once. Two isolated starts completed in under six seconds. The four rotation cases and the optimized smoke test passed together with the original timeouts. The earlier fixtures `pip-dev-app-fo_ah0__`, `pip-dev-app-6qu_e9c8` and `pip-dev-app-c910vou3` were removed.

The harness verified test role and database removal, stopped each owned PostgreSQL instance and removed the cluster and browser profiles. The validation environments, wheel copies, temporary homes and launcher copies were removed. The existing installations and checkout environment remain intact.

### Outstanding checks

1. **Release acceptance stopped at checkpoint 1.** The cache lacks compatible pinned PyYAML and mypy wheels for 3.15 and 3.11. Repeat on the exact candidate with complete matching dependencies, including transitive wheels, and the missing 3.14 runtime when available. Partial diagnostics cannot qualify a release.
2. A complete offline advisory database is missing. Retain the [previous pytest and setuptools findings](PHASE_0_BASELINE.md) for recheck across all requirement sets. Both complete test environments used pytest 8.4.1 with new private temporary directories and neither installed setuptools.
3. Docker was stopped. Four real builds, Python 3.15 base image availability, payload checks and migration smoke tests remain unverified. Synthetic archive tests passed. No engines or services were resumed to fill missing evidence.
4. The previous operational, approval and independent review gates below still apply. The earlier Python 3.11 release target is historical. Do not advance to Phase 11.

## Post-review corrections for Phases 0–10 · 23 December 2026

**HOLD. Phase 11 remains locked.** Offline engineering work on `codex/offline-review-fixes` started from merged master `096d89460dd961472e9f53edec87ef13ae40ffcd`. The development regression candidate is `44de52da09d6795dab88251258731f4d03b2f72a`. This entry records evidence after that commit. No push, workflow dispatch, live probe, provider credential, billing change, deployment or cloud readback occurred. Suspension remains the operating instruction. This record makes no claim about live service state or cost.

### Corrections and expected outcomes

The owners below identify the teams responsible for review. Independent approval is **pending for every row**. Local code review and automated checks cannot supply that approval.

| Review and phase | Owner | Change and expected result | Commit |
|---|---|---|---|
| 1 · 5.1 and 10.3 | Release engineering and FinOps | [Reviewed teardown](TEARDOWN_INVENTORY.md) checks resource identity, project ownership, both diagnostic channels and post-delete readback. Ambiguous or partial cleanup fails. | `6edd2c6` |
| 2, 3, 6 and 8 · 1, 5 and 9.3 | Platform security, identity and SRE | [Independent operation records](PHASE_5_AUTH_CONTROLS.md#post-review-operation-records) precede provider lookups. Reject stale, mismatched and self-issued approvals. Keep emergency suspension separate. Require private staging inventory, credential isolation, fresh probe destinations and canonical invoker audience. Reject invalid configuration under ordinary and optimized Python. | `f44d68d` |
| 4 and 5 · 4B | Data engineering and DBA | [CDC and reporting](PHASE_4B_REPORTING_CDC_LOCK.md) require fresh same-source daily evidence, inspect before creation, preserve unowned objects, disclose unresolved rollback and verify checksummed shadow promotion or recovery. Retain prior credentials on upgrade. | `5a26f51`, `f44d68d` |
| 7 and 9 · 2 and 8 | Application QA and AI engineering | Verify smoke ownership and exact deletion receipts. Filter ordinary, streamed and stored responses, including unsafe split text. Fingerprint evaluation inputs. | `9d7638a`, `f44d68d` |
| 3.2, 6.2, 7.1 and 8.1–8.2 | Workflow, application and UX teams | Reconcile leases before attestation. Preserve the documented 720-hour receipt horizon. Exercise independent consent mutations, fake-provider sign-in, reporting caller binding and console accessibility. | `6edd2c6`, `2257532` |
| 9.1–9.2 and 10.1–10.2 | SRE and release engineering | Check [alert contracts and independent owner inventory](PHASE_9_MONITORING_EVIDENCE.md), reject inventory and cleanup drift at each stage, and rehearse private bootstrap, interrupted changes and credential switchback. | `6edd2c6`, `f44d68d` |
| 0 and 10 · CI and release controls | Build engineering | Verify all four image payloads and both Toolbox entry manifests using synthetic archives. Include runtime, setup and migration dependency sets in the hosted development audit definition. | `44de52d` |

### Offline development evidence

- The source copy contained 299 files. SHA-256 of sorted filenames, a NUL separator per name and each file's binary SHA-256 was `5ce68ea08ee9735991f1fdaf5c5700e1b3314ef6d09c3c581b9b3168636660ad`. The Git tree was `f55cb03404dab997d3fcc5002b54c152981a5b16`. The local Windows development harness outside the repository had SHA-256 `6507322230ca0a18425ee89ebe1f39fdfb57c5db307835ff83d40547ac097dc2`.
- The development harness used the installed Python 3.12.16 environment, allowlisted processes and settings, isolated home and credential locations, provider network restrictions, disabled dotenv and billing, AlloyDB policy `NEVER`, federated analytics, synthetic identities and local doubles. It verified an exclusive disposable PostgreSQL 18.3 process, data directory and all five loopback fixture settings. Chromium headless shell build 1243 ran sandboxed against local fixtures. These checks exercise local substitutes for cloud behavior.
- The first broad run passed 1,919 tests. Two cross-process quota tests failed when Windows workers tried to acquire their parent's fixture mutex. The harness now lets workers use the parent's verified fixture without initializing a second cluster. Both failed tests passed separately after that correction. The original fixture was removed.
- The fresh repeat on `44de52d` passed **1,967 tests, zero failures, zero skips, 21 warnings, 93% statement coverage** in 467.81 seconds. Coverage spans `main` and `productivity_intelligence`. Warnings involved the Starlette test transport, local HTTP Toolbox doubles and experimental ADK credential services. The harness verified removal of test roles and databases, PostgreSQL shutdown and deletion of fixture `pip-dev-app-m8zkqr9g` and its browser profiles.
- The installed environment passed `pip check` and direct-pin verification. Ruff, mypy (85 source files), 22 deterministic evaluation cases, Phase 3 contracts, YAML parsing (8 files), ShellCheck and Bash syntax (9 scripts), Node syntax and whitespace checks passed. Gitleaks found no leaks in the candidate snapshot or 99 commits. The 38-migration manifest is unchanged at `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`.
- Both runtime and staging plans reported `cloud_accessed=false`, `cloud_change_performed=false` and `passed=false`. Staging reported `promotion_eligible=false`. The local dispatch plan used synthetic origins and confirmed both triggers paused and dispatch disabled. Monitoring plan generation reported no provider access.

### Remaining gates

1. [Ordered release acceptance](IMPLEMENTATION_PHASES.md#local-acceptance-sequence) is blocked at isolation. No approved local Python 3.11 interpreter or complete matching wheelhouse was available. The cached pinned PyYAML and mypy Windows wheels target CPython 3.12. No download, fallback acceptance or hosted run was attempted. Repeat the entire sequence against the exact proposed release, including any subsequent changes.
2. No active local Docker engine or verified four-image build inputs were available. Synthetic image contract tests do not establish actual image contents. The offline advisory database is missing. The [earlier advisory record](PHASE_0_BASELINE.md) reports one pytest and two setuptools findings. The installed development environment still uses pytest 8.4.1 and has no setuptools distribution. It ran with a fresh private test directory. This does not close the findings for the Python 3.11 release environment. Recheck them and migration dependency resolution against approved offline data. No dependency exclusions were added.
3. Verify the protected approval channel and deployment assumptions independently. The current operating path uses a protected POSIX approval store. The browser ingress proxy, scheduled key destruction, real provider behavior, independent fixture collection and dispatch backlog log ingestion remain unverified. The [Phase 9 runbook](PHASE_9_MONITORING_EVIDENCE.md) describes the numeric snapshot input. The formatter makes no uploads.
4. Independent domain review, named cleanup and billing owners, final sign-off and any change to the suspension mandate are outstanding. Do not infer Phase 11 authorization from this record.

[Phase 0 release baseline](PHASE_0_BASELINE.md) records the merged inputs, warning triage, migration history and offline acceptance decision.

## Phase 10 release, rollback and shutdown rehearsal · 23 December 2026

**HOLD pending independent review and sign-off (do not mark `OFFLINE-QUALIFIED / LIVE-UNVERIFIED` until reviewers sign).** Branched `codex/phase-10-release-rollback-shutdown` from merged `master` (`3b5c0ec`, [PR #13](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/13)). Rewrote failure handling in [cleanup_all.sh](../cleanup/cleanup_all.sh) (removed blanket `2>/dev/null || true`, added explicit full-teardown-only warning, `run_delete()`/`run_list()`/`verify_absent()`/`is_not_found()` helpers, optional dispatch teardown/readback, full post-delete absence readback, and nonzero exit on any failed or uncertain outcome) and added [test_cleanup_all.py](../tests/test_cleanup_all.py) (5 tests). Documented separate bootstrap vs upgrade paths, release/evidence binding, independent operator deadline/escalation (explaining why `full` auto-suspension is insufficient), and CI-coverage gaps (`pip-audit` covers only `requirements.txt`; CI inspects 2 of 4 Docker images) in [PHASE_10_RELEASE_SHUTDOWN.md](PHASE_10_RELEASE_SHUTDOWN.md). Migrations 0001–0038 remain unchanged. On isolated Python 3.11.18 with disposable PostgreSQL 16.16 (`127.0.0.1:42917`, `pid=176107`) and sandboxed Google Chrome: `pip check`, `setup.verify_environment`, Ruff, mypy (81 files), **525/525 targeted Phase 10 tests** (1 expected `StarletteDeprecationWarning`, 54.02s), `evaluate_contracts` (22 cases), `phase3_validate` (38 migrations, `cloud_accessed=False`), `runtime_probe` (plan mode, `passed=False`, `cloud_accessed=False`), `staging_probe` (plan mode, `promotion_eligible=False`, `cloud_accessed=False`), YAML (8/8), ShellCheck/`bash -n` (9/9), `node --check`, `git diff --check` and `gitleaks` (92 commits, no leaks) passed. Local Docker image cache was empty and egress was blocked, so local 4-image rebuild/inspection and live `pip-audit` DB queries were unavailable offline (flagged for CI and Phase 11.1). Full suite runs in PR #14 CI. All GCP services remain suspended; **Phase 11 remains LOCKED**.

## Phase 9 monitoring, performance and evidence · 23 December 2026

**HOLD pending independent review and sign-off.** Branched `codex/phase-9-monitoring-evidence` from merged `master` (`6dee774`, [PR #12](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/12)). Fixed subprocess token stripping in [observability_inventory.py](../setup/observability_inventory.py#L142-L145) and [monitoring_apply.py](../setup/monitoring_apply.py#L41-L44) to drop `ASSISTANT_INVOKER_TOKEN` alongside `SMOKE_ID_TOKEN` (matching [runtime_probe.py](../setup/runtime_probe.py#L53-L56)); kept [runtime_probe.py](../setup/runtime_probe.py) untouched; and added non-promotable [staging_probe.py](../setup/staging_probe.py) (`environment="staging"`, `evidence_type="staging_runtime_probe"`, `promotion_eligible=False`, reusing `runtime_probe.PATHS`, `_read`, and `_shape` with distinct staging identity/target and production collision checks). Added [test_staging_probe.py](../tests/test_staging_probe.py) (proving `runtime_release._probe` rejects staging output even with copied release metadata) plus cross-path redaction and token-stripping tests in [test_inventory_drift.py](../tests/test_inventory_drift.py), [test_monitoring_apply.py](../tests/test_monitoring_apply.py), and [test_observability.py](../tests/test_observability.py). Documented the alert/redaction audit (noting missing dedicated alert policies for tenant-quota/model-budget exhaustion, privacy job failures, and stalled queue age), evidence-class matrix, owner-scoped fixture inventory template, load profiles, cleanup manifest, and unpopulated Phase 11 measurement worksheet in [PHASE_9_MONITORING_EVIDENCE.md](PHASE_9_MONITORING_EVIDENCE.md). Migrations 0001–0038 remain unchanged. On isolated Python 3.11.18 with disposable PostgreSQL 16.16 (`127.0.0.1:47179`, `pid=169703`): `pip check`, `setup.verify_environment`, Ruff, mypy (81 files), **474/474 targeted Phase 9 tests** (4 expected warnings, 18.63s), `evaluate_contracts` (22 cases), `phase3_validate` (38 migrations, `cloud_accessed=False`), `runtime_probe` (plan mode, `passed=False`, `cloud_accessed=False`), `staging_probe` (plan mode, `promotion_eligible=False`, `cloud_accessed=False`), YAML (8/8), ShellCheck/`bash -n` (9/9), `node --check`, `git diff --check` and `gitleaks` (91 commits, no leaks) passed. Full suite runs in PR #13 CI. All GCP services remain suspended, no local run is claimed as real load or alert delivery, and Phase 10 has not started.

## Phase 8 console and complete user journey · 23 December 2026

**HOLD pending independent review and sign-off.** Branched `codex/phase-8-console-journey` from merged `master` (`4973f44`, [PR #11](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/11)). Hardened [smoke_test.py](../setup/smoke_test.py) (`_require`, `_sanitize_error`, replaced 7 `assert` and 2 `AssertionError` statements, added non-empty row checks, forwarded `**invoker_kwargs` to `verify_chat_tool_completion(...)`, separated `primary_error`/`cleanup_errors`, omitted `[OK]` unless both succeed, reported uncleaned partial writes, and sanitized non-exit/non-interrupt primary errors with `from None`) and replaced the release-critical `assert` in [load_test.py](../setup/load_test.py#L272-L273); migrations 0001–0038 remain unchanged. Added [test_smoke_optimization.py](../tests/test_smoke_optimization.py) (6 tests), `test_error_focus_and_live_status_announcements` in [test_console_browser.py](../tests/test_console_browser.py#L708-L731) (13 Chrome scenarios total), and `test_complete_authenticated_journey_and_report_separation` in [test_learning_journey.py](../tests/test_learning_journey.py) (with a `threading.Lock` in `bind_tools` for concurrent `review_api` calls, verifying `/auth/me` through approval-gated completion, federated `personal_v1:Asia/Kolkata` report exclusion of `is_synthetic=true`, and peer/cross-tenant/revoked denials). Recorded 4 existing accessibility defects, browser support limits (Firefox/Safari/mobile WebKit unverified pending Phase 11.4), and remaining non-smoke `assert` lines (`common.sh:292,316,543`, `evaluation.py:298`, `resilience.py:37`) in [PHASE_8_CONSOLE_JOURNEY.md](PHASE_8_CONSOLE_JOURNEY.md). On isolated Python 3.11.18 with disposable PostgreSQL 16.16 (`127.0.0.1:45341`, `pid=157486`) and sandboxed Google Chrome: `pip check`, `setup.verify_environment`, Ruff, mypy (80 files), **171/171 targeted Phase 8 tests** (8 expected warnings, 40.33s), `evaluate_contracts` (22 cases), `phase3_validate` (38 migrations, `cloud_accessed=False`), `runtime_probe` (plan mode, `passed=False`, `cloud_accessed=False`), YAML (8/8), ShellCheck/`bash -n` (9/9), `node --check`, `git diff --check` and `gitleaks` (90 commits, no leaks) passed. Full suite runs in PR #12 CI. All GCP services remain suspended, and Phase 9 has not started.

## Phase 7 consent, scheduling and calendar accuracy · 23 December 2026

**HOLD pending independent review and sign-off.** Branched `codex/phase-7-consent-calendar` from merged `master` (`6625e21`, [PR #10](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/10)). Audit of [action_api.py](../productivity_intelligence/action_api.py), [learning_api.py](../productivity_intelligence/learning_api.py), [booking_api.py](../productivity_intelligence/booking_api.py), [0017_action_approvals.sql](../setup/migrations/0017_action_approvals.sql), [0034_calendar_provenance.sql](../setup/migrations/0034_calendar_provenance.sql) and [0037_calendar_review.sql](../setup/migrations/0037_calendar_review.sql) found zero production defects; migrations 0001–0038 remain unchanged. Added regression coverage in [test_action_approvals_postgres.py](../tests/test_action_approvals_postgres.py) (5-minute expiry bounds, task edit-then-undo invalidation, competing `approve`-vs-`decline` race), [test_action_api.py](../tests/test_action_api.py) (explicit chat-only `confirmation="APPROVE"` rejections), [test_booking_postgres.py](../tests/test_booking_postgres.py) (competing `approve`-vs-`decline` race and cross-tenant legacy isolation) and [test_learning_postgres.py](../tests/test_learning_postgres.py) (window-scoped read-only `unresolved_calendar` gating). See [PHASE_7_CONSENT_CALENDAR.md](PHASE_7_CONSENT_CALENDAR.md). On isolated Python 3.11.18 with disposable PostgreSQL 16.16 (`127.0.0.1:51903`, `pid=138498`): `pip check`, `setup.verify_environment`, Ruff, mypy (80 files), **81/81 targeted Phase 7 tests** (4 expected warnings, 44.15s), `evaluate_contracts` (22 cases), `phase3_validate` (38 migrations, `cloud_accessed=False`), `runtime_probe` (plan mode, `passed=False`, `cloud_accessed=False`), YAML (8/8), ShellCheck/`bash -n` (9/9), `node --check`, `git diff --check` and `gitleaks` (89 commits, no leaks) passed. Full suite runs in PR #11 CI. All GCP services remain suspended, and Phase 8 has not started.

## Phase 6 sessions, memory and write recovery · 23 December 2026

**HOLD pending independent review and sign-off.** Branched `codex/phase-6-sessions-recovery` from merged `master` (`20ff051`, [PR #9](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/9)). Audit of [session_store.py](../productivity_intelligence/session_store.py), [artifact_store.py](../productivity_intelligence/artifact_store.py), [0026_session_pages.sql](../setup/migrations/0026_session_pages.sql), [0028_create_receipts.sql](../setup/migrations/0028_create_receipts.sql), [0032_bulk_creates.sql](../setup/migrations/0032_bulk_creates.sql), [0035_chat_retention.sql](../setup/migrations/0035_chat_retention.sql) and [0038_session_summaries.sql](../setup/migrations/0038_session_summaries.sql) found zero production defects; migrations 0001–0038 remain unchanged. Updated the `POST /api/creations` HTTP `503` detail in [action_api.py](../productivity_intelligence/action_api.py#L135-L140) to specify the 720-hour retry window and post-expiry reconciliation requirement, and added five PostgreSQL 16 regression tests across [test_session_postgres.py](../tests/test_session_postgres.py) (expired-session younger artifacts, cross-account isolation, two-connection append race, 256-event ceiling), [test_create_receipts_postgres.py](../tests/test_create_receipts_postgres.py) (720h expiry boundary, post-expiry duplicate risk, revocation denial) and [test_bulk_creates.py](../tests/test_bulk_creates.py) (mid-batch `google_ml.embedding` rollback, SQL/HTTP revoked replay denial, batch expiry boundary). See [PHASE_6_SESSIONS_RECOVERY.md](PHASE_6_SESSIONS_RECOVERY.md). On isolated Python 3.11.18 with disposable PostgreSQL 16.16 (`127.0.0.1:43357`, `pid=134531`): `pip check`, `setup.verify_environment`, Ruff, mypy (80 files), **86/86 targeted Phase 6 tests** (1 expected `StarletteDeprecationWarning`, 125.92s), `evaluate_contracts` (22 cases), `phase3_validate` (38 migrations, `cloud_accessed=False`), `runtime_probe` (plan mode, `passed=False`, `cloud_accessed=False`), YAML (8/8), ShellCheck/`bash -n` (9/9), `node --check`, `git diff --check` and `gitleaks` (88 commits, no leaks) passed. Full suite runs in PR #10 CI. All GCP services remain suspended, and Phase 7 has not started.

## Phase 5 offline authorization controls · 23 December 2026

**HOLD pending independent review and sign-off.** Branched `codex/phase-5-auth-controls` from merged `master` (`19611d8`, [PR #8](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/8)). Hardened [phase5.sh](../setup/phase5.sh) to run `validate_config` inside `require_phase5_acknowledgement()` after local billing-flag checks and before any CLI lookup (removing duplicate post-lookup calls on `cdc-status`, `runtime-promote`, and `runtime-probe`); expanded `phase5_scope` in [common.sh](../setup/common.sh) to 13 protected variables (adding `APPROVED_JOB_SCOPE`, `CLOUD_RUN_JOB`, `CLOUD_RUN_EXECUTION`, `GITHUB_SHA`, `RELEASE_SHA`, `SMOKE_ID_TOKEN`, and `ASSISTANT_INVOKER_TOKEN`) and aligned `PROJECT_ID` grammar with [cloud_guard.py](../setup/cloud_guard.py) and [job_guard.py](../setup/job_guard.py); and rejected empty `PHASE5_APPROVED_ACTION` in [cloud_guard.py](../setup/cloud_guard.py). Reviewed `.github/workflows/phase5-cloud-validation.yml` as source only (unchanged, never dispatched). Expanded offline denial and side-effect tests in [test_operator_gates.py](../tests/test_operator_gates.py), [test_phase5_shell.py](../tests/test_phase5_shell.py), [test_job_guard.py](../tests/test_job_guard.py), [test_cloud_workflow.py](../tests/test_cloud_workflow.py), and [test_phase0_release.py](../tests/test_phase0_release.py), and documented the full 5.1 matrix in [PHASE_5_AUTH_CONTROLS.md](PHASE_5_AUTH_CONTROLS.md). On isolated Python 3.11.18 (`PYTHON_DOTENV_DISABLED=1`, suspension flags set, blackholed proxy/metadata): `pip check`, `setup.verify_environment`, Ruff, mypy (80 files), **634/634 targeted Phase 5 tests** (0 warnings, 21.72s), `evaluate_contracts` (22 cases), `phase3_validate` (38 migrations, `cloud_accessed=False`), `runtime_probe` (plan mode, `passed=False`, `cloud_accessed=False`), YAML (8/8), ShellCheck/`bash -n` (9/9), `node --check`, `git diff --check`, and `gitleaks` (87 commits, no leaks) passed. Full suite runs in PR #9 CI. All GCP services remain suspended; authorization switch stays off, and Phase 6 has not started.

## Phase 4B reporting correctness and CDC lock · 23 December 2026

**HOLD pending independent review and sign-off.** Branched `codex/phase-4b-reporting-cdc-lock` from merged `master` (`a50b5ff`, [PR #7](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/7)). Fixed [evaluate_cdc_trigger.py](../setup/evaluate_cdc_trigger.py) (`schema_version=3`: mandatory `sample_count >= 100`, 7 sustained days required for all 5 hard triggers including `p99_sustained`, finite typed numbers, ordered percentiles `p99 >= p95`, source/window binding, freshness, strict JSON and independent review); hardened [datastream_setup.sh](../setup/datastream_setup.sh) (`describe_or_absent()` distinguishes confirmed `NOT_FOUND` from failed inspection, sets ownership only after create + readback, keeps `cdc-cleanup` guarded by `db_objects_owned=true`, and fixes script-scoped `EXIT` trap variables under `set -u`); and extended [bigquery_setup.py](../setup/bigquery_setup.py) with isolated `candidate_procedure_id` shadow installs, `snapshot_dir` prior DDL/SHA-256 capture and verified `rollback_routine()` rejecting unscoped views. Added Phase 4B.1–4B.4 regression tests in [test_cdc_contract.py](../tests/test_cdc_contract.py), [test_enterprise_phases.py](../tests/test_enterprise_phases.py), [test_bigquery_setup.py](../tests/test_bigquery_setup.py) and [test_analytics_tools.py](../tests/test_analytics_tools.py), and documented the staged analytics-credential rollover in [PHASE_4B_REPORTING_CDC_LOCK.md](PHASE_4B_REPORTING_CDC_LOCK.md). On Python 3.11.18 with disposable PostgreSQL 16.16 (`127.0.0.1:46209`, `pid=112473`): `pip check`, `setup.verify_environment`, Ruff, mypy (80 files), **400/400 targeted Phase 4B tests** (0 warnings, 9.55s), `evaluate_contracts.py` (22 cases), `phase3_validate` (38 migrations, `cloud_accessed=false`), `runtime_probe` (plan mode), YAML (8/8), ShellCheck/`bash -n` (9/9) and `node --check` passed. Full suite runs in PR #8 CI. All GCP services remain suspended; zero Datastream, publication, slot or CDC connectivity exists, and Phase 5 has not started.

## Phase 4A privacy maintenance and recovery · 23 December 2026

**HOLD pending independent review and sign-off.** Branched `codex/phase-4a-privacy-maintenance` from merged `master` (`8d49acc`, [PR #6](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/6)). Audit of [privacy_job.py](../setup/privacy_job.py), [tokenization.py](../productivity_intelligence/tokenization.py), [0008_membership_policy.sql](../setup/migrations/0008_membership_policy.sql), [0024_revoked_erasure.sql](../setup/migrations/0024_revoked_erasure.sql), [0025_bounded_retention.sql](../setup/migrations/0025_bounded_retention.sql), [0033_privacy_maintenance.sql](../setup/migrations/0033_privacy_maintenance.sql) and [0035_chat_retention.sql](../setup/migrations/0035_chat_retention.sql) found zero production code defects. Added two PostgreSQL regression tests in [test_privacy_maintenance_postgres.py](../tests/test_privacy_maintenance_postgres.py) (28-table multi-tenant erasure cascade including `notes.embedding`, `analytics_export_events` and `membership_invitations` as actor and target, plus harmless maintenance replay preserving live preferences, younger artifacts and parent-last quota cleanup) and documented the full retention matrix, subject-token key-version policy and out-of-place restore reconciliation checklist in [PHASE_4A_PRIVACY_MAINTENANCE.md](PHASE_4A_PRIVACY_MAINTENANCE.md). On Python 3.11.18 with disposable PostgreSQL 16.16: `pip check`, `setup.verify_environment`, Ruff, mypy (80 files), **60/60 targeted Phase 4A tests** (1 warning, 70.84s), `evaluate_contracts.py` (22 cases), `phase3_validate` (38 migrations, `cloud_accessed=false`), `runtime_probe` (plan mode), YAML (8/8), ShellCheck/`bash -n` (9/9) and `node --check` passed; the local full pytest attempt passed 96%+ with zero failures before hitting the command timeout (full suite runs in PR #7 CI). All GCP services remain suspended; live maintenance backlog, CDC tombstone and PITR restore reconciliation remain open under Phase 11.5, and Phase 4B has not started.

## Phase 3 persistent workflows and private dispatch · 22 December 2026

**HOLD pending independent review and sign-off.** Branched `codex/phase-3-workflows-dispatch` from merged `master` (`a46dfd5`, [PR #5](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/5)). Tightened Cloud Run origin validation in [dispatch.py](../productivity_intelligence/dispatch.py#L34-L61) to match [dispatch_plan.py](../setup/dispatch_plan.py#L10); expanded [test_dispatch.py](../tests/test_dispatch.py) (malformed/colliding origins, strict OIDC claim denials on both `/internal/scan` and `/internal/work`, missing auth on `/internal/work`), [test_dispatch_postgres.py](../tests/test_dispatch_postgres.py) (explicit `42501` worker denials proving no approval/mutation authority, unbound/malformed/injected jobs, flat-goal `missing_task` and manual-vs-queued race without the worker, and `parallel-review/v1` end-to-end dispatch), and [test_dispatch_plan.py](../tests/test_dispatch_plan.py) (4 distinct service accounts, queue/schedule limits, database secret preconditions, IAM bindings and confirming `deploy.sh full` does not apply the worker plan); and completed the optional worker release and reversal runbook in [PHASE_3_WORKFLOWS_DISPATCH.md](PHASE_3_WORKFLOWS_DISPATCH.md). Full offline suite on Python 3.11.18 with disposable PostgreSQL 16.16 (`127.0.0.1:41775`, `pid=77620`) and sandboxed Chrome: **1,632 passed, 0 failed, 0 errors, 0 skips, 15 warnings, 93% coverage** (3,935 statements, 286 missed). All GCP services remain suspended; live `DISPATCH_DB_USER`, OIDC forwarding, cross-Toolbox denial, Cloud Tasks throttling and drain rehearsal remain open under Phase 11.5, and Phase 4A has not started.

## Phase 2 AI behavior, response quality and usage limits · 22 December 2026

**HOLD pending independent review and sign-off.** Branched `codex/phase-2-ai-quality-limits` from merged `master` (`6440405`, [PR #4](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/4)). Extended [response_validation.py](../productivity_intelligence/response_validation.py) to catch raw Python tracebacks, `Authorization`/`X-Serverless-Authorization` headers, internal runtime IDs and DB error internals; added `build_redacted_capture()` in [evaluation.py](../productivity_intelligence/evaluation.py) and optional `--redacted-out` in [evaluate_contracts.py](../setup/evaluate_contracts.py); and added regression coverage for empty/dependency-failure/unsupported responses, redacted captures, interrupted streams retaining the full token hold, two-process last-token contention and UTC day rollover. Full offline suite on Python 3.11.18 with disposable PostgreSQL 16.16 (`127.0.0.1:55435`, `pid=63462`) and sandboxed Chrome: **1,619 passed, 0 failed, 0 errors, 0 skips, 15 warnings, 93% coverage** (3,934 statements, 286 missed). See [PHASE_2_AI_QUALITY_LIMITS.md](PHASE_2_AI_QUALITY_LIMITS.md). Live accuracy and spend remain unknown (Phase 11.4); all GCP services remain suspended and Phase 3 has not started.

## Phase 1 identity, tenancy and permissions · 22 December 2026

**HOLD pending independent review and sign-off.** Branched `codex/phase-1-identity-tenancy` from merged `master` (`83edfa9`, [PR #3](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/3)). Enforced `IDENTITY_PLATFORM_WEB_API_KEY_SECRET` (Secret Manager name, pinned numeric version) in production full `identity_platform` mode, validated HTTPS non-userinfo `IDENTITY_BEFORE_CREATE_URL` in [common.sh](../setup/common.sh) for controlled registration, added `ASSISTANT_SA` `roles/secretmanager.secretAccessor` for that secret in [provision.sh](../setup/provision.sh), authenticated private production `/healthz`, `/health` and `/readyz` checks via `X-Serverless-Authorization` over stdin in [deploy.sh](../setup/deploy.sh), and supported optional `X-Serverless-Authorization` alongside `Authorization` in [smoke_test.py](../setup/smoke_test.py) and [runtime_probe.py](../setup/runtime_probe.py). Full offline suite on Python 3.11.18 with disposable PostgreSQL 16.16 (`127.0.0.1:55434`, `pid=51011`) and sandboxed Chrome: **1,605 passed, 0 failed, 0 errors, 0 skips, 15 warnings, 93% coverage** (3,912 statements, 284 missed). See [PHASE_1_IDENTITY_ACCESS.md](PHASE_1_IDENTITY_ACCESS.md) for the credential map, SQL/IAM matrix, verification details and Phase 11.2 review flags. No GCP calls, credentials or remote workflows ran; live suspension remains unverified and Phase 2 has not started.

## Phase 0 local acceptance rerun · 22 December 2026

**HOLD pending independent review and sign-off.** On `codex/phase-0-release-baseline` at `cc3e2491b65fe9e8205cee67ab1ae3ab5c65e6c0` (unchanged source, pins and migrations 0001–0038), a complete Linux x86_64 Python 3.11.18 wheel cache (159 wheels) resolved the earlier blocked offline installation. All Phase 0 checks passed—including `pip check`, `setup.verify_environment`, Ruff, mypy (80 files), disposable PostgreSQL 16.16 with ownership verification, sandboxed Chrome, the full suite (**1,586 passed, 0 failed, 0 errors, 0 skips, 15 warnings, 93% coverage**), evaluation contracts (22 cases), offline Phase 3 evidence, plan-mode runtime probe (`passed=false`, `cloud_accessed=false`), ShellCheck, Bash/Node syntax, YAML (8 files), Markdown links (23 files), Gitleaks (history and working tree), `pip-audit` on runtime and migration requirements (0 known vulnerabilities) and all four local Docker image builds and offline inspections. See the [full rerun record, caveats and cleanup verification](PHASE_0_BASELINE.md#offline-acceptance-rerun--22-december-2026). No GCP calls, credentials or remote workflows ran; live suspension remains unverified and Phase 1 has not started.

## Merged baseline through 0038 · 22 December 2026

**Production on hold.** [Merge e50cfcd](https://github.com/PiyushJayant/productivity-intelligence-platform/commit/e50cfcd11f12d02b4c8c56b829f94b7194a58dc9) includes the nine offline hardening packages. [CI for that commit](https://github.com/PiyushJayant/productivity-intelligence-platform/actions/runs/51052534156/job/157627992291) passed on Python 3.11 with PostgreSQL 16 and headless Chrome: 1,579 tests passed, 15 warnings, 93% statement coverage of `main` and `productivity_intelligence`. The run also built four local images. This evidence applies only to that commit. It does not establish live behavior, the current cloud state or cost.

Follow the [feature freeze and completion plan](IMPLEMENTATION_PHASES.md). Phase 5 is the authorization mechanism. Only Phase 11 may contain live or billable activity, with separate approval for each operation. No new phase is signed off by this entry.

## Historical pre-merge working tree through 0038

**Production remains on hold.** The [nine offline packages](OFFLINE_HARDENING.md) start from merged master [15eb059](https://github.com/PiyushJayant/productivity-intelligence-platform/commit/15eb0595c832623f0154b4f7bc778bb443db7637). Migrations 0001–0034 are unchanged. The ordered template digest through 0038 is `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`. The previous merge's CI applies only to that revision. Review the current local evidence separately. Use the [stage procedure](ROLLOUT.md) and [operator checklist](OPERATOR_CHECKLIST.md) for any future authorized window.

### Local verification on Windows · 22 December 2026

These observations apply to the local changes on top of the merge. Test groups overlap. Do not add their counts to the full run.

| Check | Evidence | Limit |
|---|---|---|
| Dependencies and analysis | Python 3.12.16 with ADK 1.40.0 and OpenTelemetry API 1.45.2 passed `pip check`, `setup.verify_environment`, Ruff and mypy across 80 files. All four requirements files are unchanged. | The development interpreter is separate from the stale checkout environment. Fresh advisory checks and Python 3.11 CI remain pending. |
| Full suite | **1,578 passed, zero failures, zero errors, zero skips and 15 warnings in 530.26 seconds.** Coverage was **93%** of 3,912 Python statements with 290 missed. The first run had 1,534 passes and two failures. The skills fixture still expected scanner deletion. The shutdown fixture stamped evidence at collection. Both corrected cases and the ten-minute expiry boundary passed before the full rerun. | Coverage includes `main` and `productivity_intelligence`. SQL, setup scripts and browser JavaScript are outside the percentage. Warnings concern Starlette test transport, loopback HTTP and experimental ADK credentials. |
| Database | Private loopback PostgreSQL 18 passed clean setup, populated upgrades from both 0022 and 0034 through 0038, and an empty second pass. Existing history, approvals, replay and queued work survived. A grant comparison added after full-suite collection confirmed matching public-schema relation, column and function grants for all three paths. That final subset passed 10 tests with one warning. All 294 upgrade, baseline, rollout, runtime release, stage and shell cases passed together with one Starlette warning. | The fixture substitutes the embedding function and vector type. Rehearse the actual AlloyDB environment and recovery separately. |
| Release environment | With `GITHUB_SHA` set to the merged SHA, 300 tests passed across the load, probe, workflow, stage, rollout and release suites. | A simulated CI setting cannot attest a build. |
| Retention and identity | The initial reproduction removed 199 remaining events and a younger file on a session listing. The corrected path preserves both. A fixture with 101 old events drains in batches of 40, 40 and 21. Provider doubles verify the configured realm, readback and preservation of unrelated claims. The reporting query excludes disabled members. | Real provider policy, backlog, grants and read performance remain unverified. |
| Quotas and evaluation | Tests exercise suspension during admission, known unused reservations, uncertain usage and a single transport attempt. Both the module and CI script accepted all 22 [evaluation cases](EVALUATION.md). | No model calls or live usage measurements. |
| Browser | All 12 console scenarios passed in a separate sandboxed Chromium headless shell run, including keyboard access, competing windows, lost responses and invalid receipts. Each invocation used a fresh pytest base. | Local synthetic routes. No claim about provider availability or device accessibility. |
| History and overload | Three reads over 4,096 synthetic events with 2 KiB of text each returned the newest 64 in four calls per read. Elapsed times were 748.11, 1,220.17 and 988.46 ms. Peak traced Python heap was 824,125 bytes. The queue fixture exercised throttling, ambiguous delivery and three idle scans with zero model calls. | Local loopback times include connection setup and memory tracing. They do not establish production latency or memory use. |
| Source checks | Node syntax, eight YAML files, nine Bash scripts, ShellCheck, local links across 22 Markdown files and `git diff --check` passed. New files were checked separately. Gitleaks scanned the nonignored working tree with redaction and found no leaks. | Git reported six line-ending conversion warnings. Repeat the scan with history on the proposed commit. |
| Local images | All four offline image rebuilds passed with `--network=none --pull=false`. The assistant matched 52 files and the migration image matched 50. Both passed `pip check`. Migration imports and the 0038 digest passed. The two Toolbox manifests matched byte for byte. | BuildKit lost the first job. The local Docker builder reused the dependency and base layers from the existing `localcheck-8a7d4ed8` images by immutable ID and replayed the source and configuration instructions. Clean builds, dependency resolution, signing and registry provenance remain outstanding. |
| Operator controls | CLI and API doubles exercise action scopes, inventory drift, evidence rejection, one traffic step at a time and blocked shutdown on unfinished work. `setup.phase3_validate` passed with 38 migrations. The runtime probe returned `mode=plan`, `cloud_accessed=false`, `passed=false`. | No live identity, project, billing, service, queue, traffic, monitoring or shutdown verification. The shutdown parser requires the reviewed project ID. Numeric aliases need provider validation. |

## Historical working tree through 0034 · 22 December 2026

**Hold production.** `feature/production-readiness` and the inspected GitHub default branch shared `a6ac79e08ef1b05afdc2ec389eeaa35f93ba1bdc`. The working tree contains local changes. The index remains empty. [PR 1](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/1) and its upstream checks cover the merged baseline through 0022. Follow the [phase evidence, commands and draft PR](IMPLEMENTATION_HANDOFF.md), [architecture](ARCHITECTURE.md) and [operator checklist](OPERATOR_CHECKLIST.md).

| Check | Local result | Remaining boundary |
|---|---|---|
| Environment | Python 3.12.16, ADK 1.40.0, OpenTelemetry API 1.45.2. A separate fresh installation of the development requirements also passed pip consistency and direct pin verification. | Existing checkout environment was stale and remains unchanged. CI uses Python 3.11. |
| Browser | Reproduced two Windows setup errors scanning the existing pytest temp directory. A fresh, nonexistent GUID child on each run bypassed that failure. Both tests then surfaced a one-millisecond timing assumption. [The harness](../tests/test_console_browser.py) now observes busy state with a timeout. Both original tests passed repeatedly. All seven scenarios passed in installed Chrome in 40.62 seconds and in Chromium headless shell. | Synthetic endpoints, sandbox enabled. Verify live provider and device accessibility separately. |
| SQL | Private loopback PostgreSQL 18. Fresh setup and [populated 0022 upgrade](../tests/test_upgrade_postgres.py) passed through 0034. The second application returned an empty list. Role denials, session history, pending workflow, approval and replay survived the upgrade. | Embedding provider and vector type substituted. Rehearse actual AlloyDB grants, extension behavior and recovery before use. |
| Regression | **1,007 passed, zero failed, zero errors, zero skipped, 15 warnings in 351.99 seconds.** Statement coverage was **92%** of 3,714 statements with 298 missed. The earlier 1,000-test run preceded seven additional load consistency regressions. All seven failed before the fix and passed in a 200-test subset. | Coverage is scoped to `main` and `productivity_intelligence`. SQL, setup and JavaScript are outside the percentage. Warnings concerned a deprecated Starlette test client transport, local HTTP transport and experimental ADK credential services. |
| Delivery | Ruff, mypy on 74 files, 18 deterministic routing cases, offline delivery validation, Node syntax, eight YAML files, nine Bash scripts, ShellCheck, links across 19 Markdown files and Git whitespace checks passed. Git reported four line-ending conversion warnings. Both runtime and migration requirements passed pip-audit. Gitleaks found no leaks in the nonignored source snapshot. | Repeat checks on the authorized commit including history, signed build provenance and registry evidence. |
| Images | All four local builds passed. Network-disabled inspections matched 52 assistant files, 45 migration files and both Toolbox manifests to the checkout. Python images passed pip consistency. Migration imports and the 0034 manifest matched. | Local tags only. Rebuild and attest on the reviewed commit. No services were started against cloud dependencies. |
| Operations | Plan-mode probe reported `passed=false` and `cloud_accessed=false`. Stage and component rollback checks used synthetic evidence. | External auth, IAM, queue recovery, real load, model spend, alerting, optional CDC, restore, controlled traffic and shutdown need separately approved verification. |

The ordered template SHA-256 through 0034 is `a0611e7737ff03082ba6004868e6e268b8b2f163a8a0799196830057cf991517`. The prefix through 0022 remains `a37f6777ab0e555ae2a632292ec7dd14b8eaece121c71239eb076d96f1b48709`. Neither fingerprint establishes live schema state.

## Historical local run through 0029 · 22 December 2026

These observations predate the Windows browser fix and the 0030–0034 continuation. They describe a separate run.

| Check | Observed evidence | Limit |
|---|---|---|
| Baseline | GitHub [master at a6ac79e](https://github.com/PiyushJayant/productivity-intelligence-platform/commit/a6ac79e08ef1b05afdc2ec389eeaa35f93ba1bdc) contained the original 22 migrations. [CI run 50867552068](https://github.com/PiyushJayant/productivity-intelligence-platform/actions/runs/50867552068) reported 641 passing tests on that upstream snapshot. | The earlier ledger cited `b8cffee`. At continuation intake the local branch pointed at `a6ac79e`. Upstream CI covered the merged tree only. |
| Interpreter | Windows, isolated Python 3.12.16, ADK 1.40.0, OpenTelemetry API 1.45.2, PostgreSQL 18.3. `python -m setup.verify_environment` and `python -m pip check` passed. | The pre-existing checkout virtual environment has older ADK and telemetry versions. Use an interpreter that passes both checks. |
| Regression | **817 passed, two skipped, 11 warnings** in the final full local run. Python statement coverage was **91%** across 3,235 statements with 276 missed. | [pyproject.toml](../pyproject.toml) measures `main` and `productivity_intelligence`. SQL, setup scripts and browser code are outside this percentage. Warnings came from test HTTP transport, Starlette test-client deprecation and experimental ADK credentials. |
| Upgrade and persistence | [test_upgrade_postgres.py](../tests/test_upgrade_postgres.py) passed for populated 0022 to 0029 and a second no-op pass. The runtime acceptance, erasure, workflow overlap, booking replay, session paging and retention tests ran against the disposable instance. | [test_release_postgres.py](../tests/test_release_postgres.py) substitutes the vector type and embedding provider. No production instance was contacted. |
| Console | JavaScript syntax passed. The picker and booking scenarios passed with a temporary Node DOM simulation. [test_console_browser.py](../tests/test_console_browser.py) contains both browser cases. | Windows blocked the headless Chrome process. Those two real-browser tests were skipped locally. [CI](../.github/workflows/ci.yml) now requests Chrome explicitly. |
| Static and operational | Ruff, mypy on 70 source files, syntax checks for nine shell scripts and parsing eight YAML files passed. All 18 deterministic routing cases validated. The offline delivery contract passed. | No live model ran. Docker engine access was denied. Local ShellCheck and Gitleaks were unavailable. New image builds, dependency audit, secret scans and CI remain open. |
| Release and recovery | [test_runtime_probe.py](../tests/test_runtime_probe.py) and [test_runtime_release.py](../tests/test_runtime_release.py) exercise a four-image manifest, five reads, digest drift, stale evidence, target binding and recovery limits. | The plan-mode probe correctly reported `cloud_accessed=false` and `passed=false`. Operator-supplied recovery measurements still require verification. |

The ordered template manifest SHA-256 through 0029 is `cb8b819f3f7960a02b060c6e502e63f27698b55b1a33110e61fb7aef0072f17c`. The immutable 0022 prefix remains `a37f6777ab0e555ae2a632292ec7dd14b8eaece121c71239eb076d96f1b48709`. These fingerprints cover the migration templates. They do not attest to a deployed database.

### Release decision

Keep scheduled execution, CDC and billing disabled until approved. Confirm the clean commit, browser and container checks, Identity Platform claim flow, independent service permissions, alert delivery, real fixture size, measured sustained load, contention across replicas, and isolated recovery before activating production. At that time a production traffic change moved 100% of the assistant. Reversing assistant traffic leaves shared schema, reporting and Toolbox changes in place.

## Historical evidence through migration 0022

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
