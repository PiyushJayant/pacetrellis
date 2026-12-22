# Phase 0 release baseline

**HOLD · Offline only · 22 December 2026.** Release engineering owns 0.1 and 0.2.
The [completion plan](IMPLEMENTATION_PHASES.md#local-acceptance-sequence) requires
all checks, cleanup and independent review before Phase 1. No cloud inspection,
deployment, billing change or service activation is part of this record.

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
