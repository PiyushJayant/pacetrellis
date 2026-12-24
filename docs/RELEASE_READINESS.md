# Release readiness

**Phase 10 is on hold for independent review.** The required automated offline checks passed on the candidate below. Release engineering owns the evidence. The domain reviewers in the [implementation plan](IMPLEMENTATION_PHASES.md), the DBA, SRE and an independent change approver still need to sign the exact candidate, scope, action list and cleanup plan. No offline qualification or live approval has been issued.

**Phase 11 is locked.** Keep all GCP services suspended and billing disabled. No GCP access, hosted workflow, deployment or billing change occurred during validation. Live service and billing state remain unverified. The [operator checklist](OPERATOR_CHECKLIST.md) requires separate authority for each live operation.

## Offline candidate

Audited on 24 December 2026 UTC. The candidate is clean commit `689405b04a8cf5cbb5ead67fd4df4db4416ee2fc`, Git tree `7793ba3e8775d0af8f6fe086e60e73269a0b0262`. The only subsequent change is this evidence page. All results below cover the same checkout.

| Input | SHA-256 |
|---|---|
| 291 checkout files | `c90efd65d7eab1fa47953b28da7f2495244c7e212de9c1a1b48d3894de39f9f5` |
| 101 test modules | `edf3a355c03864eeb137943b7425ea81df43c47dcdf34447cb8d937cbc7df383` |
| Four requirements files | `0da01b30ccac8b11537963947d9fc02c6d835065fbe0460c346c89d406c5db31` |
| `.env.example` and `pyproject.toml` | `e1b30be9c112912570896626949de0b128f3d2c1557756ba5ef8d143c141471b` |
| Four Dockerfiles, `.dockerignore` and `.gcloudignore` | `547c28e6e99b644a35c6f1d78766cf71d80127c7323b995d266a313927415247` |
| [CI definition](../.github/workflows/ci.yml) | `fd9c7834bfb4065fe00f48c63b50ff03b052c8544c6688dada810739cd4ca9ef` |

For each row, hash the sorted repository-relative filenames using UTF-8 and forward slashes. After each name append one NUL byte and the binary SHA-256 of that file. Use the tested checkout's exact bytes. No deployment configuration or credentials belong in this inventory.

## Audit against the implementation plan

Each item links to its acceptance criteria in the plan. Automated offline checks passed for all 32 items. Independent review remains pending for every row.

| Plan items | Owners | Offline results |
|---|---|---|
| [0.1–0.4](IMPLEMENTATION_PHASES.md#phase-0--fix-the-release-baseline) | Release engineering | [Release checks](../tests/test_release_baseline.py) cover direct pins, immutable SQL prefixes, the five-version CI matrix and the required aggregate check. CI uses strict dependency audits and the same Python image checks as local acceptance. Both build contexts exclude probe and release evidence. |
| [1.1–1.2](IMPLEMENTATION_PHASES.md#phase-1--identity-tenancy-and-permissions) | Identity engineering and database security | [Identity checks](IDENTITY.md) cover separate invoker and user tokens, revocation data, tenant scope and owner protections. Operation records bind account lookup and claim updates to the configured principal, project and realm. |
| [2.1–2.2](IMPLEMENTATION_PHASES.md#phase-2--ai-behavior-response-quality-and-usage-limits) | AI engineering and QA | [Evaluation](EVALUATION.md) covers routing, tool results, clarification and refusal. [Quota checks](../tests/test_quota_postgres.py) exercise contested admission, cancellation and settlement. |
| [3.1–3.2](IMPLEMENTATION_PHASES.md#phase-3--persistent-workflows-and-private-dispatch) | Backend engineering and SRE | [Workflow tests](../tests/test_workflow_postgres.py) cover progression, retries and lease recovery. The [dispatch plan](../tests/test_dispatch_plan.py) has private targets, disabled execution and paused triggers. |
| [4A.1–4A.2](IMPLEMENTATION_PHASES.md#phase-4a--privacy-maintenance-and-recovery) | Privacy engineering and DBA | [Privacy controls](PRIVACY_MAINTENANCE.md) cover retention, erasure, revocation and recovery. The job validates transaction counts and keeps request IDs and provider failures out of its output. |
| [4B.1–4B.4](IMPLEMENTATION_PHASES.md#phase-4b--reporting-correctness-and-cdc-lock) | Data engineering and database security | [Reporting](REPORTING.md) covers bounded results and controlled promotion and recovery. [CDC tests](../tests/test_cdc_contract.py) check consistent daily measurements, freshness and ownership before any change. Replication stays disabled. |
| [5.1–5.2](IMPLEMENTATION_PHASES.md#phase-5--prove-authorization-controls-offline) | Platform security and FinOps | [Authorization controls](PHASE_5_AUTH_CONTROLS.md) reject mismatched private profiles, job executions, actions and targets. Simulated failure paths retain separate emergency suspension and cost checks. |
| [6.1–6.2](IMPLEMENTATION_PHASES.md#phase-6--sessions-memory-and-write-recovery) | Application backend | [Session recovery](../tests/test_session_postgres.py) and [bulk writes](../tests/test_bulk_creates.py) exercise tenant isolation, restart and retry. Session history suppresses provider error details. |
| [7.1–7.2](IMPLEMENTATION_PHASES.md#phase-7--consent-scheduling-and-calendar-accuracy) | Application engineering and QA | [Approval](../tests/test_action_approvals_postgres.py) and [booking](../tests/test_booking_postgres.py) checks exercise explicit consent, changed targets, conflicts, competing decisions and timezone boundaries. |
| [8.1–8.3](IMPLEMENTATION_PHASES.md#phase-8--console-and-complete-user-journey) | Frontend engineering and QA | [Browser tests](../tests/test_console_browser.py) and the [learner journey](../tests/test_learning_journey.py) cover sign-in, review, scheduling and recovery. Interrupted streams preserve the retry key. Smoke checks require a matching tool result and complete final answer. |
| [9.1–9.3](IMPLEMENTATION_PHASES.md#phase-9--monitoring-performance-and-evidence) | SRE and data engineering | [Monitoring and probes](PHASE_9_MONITORING_EVIDENCE.md) cover 15 runtime metrics, scoped responses, malformed records, protected load evidence and separate cleanup receipts. Both probe plans reported no cloud access, no changes and no live pass. Staging remained ineligible for promotion. |
| [10.1–10.4](IMPLEMENTATION_PHASES.md#phase-10--release-rollback-and-shutdown-rehearsal) | Release engineering, DBA, SRE and independent change approver | [Release rehearsals](PHASE_10_RELEASE_SHUTDOWN.md) cover private bootstrap, upgrades, digest and manifest checks, tagged traffic, authenticated smoke, rollback readback, suspension and teardown. Simulated stale generations, public grants, wrong routes and incomplete evidence blocked acceptance. |

## Regression results

Each Windows x64 run used a fresh environment, hash-locked wheels without index access, the [complete suite guard](../setup/ci_pytest.py), a private loopback PostgreSQL 18 instance and a sandboxed Chromium headless shell (build 1243). The runner checked process and database ownership and all five connection settings. All final runs passed **2,198 tests and five subtests each**, with zero failures, skips or deselections. Statement coverage was 93% for `main` and `productivity_intelligence`.

| CPython | Role | Packages audited | Warnings | Seconds | Offline fixture |
|---|---|---:|---:|---:|---|
| 3.15.3 | Release | 160 | 115 | 534.10 | `pip-dev-app-4in7_vis` |
| 3.14.11 | Compatibility | 160 | 115 | 579.34 | `pip-dev-app-lt185ugo` |
| 3.13.14 | Compatibility | 161 | 21 | 643.08 | `pip-dev-app-1mp5zw40` |
| 3.12.16 | Compatibility | 160 | 21 | 473.62 | `pip-dev-app-r_6e9dxh` |
| 3.11.9 | Compatibility | 161 | 21 | 483.45 | `pip-dev-app-scnxb1mm` |

The full matrix passed 10,990 tests and 25 subtests. The runner completed each suite and verified its cleanup before starting the next. Docker builds ran separately.

- Each interpreter compiled 191 Python files with warnings treated as errors and passed the six standalone baseline tests. The default release guard rejected 3.13. Installed inventories, direct pins, `pip check`, Ruff, mypy across 88 source files, 22 deterministic evaluation cases and the Phase 3 contract passed on every version.
- QA should retest the Starlette test client when replacing its deprecated transport. Platform security restricts HTTP Toolbox doubles to isolated tests to prevent credential exposure. Identity and AI engineering must retest sign-in and session handling on ADK upgrades because the credential services are experimental. On 3.14 and 3.15 the SDKs added 94 deprecation warnings. Release engineering should verify Toolbox drops its deprecated asyncio call before 3.16 and Gen AI drops its deprecated typing reference before 3.17.
- All nine shell scripts passed Bash syntax checks and ShellCheck. Console JavaScript syntax, eight YAML files, Markdown links and Git whitespace checks passed. Gitleaks found no leaks in the checkout or reachable Git history.
- The database tests covered clean installation, populated upgrades from 0022 and 0034, checksum drift, grants and replay through 0038. Local PostgreSQL uses substitutes for provider vector and embedding functions. Hosted CI uses PostgreSQL 16. Neither managed extensions nor the hosted runner were exercised.
- The trusted ingress proxy, actual IAM grants, controlled registration, live traffic and billing state require separately authorized verification. In particular, provisioning does not grant Identity Platform account lookup or claim-writing permissions. The [identity review](IDENTITY.md) must establish effective permissions and denials before live use.

## Docker results

The [offline builder](../setup/offline_images.py) used Linux amd64 Docker with local base aliases, no pulls, network-disabled build steps and verified wheels mounted only for installation. The Python 3.15.3 base was `sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a`. Both Toolbox Dockerfiles pin index `sha256:fbd9e4898456d68f0ea0069c17bbc2ed1eb7d8467671b625c129036f3a8f4717`. The matching local amd64 manifest was `sha256:c679cd6728c8f39d49a73b171ee3c6c59914f37b35dd46a1fc499265c7784d1b`. The index, manifest, configuration and all 20 layers were verified locally.

| Image | Local image ID | Verified application files |
|---|---|---:|
| Assistant | `sha256:488b3df6c7f3f1440b2f68affaccdf7910a4950438719d4d818f9618483b503d` | 53 |
| Migration | `sha256:3a67d1a105309edac96291ab265092301149f69c42966a9e256bd25adba1d1da` | 50 |
| Application Toolbox | `sha256:3ca79ec61db1c98e465724a4479ba2e88b67316834eb612f1c1d123a350ef34d` | 1 |
| Dispatch Toolbox | `sha256:3cd085780a428745b42494bb477fbe5bb9bff92e1f229a49178d1fdd17c5e63f` | 1 |

All four passed byte comparisons, startup configuration and credential exclusions. The two Toolboxes run as `nonroot` with separate manifests. The Python images passed dependency checks and imports. All 123 runtime and 28 migration package selections matched the staged inventories. The packaged 38-migration manifest matched the checkout digest `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`. Local image IDs cannot authorize promotion. That requires protected build provenance.

## Dependencies and cleanup

All inputs came from local storage. With networking blocked, pip-audit 2.9.0 replayed saved PyPI records for 802 Windows package entries covering 176 distinct releases, plus 130 distinct Linux releases including the base installer. No findings or skipped packages were reported. All 252 Windows and 129 Linux wheels matched the published hashes in those records. These results cover the 23 December 2026 Python advisory snapshot. They exclude later advisories, operating system and Go components.

Verify the archives below against their SHA-256 values before use. Both ZIPs and the Python base are retained outside Git. The Linux ZIP includes the Toolbox index, its platform image, the wheels and the reviewed hash list. Follow the [offline image instructions](../README.md#offline-image-checks) to restore the local bases when needed.

| Bundle | SHA-256 |
|---|---|
| `python-offline-windows-x64-79fdc83.zip` | `23a2e5f9e58e8c3abcdfe1a6fa4ec1d26f4e712ac3a033fe5985bf9b7fb54aac` |
| `python-offline-linux-amd64-315.zip` | `bd19e3835710076efcacfa04cc5ce8ee067115f8a6865bb9f0ff68cac4d6db9e` |
| `python-base-315-linux-amd64.tar` | `e1f6cd39ef54f93f3c0fedfc00fa70d243afe170d7fd0e00b7030c21a361fe1c` |

The runners verified removal of test roles, disposable databases, test PostgreSQL processes, browser profiles, inspection containers, temporary images, build aliases, extracted inputs and virtual environments. Keep independent review open until the [release conditions](IMPLEMENTATION_PHASES.md#phase-10--release-rollback-and-shutdown-rehearsal) are signed.
