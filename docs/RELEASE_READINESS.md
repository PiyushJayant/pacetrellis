# Release readiness

**Phase 10 · OFFLINE-QUALIFIED / LIVE-UNVERIFIED.** Under the [single-maintainer process](IMPLEMENTATION_PHASES.md#single-maintainer-review-for-pr-15), the sole maintainer authorized offline review and merge of [PR #15](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/15) into `master`. The local checks and cleanup passed. This decision carries no independent sign-off.

**Phase 11 is locked.** Keep GCP services suspended and billing disabled. The offline checks involved no GCP access, hosted workflow, deployment or billing change. Live state remains unverified. [Entry to Phase 11](IMPLEMENTATION_PHASES.md#phase-11-all-billable-and-live-operations) requires independent review of the exact candidate and separate authorization for each live action.

## Offline candidate

Reviewed on 24 December 2026 UTC against `master` at `096d89460dd961472e9f53edec87ef13ae40ffcd`. The clean candidate is `851abc5fdce63bb32d6d4d48ab1d95f2cd78fe6e`, Git tree `bdf28cfa3f444d9a2c129ce99c22e2c34ebfd0cc`. The only file updated after the full run is this evidence page. The merge must preserve the reviewed PR tree.

| Input | SHA-256 |
|---|---|
| 291 checkout files | `235f56b9448b02421ad63d23acd313ecc1ba38c3faf620f81852f769e7266f9b` |
| 101 test modules | `92ef20ad6b11a17731c423059e15bb0c6babc7ba300f11a36abefbf486d356d1` |
| Four requirements files | `a17fe09a8145e00988993cddcf4535cb9810174c02f3a3183141a05fa74493cd` |
| `.env.example` and `pyproject.toml` | `644dfeedb1cd29367d3ae5b449a720cf94a21157fa1e4f708cd58e4a3b4402f4` |
| Four Dockerfiles, `.dockerignore` and `.gcloudignore` | `547c28e6e99b644a35c6f1d78766cf71d80127c7323b995d266a313927415247` |
| [CI definition](../.github/workflows/ci.yml) | `d9ba6290c829f1941b0ec71ca70e1d01317fb023fdc7f1de8c30133070af47d2` |

For each row, hash the sorted repository-relative filenames using UTF-8 and forward slashes. After each name append one NUL byte and the binary SHA-256 of that file. Use the tested checkout's exact bytes. No deployment configuration or credentials belong in this inventory.

## Audit against the implementation plan

The maintainer owns all four decisions for this PR. The review covered the entire change against `master`, including prerequisite commits. The automated checks passed for all 32 items. The table links each group to its acceptance criteria.

| Review area | Offline decision |
|---|---|
| Domain | Accept the tested behavior and denial cases below with the documented limits on provider coverage. |
| Database | Accept the grants, migration checksums, populated upgrades, replay, erasure and recovery checks. Managed extensions still need live verification. |
| Site reliability | Accept simulated failure handling, private rollout, rollback and suspension rehearsals. No live service, cost or recovery result is inferred. |
| Change approval | Accept publication and merge of this candidate and its evidence only. Preserve the workflow hold and verify the merged tree. Reopen review for any other change. |

| Plan items | Review areas | Offline results |
|---|---|---|
| [0.1–0.4](IMPLEMENTATION_PHASES.md#phase-0--fix-the-release-baseline) | Release engineering | [Release checks](../tests/test_release_baseline.py) cover direct pins, immutable SQL prefixes, the CPython 3.15 runtime and the required CI `test` job. CI uses strict dependency audits and the same Python image checks as local acceptance. Both build contexts exclude probe and release evidence. |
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
| [10.1–10.4](IMPLEMENTATION_PHASES.md#phase-10--release-rollback-and-shutdown-rehearsal) | Release engineering, database, reliability and change approval | [Release rehearsals](PHASE_10_RELEASE_SHUTDOWN.md) cover private bootstrap, upgrades, digest and manifest checks, tagged traffic, authenticated smoke, rollback readback, suspension and teardown. Simulated stale generations, public grants, wrong routes and incomplete evidence blocked acceptance. [Manifest tests](../tests/test_runtime_release.py) reject noncanonical line endings even with matching evidence hashes. |

## Regression results

A clean Windows x64 environment used hash-locked wheels without index access, the [complete suite guard](../setup/ci_pytest.py), a private loopback PostgreSQL 18 instance and a sandboxed Chromium headless shell (build 1243). The runner checked process and database ownership and all five connection settings.

| CPython | Results | Coverage | Warnings | Seconds | Offline fixture |
|---|---|---:|---:|---:|---|
| 3.15.3 | 2,204 passed and 2 subtests passed | 93% | 115 | 453.00 | `pip-dev-app-dq0j7bnj` |

The complete suite reported zero failures, skips or deselections. The Docker builds ran separately after fixture cleanup.

- The release interpreter compiled 191 Python files with warnings treated as errors. The Python and release baseline tests passed separately. Installed inventories, direct pins, `pip check`, Ruff, mypy across 88 source files, 22 deterministic evaluation cases and the Phase 3 contract passed.
- QA tracks the Starlette test transport deprecation. Platform security restricts HTTP Toolbox doubles to isolated tests. On dependency updates, retest authenticated sessions against the experimental ADK credential services and recheck deprecated asyncio and typing usage in the Toolbox and Gen AI SDKs.
- All nine shell scripts passed Bash syntax checks and ShellCheck. Console JavaScript syntax, eight YAML files, Markdown links and Git whitespace checks passed. Gitleaks found no leaks in the checkout or reachable Git history.
- The database tests covered clean installation, populated upgrades from 0022 and 0034, checksum drift, grants and replay through 0038. Local PostgreSQL uses substitutes for provider vector and embedding functions. Hosted CI uses PostgreSQL 16. Neither managed extensions nor the hosted runner were exercised.
- The trusted ingress proxy, actual IAM grants, controlled registration, live traffic and billing state require separately authorized verification. In particular, provisioning does not grant Identity Platform account lookup or claim-writing permissions. The [identity review](IDENTITY.md) must establish effective permissions and denials before live use.

## Docker results

The [offline builder](../setup/offline_images.py) used Linux amd64 Docker with local base aliases, no pulls, network-disabled build steps and verified wheels mounted only for installation. The Python 3.15.3 base was `sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a`. Both Toolbox Dockerfiles pin index `sha256:fbd9e4898456d68f0ea0069c17bbc2ed1eb7d8467671b625c129036f3a8f4717`. The matching local amd64 manifest was `sha256:c679cd6728c8f39d49a73b171ee3c6c59914f37b35dd46a1fc499265c7784d1b`. Local checks verified both base images, including the indexes, manifests, configurations and all four Python and 20 Toolbox layers.

The [required image store](../README.md#offline-image-checks) was Docker Engine 29.10.2 with `io.containerd.snapshotter.v1`. On this engine the local Toolbox image ID resolved to the pinned amd64 manifest digest. The verified configuration digest was `sha256:fa7acc25bb7e3a1021b61f613b03621a4e200a07f0689cce92fc714f84c9db28`. Engines that expose only a configuration ID fail the exact-base check and are outside this validation.

| Image | Local image ID | Verified application files |
|---|---|---:|
| Assistant | `sha256:74105c0bc3af7a189032388ace333083c5b1b69a4783a7a6ca9da9b30abbf624` | 53 |
| Migration | `sha256:dcaac3ea52a7138d4c7428c0ca6b78da6b0b5db7cf4845873da6d5193b1cdee2` | 50 |
| Application Toolbox | `sha256:0aba751aa24f2b73bf149a824d9a5cf217383f5eabe76c6a87bda20a8d8a3092` | 1 |
| Dispatch Toolbox | `sha256:a67522ec4841c20f2266ea4ef93607efbf1cf445eca4a64d58340f650a209bc5` | 1 |

All four passed byte comparisons, startup configuration and credential exclusions. The two Toolboxes run as `nonroot` with separate manifests. The Python images passed dependency checks and imports. All 123 runtime and 28 migration package selections matched the staged inventories. The packaged 38-migration manifest matched the checkout digest `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`. Local image IDs cannot authorize promotion. That requires protected build provenance.

## Dependencies and cleanup

With networking blocked, pip-audit 2.9.0 replayed saved PyPI records for 160 installed Windows packages and 130 distinct Linux releases including the base installer. No findings or skipped packages were reported. All 160 Windows and 129 Linux wheels matched the published hashes in those records. The advisory snapshot covers Python packages as of 23 December 2026. It excludes later advisories, operating system and Go components.

Verify the archives below against their SHA-256 values before use. Both ZIPs and the Python base are retained outside Git. The Linux ZIP includes the Toolbox index, its platform image, the wheels and the reviewed hash list. Follow the [offline image instructions](../README.md#offline-image-checks) to restore the local bases when needed.

| Bundle | SHA-256 |
|---|---|
| `python-offline-windows-x64-315.zip` | `a76315a7b0b44063236dfb54cfcba06ec769f4bd78b22df4cd9a2b3f55304639` |
| `python-offline-linux-amd64-315.zip` | `bd19e3835710076efcacfa04cc5ce8ee067115f8a6865bb9f0ff68cac4d6db9e` |
| `python-base-315-linux-amd64.tar` | `e1f6cd39ef54f93f3c0fedfc00fa70d243afe170d7fd0e00b7030c21a361fe1c` |

The runners verified removal of test roles, disposable databases, test PostgreSQL processes, browser profiles, inspection containers, temporary images, build aliases, extracted inputs and virtual environments. The reusable input archives remain outside the repository. Use the [operator checklist](OPERATOR_CHECKLIST.md) before considering any live action.
