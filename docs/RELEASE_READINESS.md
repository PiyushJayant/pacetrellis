# Release readiness

**Phase 10 is on hold for independent review.** The required automated offline checks passed on the candidate below. Release engineering owns the evidence. The domain reviewers in the [implementation plan](IMPLEMENTATION_PHASES.md), the DBA, SRE and an independent change approver still need to sign the exact candidate, scope, action list and cleanup plan. No offline qualification or live approval has been issued.

**Phase 11 is locked.** Keep all GCP services suspended and billing disabled. No GCP access, hosted workflow, deployment or billing change occurred during validation. Live service and billing state remain unverified. The [operator checklist](OPERATOR_CHECKLIST.md) requires separate authority for each live operation.

## Offline candidate

Checked on 23 December 2026 UTC. The candidate is the clean commit `46f962024736c424d3bc2c5ead888b239b1e0d80`, Git tree `2efa04c2a6327347b3ba749c0fda41cf92415d6d`. This evidence page is the only change outside that tested snapshot. It records [baseline items 0.1–0.4](IMPLEMENTATION_PHASES.md#baseline-inventory) and [release items 10.1–10.4](PHASE_10_RELEASE_SHUTDOWN.md#offline-acceptance).

| Input | SHA-256 |
|---|---|
| 291 checkout files | `ca134703f7ab0c85605e9a164f02c0dfe94ba54d0f9b732fea908b92939f1b41` |
| 101 test modules | `4ec8d9989b8f156b977022179cb29db9a0ca289a0562943ddc61a24e7b88262b` |
| Four requirements files | `0da01b30ccac8b11537963947d9fc02c6d835065fbe0460c346c89d406c5db31` |
| `.env.example` and `pyproject.toml` | `6acc5c3fd58ca999db7bd32f836c24b5c8a25acc69e65d4e31a75fbf68230c61` |
| Four Dockerfiles and `.dockerignore` | `87b475d0b600f783077268bf1d1508f298851772e997ac1ddc0d7386cbbe9f8a` |
| [CI definition](../.github/workflows/ci.yml) | `8f7cd5ffc0fc69a93f24a83e5e89724dc5e2370f5a97290237381e8074c0c0bd` |

For each row, hash the sorted repository-relative filenames using UTF-8 and forward slashes. After each name append one NUL byte and the binary SHA-256 of that file. Use the tested checkout's exact bytes. No deployment configuration or credentials belong in this inventory.

## Regression results

Each Windows x64 run used a fresh environment, hash-locked wheels without index access, the [complete suite guard](../setup/ci_pytest.py), a private loopback PostgreSQL 18 instance and a sandboxed Chromium headless browser. The runner checked process and database ownership and all five connection settings. All final runs passed **2,029 tests and five subtests each**, with zero failures, skips or deselections. Statement coverage was 93% for `main` and `productivity_intelligence`.

| CPython | Role | Packages audited | Warnings | Seconds | Disposable fixture |
|---|---|---:|---:|---:|---|
| 3.15.3 | Release | 160 | 115 | 1,021.66 | `pip-dev-app-5a97n0e3` |
| 3.14.11 | Compatibility | 160 | 115 | 788.79 | `pip-dev-app-e2zcgqyt` |
| 3.13.14 | Compatibility | 161 | 21 | 697.95 | `pip-dev-app-aioia7hc` |
| 3.12.16 | Compatibility | 160 | 21 | 533.96 | `pip-dev-app-7xq0joer` |
| 3.11.9 | Compatibility | 161 | 21 | 521.35 | `pip-dev-app-u7ipt9_7` |

Run Docker builds separately from the regression suites on disk-constrained hosts. Four subprocess checks on 3.13 timed out during a concurrent image build. The complete isolated run passed without changing assertions, timeouts or inputs. Cleanup was verified for both attempts.

- Each interpreter compiled 191 Python files with warnings treated as errors and passed the six standalone baseline tests. The default release guard rejected 3.13. Installed inventories, direct pins, `pip check`, Ruff, mypy across 88 source files, 22 deterministic evaluation cases and the Phase 3 contract passed on every version.
- QA tracks the Starlette test transport deprecation. Platform security limits HTTP Toolbox doubles to isolated tests. Identity and AI engineering review ADK's experimental in-memory credential service. The extra warnings on 3.14 and 3.15 concern deprecated typing and asyncio APIs in the Gen AI and Toolbox SDKs. Recheck these categories and authenticated session coverage on dependency changes.
- All nine shell scripts passed Bash syntax checks and ShellCheck. Console JavaScript syntax, eight YAML files, Markdown links and Git whitespace checks passed. Gitleaks found no leaks in the checkout or reachable Git history.
- The database tests covered clean installation, populated upgrades from 0022 and 0034, checksum drift, grants and replay through 0038. Local PostgreSQL uses substitutes for provider vector and embedding functions. Hosted CI uses PostgreSQL 16. Neither managed extensions nor the hosted runner were exercised.
- Synthetic release, stage, rollback, suspension and teardown cases passed, including denials and injected failures. Runtime and staging plans returned `passed=false`, no cloud access and no changes. Staging remained ineligible for promotion. The local contracts kept dispatch disabled and the queue and scheduler paused. The [identity grants](IDENTITY.md) for account lookup and claim writing require a separate least-privilege review. Provisioning does not supply them.

## Docker results

The [offline builder](../setup/offline_images.py) used Linux amd64 Docker with local base aliases, no pulls, network-disabled build steps and verified wheels mounted only for installation. The Python 3.15.3 base was `sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a`. Both Toolbox Dockerfiles pin index `sha256:fbd9e4898456d68f0ea0069c17bbc2ed1eb7d8467671b625c129036f3a8f4717`. The matching local amd64 manifest was `sha256:c679cd6728c8f39d49a73b171ee3c6c59914f37b35dd46a1fc499265c7784d1b`. The index, manifest, configuration and all 20 layers were verified locally.

| Image | Local image ID | Verified application files |
|---|---|---:|
| Assistant | `sha256:c50315ad9c1f94455b2ee57b48414939aaa58bfade64041c41d11c43cc0da691` | 53 |
| Migration | `sha256:df8c5f564e25d3f861ef834b3c369848e17f3e9b95806f667e6a647e4585ea4a` | 50 |
| Application Toolbox | `sha256:35add4be38703fabba782ab051a0cf56fecc84b2eac6c2dda64749d086fa4451` | 1 |
| Dispatch Toolbox | `sha256:26bd557d686bb9556769f446cc2f3c5527dd338eebb10b8220b8f327c543986c` | 1 |

All four passed byte comparisons, startup configuration and credential exclusions. The two Toolboxes run as `nonroot` with separate manifests. The Python images passed dependency checks and imports. All 123 runtime and 28 migration package selections matched the staged inventories. The packaged 38-migration manifest matched the checkout digest `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`. Local image IDs cannot authorize promotion. That requires protected build provenance.

## Dependencies and cleanup

Only Docker Hub and PyPI supplied public staging inputs. The offline audit replayed saved PyPI responses for 802 installed Windows distributions across 176 distinct releases. There were zero reported findings or skipped packages. The 129 Linux wheels also matched published hashes and had no active advisories in their saved records. These results cover the 23 December 2026 Python package snapshot. They do not assess operating system or Go components, or later advisories.

Verify the external ZIP files before use. The Linux archive includes the original Toolbox index, its platform image, the wheels and the reviewed hash list. The Python base remains in the local Docker cache.

| Bundle | SHA-256 |
|---|---|
| `python-offline-windows-x64-79fdc83.zip` | `23a2e5f9e58e8c3abcdfe1a6fa4ec1d26f4e712ac3a033fe5985bf9b7fb54aac` |
| `python-offline-linux-amd64-315.zip` | `bd19e3835710076efcacfa04cc5ce8ee067115f8a6865bb9f0ff68cac4d6db9e` |

The runners verified removal of test roles, disposable databases, test PostgreSQL processes, browser profiles, inspection containers, temporary images, build aliases, extracted inputs and virtual environments. Keep independent review open until the [release conditions](IMPLEMENTATION_PHASES.md#phase-10--release-rollback-and-shutdown-rehearsal) are signed.
