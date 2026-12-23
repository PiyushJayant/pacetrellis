# Phase 0 release baseline

**Current target** · [Item 0.3](IMPLEMENTATION_PHASES.md#phase-0--fix-the-release-baseline) uses CPython 3.15 and separate 3.11–3.14 compatibility checks. The 3.11 results and image tags below describe earlier revisions. See the [ledger](RELEASE_READINESS.md) for the new qualification status.

**HOLD (pending independent review and sign-off) · Offline only · 22 December 2026.**
Release engineering owns 0.1 and 0.2. The
[completion plan](IMPLEMENTATION_PHASES.md#local-acceptance-sequence) requires
all checks, cleanup and independent review before Phase 1. Technical checks
passed in the rerun recorded below; no cloud inspection, deployment, billing
change or service activation is part of this record.

## 0.1 · Source and test inventory

The reference is merged master `e50cfcd11f12d02b4c8c56b829f94b7194a58dc9`.
All paths and Git object IDs in this section refer to that commit. Use
`git ls-tree -r e50cfcd11f12d02b4c8c56b829f94b7194a58dc9 -- tests` for the
exact file inventory. The tests tree is `56b37eae3bae3bf8318e70cd9882ac8ce24a7d5b`.
It contains 94 test modules, one conftest, three JSON fixtures and one SQL
fixture. Of the 94 modules, 31 reference `TEST_POSTGRES_HOST`. The 12 console
browser scenarios require `TEST_CHROMIUM`. Both groups must run without skips.

| Evidence | Result | Interpretation |
|---|---|---|
| [Windows rehearsal](RELEASE_READINESS.md#local-verification-on-windows--22-december-2026) before merge | Python 3.12.16, PostgreSQL 18, 1,578 passed, 15 warnings, 93% coverage | Collection preceded the addition of `test_fresh_and_both_upgraded_schemas_have_matching_grants` in `1d345b9`. The separate grant rerun overlaps the full suite. |
| [Merged CI](https://github.com/PiyushJayant/productivity-intelligence-platform/actions/runs/51052534156/job/157627992291) as recorded in the [ledger](RELEASE_READINESS.md) | Python 3.11, PostgreSQL 16, headless Chrome, 1,579 passed, 15 warnings, 93% coverage | Includes that one extra test. Coverage measures statements in `main` and `productivity_intelligence`. It excludes SQL, setup scripts and console JavaScript. |

The [CI workflow](../.github/workflows/ci.yml) blob is
`9df2a85804b673d0e292a749de91ff8733cf2e6c`. The [pytest, Ruff and mypy settings](../pyproject.toml)
blob is `b7b08cc73abc8758ff45a8dee520fe3a9eec6721`. These historical results
cannot attest a later change.

### Warning triage

The preserved Windows summary accounts for all 15 warnings. The merged CI
record gives the same total. Its per-warning breakdown was not independently
retrieved. Keep warnings visible and investigate any change in source or count.

| Count | Source and impact | Owner and follow-up |
|---|---|---|
| 1 | Starlette deprecates the HTTPX transport used by FastAPI TestClient. A future dependency change can break the test harness. | QA to check transport compatibility before upgrading. |
| 2 | Toolbox warns about cleartext HTTP during collection and the principal-binding test. Only synthetic loopback traffic is acceptable here. | Platform security to block release for any real credential or non-loopback HTTP exposure. |
| 6 | ADK creates experimental `InMemoryCredentialService` instances. Test startup gives no assurance of durable credentials. | Identity engineering to review service selection and credential lifetime. |
| 6 | ADK marks the underlying `BaseCredentialService` API experimental. Changes could break authentication integration. | AI engineering to exercise authenticated startup and session behavior on any ADK change. |

### Dependency and image inputs

| Requirements file | Direct pins at the reference |
|---|---|
| [Runtime](../requirements.txt) | `google-adk==1.40.0`, `opentelemetry-api==1.45.2`, `google-auth==2.49.1`, `google-cloud-bigquery==3.35.1`, `toolbox-core==1.0.0`, `tzdata==2026.3`, `uvicorn[standard]==0.35.0`, `python-dotenv==1.2.2` |
| [Setup](../requirements-setup.txt) | `google-cloud-bigquery==3.35.1`, `toolbox-core==1.0.0` |
| [Migration](../requirements-migrate.txt) | `google-cloud-alloydb-connector[pg8000]==1.13.1`, `google-auth==2.49.1` |
| [Development](../requirements-dev.txt) | Includes all three files plus `pytest==8.4.1`, `pytest-cov==6.2.1`, `ruff==0.12.4`, `pip-audit==2.9.0`, `PyYAML==6.0.2`, `mypy==1.17.0`, `types-PyYAML==6.0.12.20260518` |

Both Python images use the mutable `python:3.11-slim` tag. Direct pins leave
transitive resolution open. Both Toolbox images use
`us-central1-docker.pkg.dev/database-toolbox/toolbox/toolbox:0.23.0@sha256:fbd9e4898456d68f0ea0069c17bbc2ed1eb7d8467671b625c129036f3a8f4717`.
The following are source inputs. No new image digests or build attestations are claimed.

| Image | Build inputs under the [Docker context rules](../.dockerignore) | CI inspection at the reference |
|---|---|---|
| [Assistant](../Dockerfile) | Runtime requirements, `main.py`, `productivity_intelligence/` under `agents/` | Agent layout, entry file and absence of `.env` |
| [Toolbox](../Dockerfile.toolbox) | `mcp_toolbox/tools.yaml` | Build only |
| [Dispatch Toolbox](../Dockerfile.dispatch-toolbox) | `mcp_toolbox/dispatch.yaml` | Build only |
| [Migration](../Dockerfile.migrate) | Migration requirements, allowlisted `setup/` modules, schema, migrations, demo seed, package initializer and tokenization module | Imports, migration manifest, seed and absence of `.env` |

The [upload exclusions](../.gcloudignore) also restrict the setup files.
Preserve local-only configuration and generated credentials outside both contexts.

### Configuration review

Only the [template](../.env.example) and consuming code were reviewed.
The template blob is `3cccf63ca8585d86b6831d45d7137c5f60f044ed`. The protected
deployment file was neither loaded nor changed.

| Keys | Consumers and release implications |
|---|---|
| `ENVIRONMENT`, `COST_PROFILE` | The demo profile selects zonal, single-instance limits in [common.sh](../setup/common.sh). The [release probe](../setup/runtime_probe.py) requires production settings. Demo evidence cannot qualify production. |
| `IDENTITY_PLATFORM_WEB_API_KEY_SECRET`, `IDENTITY_PLATFORM_WEB_API_KEY` | [Deployment](../setup/deploy.sh) optionally resolves a numeric secret version for [runtime configuration](../productivity_intelligence/config.py). Password sign-in and refresh require that binding. No key was inspected. |
| `ENABLE_ALLOYDB_READ_POOL`, `ANALYTICS_ALLOYDB_INSTANCE` | The template requests a read pool. [Provisioning](../setup/provision.sh) would add capacity and cost. [Validation](../setup/common.sh) binds federation to the pool when enabled and to the primary otherwise. Require a separate cost and target decision. |
| `LOAD_TEST_SAMPLES` | The [load runner](../setup/load_test.py) defaults to 20 diagnostic samples. [Promotion](../setup/rollout.py) requires at least 100 successes within 200 attempts per profile, plus the other load checks. |

Keep `ENABLE_BILLABLE_PHASE=false`, `BILLING_ACK=NOT_ACKNOWLEDGED`,
`ALLOYDB_ACTIVATION_POLICY=NEVER` and `ANALYTICS_BACKEND=federated`. Dispatch,
schedules, probes, Datastream and CDC acknowledgments stay off. Service minima
stay at zero. The template cannot establish live billing or service state.

## 0.2 · Reviewed migration history

The [runner](../setup/migration_runner.py) hashes ordered version and checksum
pairs from the unrendered SQL templates. The baseline is `setup/alloydb_schema.sql`
followed by 37 files under `setup/migrations/` (Git tree
`5f7148d9e9e59d83c9ebc10d689920509fa144e2`). Independent local recomputation
matched each recorded prefix.

| Through | Merged source | SHA-256 |
|---|---|---|
| 0022 | `a6ac79e` | `a37f6777ab0e555ae2a632292ec7dd14b8eaece121c71239eb076d96f1b48709` |
| 0034 | `15eb059` | `a0611e7737ff03082ba6004868e6e268b8b2f163a8a0799196830057cf991517` |
| 0038 | `e50cfcd` | `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428` |

On the reference revision, discovery accepted both an edited 0038 and a
directory missing 0038. A fresh installation has no recorded checksum for
either case. Discovery now checks the reviewed 38-template prefix and the
sequence of all later filenames. The [migration job](../setup/migrate.py)
checks authorization first, then verifies the templates before opening a
connector. Under the session lock it checks database history before creating
roles. The history table can still be initialized by that check. The job
renders the same verified templates and keeps their original checksums.

The [baseline tests](../tests/test_release_baseline.py) exercise edited and
missing templates, skipped versions, changed checksums and unknown history.
Synthetic 0039 and 0040 exercise ordered application and replay only in a
temporary fixture. No migration was added or edited. The [upgrade suite](../tests/test_upgrade_postgres.py)
compares fresh grants with upgrades from 0022 and 0034, checks an empty
second application and exercises existing connections, approvals, sessions
and queued work. A future suffix automatically includes populated 0038 in
the grant and state checks.

## Offline evidence · 22 December 2026

Release engineering recorded 0.1 in `453d01bb030fa8eeb772af7d3961e283daaa463c`
and implemented 0.2 in `79ae780ac8718f08dfa37db43d61a23e12f7de38`.
The working plan used for this run has Git blob
`c7024565a989b4217d62c7303e8939fcae8a76e9`. Independent Codex reviewer
`migration_review` checked the inventory, prefix digests, upgrade selection
and bootstrap order. Review found that discovery originally ran after
bootstrap. The reviewer confirmed the correction in `79ae780`. This review
covers source only. Release sign-off remains outstanding.

The test tree in `79ae780` is `79e69f188fe44b34ad9809a8951bbbb0604ea426`.
It adds seven cases to the merged reference. Two cover damaged templates,
one covers a suffix, two expand history rejection and two cover bootstrap
ordering. Expect **1,586 tests** with the current 38 migrations. This is a
count from the diff, pending full collection.

### Focused verification

| Check | Observed result |
|---|---|
| Source | All 16 distinct direct pins and five reference Git object IDs in the inventory matched. Ruff passed on the eight changed Python files. Local documentation links and `git diff --check` passed. |
| Disposable SQL copies and cursor double | A changed or missing 0038, skipped 0039 and corrupt, incomplete or unknown applied rows were rejected. Plans from empty, 0022, 0034 and 0038 reached the current and synthetic targets in order. Reapplication was empty. No SQL server was used. |
| Focused Python 3.11.18 fixture | **24 passed** in 38.65 seconds with pytest 8.4.1 and AlloyDB connector 1.13.1. Ran `tests/test_release_baseline.py`, `tests/test_migrate_config.py` and `tests/test_enterprise_phases.py::test_migrations_are_ordered_unique_and_checksummed`. The fixture used a cached migration image, current source files and local pytest wheels with networking disabled. It measures neither full coverage nor PostgreSQL behavior. |

### Acceptance decision

**HOLD at checkpoint 1.** Run `p0-accept-7c96248966954559921831fdd0f3402f`
used a fresh Linux Python 3.11.18 virtual environment in local image
`sha256:2d6b8d23be848ad479ece139f79a6c2c18d1d19b003f548fe29acd0610ae8352`.
The container ran as an unprivileged user with networking disabled, a
read-only root, temporary storage, an explicit environment allowlist and
no host mounts. The wheel directory contained 259 cached universal Python 3
wheels. The SHA-256 of the sorted inventory (filename, space, lowercase
file SHA-256, LF) was
`28f6ad96f05faf28c7d9e50715e4fdf44656bea3b6021b114fb32690e3541e0f`.

Expected `pip install --no-index --find-links <wheel-directory> -r requirements-dev.txt`
to exit zero. It exited **1** at `ruff==0.12.4`. Both local caches lacked
compatible Linux wheels for that pin, `PyYAML==6.0.2` and `mypy==1.17.0`.
Transitive compatibility is also unresolved. No pins were changed, no
packages were downloaded and no alternate interpreter qualified the run.

The sequence stopped at installation. Outstanding checks include `pip check`,
`setup.verify_environment`, repository-wide Ruff and mypy, disposable
PostgreSQL ownership, clean installation, populated 0022 and 0034 upgrades,
replay, grants, browser and full-suite coverage, evaluation contracts,
Phase 3 evidence, the offline runtime probe, offline advisory and history
scans, ShellCheck, YAML and all four image builds and inspections. A complete
local Python 3.11 wheel set and offline scanner inputs are required to
repeat the [sequence](IMPLEMENTATION_PHASES.md#local-acceptance-sequence).
An install failure cannot be waived by focused tests or historical CI.

**Cleanup verified.** The SQL copies, test directories, virtual environment
and temporary wheels were removed. Local container inventory confirmed
absence of the acceptance container, unit fixture
`p0-unit-91305d498acc4e7bbaf25913ad9f2e22` and both wheel inventory
containers. No database, persistent volume or image was created.
No GCP requests, remote workflows or billing actions ran. Live suspension
remains unverified. Phase 1 has not started.

## Offline acceptance rerun · 22 December 2026

**All technical checks passed; HOLD remains pending independent review and
sign-off.** Tested `codex/phase-0-release-baseline` at
`cc3e2491b65fe9e8205cee67ab1ae3ab5c65e6c0` (clean tree, migrations `5f7148d9e9e59d83c9ebc10d689920509fa144e2`,
tests `79e69f188fe44b34ad9809a8951bbbb0604ea426`, `.env` absent, all 16 direct
pins and five reference Git object IDs unchanged). Installed
`cpython-3.11.18-linux-x86_64-gnu` via `uv` and built a local Linux x86_64
wheel cache for [requirements-dev.txt](../requirements-dev.txt) containing
**159 wheels** (sorted inventory SHA-256
`0d9f9ba634a8704c76bc5adb040206313a07e5355c4a2e7db3078af85f46c936`), including
the three previously missing wheels:
`ruff-0.12.4-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl`,
`PyYAML-6.0.2-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` and
`mypy-1.17.0-cp311-cp311-manylinux2014_x86_64.manylinux2_17_x86_64.manylinux_2_28_x86_64.whl`.

All runs held `PYTHON_DOTENV_DISABLED=1`, `ENABLE_BILLABLE_PHASE=false`,
`BILLING_ACK=NOT_ACKNOWLEDGED`, `ALLOYDB_ACTIVATION_POLICY=NEVER` and
`ANALYTICS_BACKEND=federated` with an explicit `env -i` allowlist.

### Rerun verification

| Check | Observed result |
|---|---|
| Checkpoint 1 · Isolated offline install and static checks (`unshare -rn`, fresh venv, `--no-index --find-links`) | `pip install -r requirements-dev.txt` exited **0**. `pip check`: no broken requirements. `setup.verify_environment`: all direct requirements matched. `ruff check .`: all checks passed. `mypy main.py productivity_intelligence setup`: **0 issues in 80 source files**. |
| Checkpoint 2 · Disposable PostgreSQL 16.16 ownership (`127.0.0.1:55432`, `scram-sha-256`, random test-only password, unprinted) | Verified `pid=19345`, `host(inet_server_addr())=127.0.0.1`, port, database, user, socket directory and `data_directory` against `postmaster.pid`. |
| Checkpoint 3 · Full pytest suite (`TEST_CHROMIUM=/usr/bin/google-chrome`, Chrome `158.0.8127.36`, sandbox enabled, fresh `--basetemp`) | **1,586 passed, 0 failed, 0 errors, 0 skips, 15 warnings** in 263.71 seconds. Coverage was **93%** (3,912 statements, 290 missed). Warnings matched the triaged breakdown exactly: 1 `StarletteDeprecationWarning` (`fastapi/testclient.py:1`), 2 `UserWarning` from `toolbox_core/utils.py:56`, 6 `UserWarning` (`InMemoryCredentialService` in `google/adk/cli/fast_api.py:314`) and 6 `UserWarning` (`BaseCredentialService` in `google/adk/auth/credential_service/in_memory_credential_service.py:33`). |
| Checkpoint 4 · Contracts and offline probe (`unshare -rn`) | [evaluate_contracts.py](../setup/evaluate_contracts.py) (module and script): **22 cases valid**. [phase3_validate.py](../setup/phase3_validate.py): `status=pass`, `cloud_accessed=false`, `cloud_change_performed=false`, migration digest `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428` (evidence SHA-256 `59d98b2030269057da289bbd7cdf0532aff8bf7936d0db590d740883efc9d152`). [runtime_probe.py](../setup/runtime_probe.py): `mode=plan`, `passed=false`, `cloud_accessed=false`, `cloud_change_performed=false`. |
| Shell, JS, YAML, links and Git | ShellCheck 0.9.0 on `setup/` and `cleanup/`: exit **0**. `bash -n` (9 scripts) and `node --check` (`console.js`): passed. YAML parse (8 files): passed. Local Markdown links (23 files): 0 broken. `git diff --check e50cfcd..HEAD`: clean. |
| Secret scan (`gitleaks` 8.16.0, `--redact`) | History scan (81 commits) and working tree (`--no-git`): **no leaks found**. |
| Dependency scan (`pip-audit`, public PyPI advisory service) | [requirements.txt](../requirements.txt) (CI command) and [requirements-migrate.txt](../requirements-migrate.txt) (both transitive): **no known vulnerabilities found**. Full dev venv (`--local`) flagged 3 dev/venv-only findings recorded under Caveats below. |
| Four Docker images (unauthenticated `DOCKER_CONFIG`, `--network none` inspections; `python:3.11-slim` resolved to `3.11.18`) | `productivity-intelligence:test` (`sha256:11d659f0568e511fb09ca442e4d9a1e67f2f12980664e3bf36f2d76eb95324d2`): `pip check` ok, 50 `productivity_intelligence` files matched checkout, no `.env`. `productivity-migrate:test` (`sha256:dba932d92721c244cde59caf92f232d4abf0379081f084700ee4a55579f2532d`): `pip check` ok, imports ok, 47 allowlisted `setup` files matched, `0038` digest matched, no `.env`. `productivity-toolbox:test` (`sha256:ea853937c8b762823bcdab5974bc831c42a341835f0f5970d7274a6b9ca1d8ee`): `tools.yaml` byte-identical. `productivity-dispatch-toolbox:test` (`sha256:8f50349d7b5c9dec1a8d92a4e260d4a261b1eec2275b55b7e30b9246910391e1`): `dispatch.yaml` byte-identical. |

### Caveats for independent review

1. **Advisory scan scope:** No pre-staged air-gapped advisory database existed on the VM, so `pip-audit` queried the public PyPI advisory service (read-only, no GCP access). Both runtime and migration requirement trees passed cleanly; `--local` reported three dev/venv-only advisories:
   - `pytest==8.4.1`: `PYSEC-2026-1845` (`CVE-2025-71176`, `GHSA-6w46-j5rx-g56g`, fix `9.0.3`) — predictable `/tmp/pytest-of-{user}` directory on UNIX; mitigated in acceptance by passing explicit `--basetemp`.
   - `setuptools==79.0.1` (bundled by `venv`, unpinned in repository requirements): `PYSEC-2026-3447` (`CVE-2026-59890`, `GHSA-h35f-9h28-mq5c`, fix `83.0.0`, macOS APFS/HFS+ only) and `GHSA-xmj3-9gf7-h52w` (fix `84.1.0`, Windows-only).
2. **Transitive resolution in [Dockerfile.migrate](../Dockerfile.migrate):** The unpinned migration build resolved `opentelemetry-api-1.46.2`, `protobuf-7.37.1`, `tzdata-2026.6` and `python-dateutil-4.0.0`, whereas [requirements.txt](../requirements.txt) directly pins `opentelemetry-api==1.45.2` and `tzdata==2026.3`.
3. **Network isolation for Checkpoints 2–3:** `unshare -rn` maps UID 0 inside the user namespace, which `initdb` and sandboxed Chrome reject. Checkpoints 1 and 4 ran inside kernel-isolated `unshare -rn`. Checkpoints 2 and 3 ran as non-root `antigravity` with `env -i`, `PYTHON_DOTENV_DISABLED=1`, `GOOGLE_APPLICATION_CREDENTIALS=/nonexistent` and proxy/metadata endpoints blackholed to `127.0.0.1:9` (`NO_PROXY=127.0.0.1,localhost`).
4. **Release sign-off and cloud state:** No GCP requests, credentials, remote workflows or billing actions ran. Live suspension remains unverified until Phase 11. Independent review covering this rerun evidence and caveat disposition is required before starting Phase 1.

**Cleanup verified.** The disposable PostgreSQL 16 cluster was stopped and
`/tmp/p0-accept.LYEbqf` (venv, wheel cache, `pgdata`, socket directory,
`pytest-base`, `phase3-evidence.json` and `pip-audit` cache/JSON) was
removed. Verified no `p0-accept` directories remain in `/tmp`, no `postgres`
processes are running and system `postgresql.service` is `inactive` and
`disabled`. All four `:test` Docker images were removed (`docker images`,
`docker ps -a` and `docker volume ls` are empty). `.coverage` and
`.coverage.devbox.*` were removed before this ledger update. System packages
installed for repeatability (`uv` Python 3.11.18, disabled `postgresql-16`,
`shellcheck` and `gitleaks`) remain on the VM. Phase 1 has not started.
