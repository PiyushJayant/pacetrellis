# Implementation plan and release acceptance

Phases 0–10 cover the [offline work](#acceptance-by-capability) for one
clean candidate on stable CPython 3.15. Phase 11 covers live and billable
operations. See [release readiness](RELEASE_READINESS.md) for the current decision.

Use only synthetic data, disposable fixtures, local images and simulated
provider responses during offline acceptance. Keep protected deployment
settings, credentials, network access and hosted workflows out of the run.

## Scope and configuration

Review the [application contracts](ARCHITECTURE.md), local demo and
analytics-only modes. Keep the feature freeze in effect. Limit candidate
changes to verified corrections, tests, operating instructions and release
controls. Check the [configuration template](../.env.example) and its
consumers. Never source a deployment file during acceptance.

| Setting | Check |
|---|---|
| `ENABLE_BILLABLE_OPERATIONS=false`, `BILLING_ACK=NOT_ACKNOWLEDGED`, `ALLOYDB_ACTIVATION_POLICY=NEVER` | Keep billing disabled and service minima at zero. Disable schedules, dispatch, uptime checks and live exporters. Never resume a service to inspect it. |
| `ENVIRONMENT`, `COST_PROFILE` | The template uses demo. Check [profile limits](../setup/common.sh) and [probe requirements](MONITORING_AND_LOAD_VALIDATION.md#candidate-probes) for staging and production independently. |
| `IDENTITY_PLATFORM_WEB_API_KEY_SECRET` | Full staging and production deployments require a pinned Secret Manager version. Check [deployment binding](../setup/deploy.sh), [runtime consumption](../pacetrellis/config.py) and registration controls. |
| `ANALYTICS_BACKEND=federated`, `ENABLE_DATASTREAM=false` | Leave CDC acknowledgments off. When read isolation is enabled, bind `ANALYTICS_ALLOYDB_INSTANCE` to the read pool. Otherwise use the primary. Review read-pool cost before provisioning. |
| `LOAD_TEST_SAMPLES` | The default is diagnostic. Apply the [promotion criteria](MONITORING_AND_LOAD_VALIDATION.md#load-profiles-and-cleanup) to qualifying reports. |
| `ANALYTICS_RETRY_BASE_SECONDS`, `ANALYTICS_RETRY_MAX_SECONDS` | Preflight and runtime require finite delays with `0 <= base <= max`. Zero disables the corresponding delay. |

## Local acceptance sequence

Run from the repository root. Check every exit status and complete cleanup
even if a prerequisite is missing. Stop dependent checks after any failure.
Independent offline diagnostics can continue.

1. **Isolate the candidate.** Require a clean tree, an explicit environment
   allowlist, denied egress, no credentials or home-directory mounts and
   `PYTHON_DOTENV_DISABLED=1`. Apply the settings above. Verify staged
   wheels for the operating system, architecture and interpreter.
2. **Verify the toolchain.** Create a fresh virtual environment with the
   selected interpreter. Before installation run `python -I -B -W error setup/check_python.py`.
   Use `python -m pip install --no-index --find-links <local-wheel-directory> --only-binary=:all: -r requirements-dev.txt`.
   Run `python -m pip check`, `python -m setup.verify_environment`,
   `python -m ruff check .` and `python -m mypy main.py pacetrellis setup`.
   The interpreter check compiles the Python sources with warnings treated as errors.
3. **Prepare a disposable database.** Match all five `TEST_POSTGRES_*`
   settings to the run-owned PostgreSQL instance without printing values.
   Require loopback, a verified process or container, a unique directory and
   no tunnel. The [SQL fixtures](../tests/test_release_postgres.py) create
   databases and fixed role names. Reject shared instances, missing settings
   and concurrent suites. Identify substitutes for managed vector and
   embedding operations. Use `python -m pytest --collect-only --no-cov -m postgres`
   to list every database case, including those inside mixed modules. Dedicated
   suites end in `_postgres.py`. Keep CI and complete runs unfiltered.
4. **Run every test.** Point `TEST_CHROMIUM` to a sandboxed browser. Run
   `python -m pytest -ra --basetemp <fresh-child> -p setup.ci_pytest`.
   Use a nonexistent child of a unique temporary directory because pytest
   can delete the supplied path. The [suite guard](../setup/ci_pytest.py)
   requires all modules, including browser and SQL, with complete setup,
   call and teardown results. Review skips, deselection, warnings, failures
   and coverage. Pytest measures `main` and `pacetrellis`.
   Check scripts, SQL and JavaScript separately.
5. **Check contracts and dependencies.** Run `python -m setup.evaluate_contracts`,
   `python -m setup.offline_release_checks`, `python -m setup.candidate_probe`
   and `python -m setup.staging_probe` without execution flags. Check that the
   evidence covers the load command and both probes. Require `passed=false`,
   `cloud_accessed=false` and `cloud_change_performed=false` on both plans
   and `promotion_eligible=false` on staging. Follow the
   [offline advisory checks](../SECURITY.md#dependency-and-release-controls)
   for every installed package. Reject missing, skipped or mismatched inputs.
6. **Review the repository.** Check Bash syntax and ShellCheck, Node 22
   `frontend/` checks (`npm ci`, lint, typecheck, test, high-severity runtime
   audit, deterministic build), console JavaScript syntax, Markdown links and
   YAML for builds, workflows and both Toolboxes. Scan source and reachable Git
   objects for secrets. Inspect [CI](../.github/workflows/ci.yml) as source.
   The required `test` job must validate the browser, database identity, test
   completeness, dependency graph, frontend console, image contents and Python
   imports.
7. **Inspect all four Linux images.** Follow the
   [offline image instructions](../README.md#offline-image-checks).
   Verify the independently reviewed amd64 bases, Toolbox index and Linux
   wheel hashes. Compare [payloads](../setup/image_contract.py), startup
   commands, agent layout, separate Toolbox manifests, nonroot users on both
   Toolbox images, migration files and [build](../.dockerignore) and
   [upload](../.gcloudignore) exclusions. Require `pip check` and imports in
   both Python images. Match the migration manifest to source without running
   migrations.
8. **Clean up.** Stop and remove only verified run-owned processes,
   containers, databases, roles, profiles, image aliases, test data,
   virtual environments and temporary directories. Confirm absence after
   completion, failure or interruption. Unverified cleanup blocks sign-off.

## Acceptance by capability

Check each phase in order, including both parts of Phase 4. Test permitted
behavior and denials. Only independent fixtures and checks may run in parallel.
The listed specialties define the scope of review. The [decision](#decision)
records who reviewed the evidence.

| Phase | Area and review responsibility | Required offline outcome |
|---|---|---|
| 0 | [Release baseline and schema](../setup/migration_runner.py) · release engineering and DBA | [Reviewed SQL prefixes](../tests/migration_fixtures.py) match the [pinned manifest](../setup/migration_runner.py) through `0041`. The [job](../setup/migrate.py) verifies raw templates before connecting and the applied prefix under lock before creating roles. Reject drift, missing versions and nonconsecutive additions. Compare clean installation with [populated upgrades](../tests/test_upgrade_postgres.py) from 0022, 0034, 0038, 0039 and 0040. Preserve grants, serving clients, pending approvals, sessions and queued work. Replay must reject disabled service logins or mismatched privacy grants without changing credentials. |
| 1 | [Identity](IDENTITY.md) · identity engineering and database security | Separate browser, invoker and user credentials. Verify proxy stripping, fixed audience, health fallback only on 404, registration hooks and ingress controls. Test owner, peer, viewer, other tenant, revoked user, provider outage, claim rotation, [interrupted invitation](../tests/test_invitation_postgres.py) and last-owner protection. Compare SQL and IAM with least privilege, including lookup versus claim updates. |
| 2 | [Model behavior](EVALUATION.md) and [quotas](QUOTAS.md) · AI engineering and QA | Run all labeled cases with controlled outcomes. Check routing, tool order, clarification, refusal, note evidence, embedded instructions, malformed results and interrupted streams. Require a safe final response and no forbidden effects. Verify per-turn limits, contested admission, cancellations, late settlement, duplicates, rollover and ambiguous outcomes. |
| 3 | [Workflows and private dispatch](PERSISTENT_TASKS.md) · backend engineering and SRE | Test ordered and parallel goals, manual checks, budgets, cancellation, deadlines, expired leases, duplicate delivery, crash recovery, consent and quiet hours. Rehearse [worker isolation](PERSISTENT_TASKS.md#private-dispatch) and drain with paused triggers. Require a single logical result and no duplicate notification, model call or approval authority in the worker. |
| 4A | [Privacy](PRIVACY_MAINTENANCE.md) · privacy engineering and DBA | Exercise every retention boundary, locked rows, backlog, batch replay, memory correction, erasure, revocation, privileged reconfirmation and restore reconciliation. Check dependent exports, embeddings, sessions and receipts. Prevent double counting and preserve unrelated data. |
| 4B | [Personal reporting](REPORTING.md) · data engineering and database security | Test owner scope, revocation, retained dates, time zones, query limits, retry, empty results and cohorts. Rehearse shadow deployment, credential rollover and rollback. Reject invalid [CDC evidence](REPORTING.md#cdc-review-threshold), transient spikes and empty comparisons. Simulate interrupted stream operations and uncertain ownership without provisioning anything. |
| 5 | [Cloud authorization](CLOUD_AUTHORIZATION.md) · platform security and FinOps | Use fake tools and synthetic configuration to reject missing or substituted approval, wrong project, operator, resource, budget, expiry, job, credential and configuration drift before side effects. Test separately authorized emergency actions with billing off. |
| 6 | [Sessions and write recovery](PERSISTENT_RUNTIME.md) · application backend | Verify restart, scoped artifacts, paging, expiration and concurrent updates. Simulate lost responses, changed payloads, mixed keys, partial failure, retries and revocation for single and [bulk creation](../tests/test_bulk_creates_postgres.py). Require atomic batches and one effect per valid retry. |
| 7 | [Consent and calendar](PERSISTENT_RUNTIME.md#consent-and-scheduling) · application engineering and QA | Reject chat-only consent, competing decisions and expired or changed targets, including edit-then-undo. Check time zones, gaps, folds, conflicts, partial availability and unresolved event times. Require read-only previews and a single booking on retry. |
| 8 | [Console journey](CONSOLE.md) · frontend engineering and QA | Require consistent browser, HTTP and SQL outcomes across tenant boundaries. Test focus, navigation, competing tabs, lost replies, token expiry, sign-out and interrupted streams. Simulate optimized-Python smoke failures and incomplete cleanup. Suppress false success and keep provider details private. |
| 9 | [Monitoring and load validation](MONITORING_AND_LOAD_VALIDATION.md) · SRE and data engineering | Test success, timeout and failure signals, alert selectors, active channels and [redaction](TELEMETRY.md). Rehearse independent fixture counts, both load profiles, cleanup and the five scoped reads. Reject stale evidence, incorrect projections and any staging report offered for production. |
| 10 | [Release and recovery](RELEASE_AND_RECOVERY.md) · release engineering, DBA, SRE and change approver | Rehearse private bootstrap, upgrades, shared dependencies, manifest verification, stage drift after smoke, partial traffic changes and component rollback. Simulate [suspension](../tests/test_shutdown.py) and [full teardown](../tests/test_platform_teardown.py) separately. Check cancellation, trigger ordering, unfinished work, tagged routes, actual capacity, uncertain inventory and interrupted cleanup. |

## Decision

Bind the offline review to the exact commit, tree, applicable settings,
test inventory, build inputs and dependency graph. For a file group, sort
repository-relative names with forward slashes. Feed each UTF-8 name, one
NUL byte and the binary SHA-256 of that file's exact bytes into a single
SHA-256 calculation. Exclude credentials and protected deployment settings.

Keep the owner, reviewer, review method, expected and observed results,
warning assessment, limitations, failures and cleanup in the restricted
review record. Resolve each warning. Missing evidence, required skips,
unresolved failures or unverified cleanup block acceptance.

The single-maintainer decision for domain, database, reliability and change
control applies separately to each clean candidate commit and its reviewed
inputs. A successful offline qualification can only establish
`OFFLINE-QUALIFIED / LIVE-UNVERIFIED`.

## Phase 11 entry

**Stop after Phase 10.** The [staging approval model](MAINTAINER_APPROVAL.md)
allows the sole maintainer to prepare and review an operation in separate
sessions when they hold the required authority. Keep independent approval
for production and any activity outside that model.

| Checkpoint | Acceptance evidence |
|---|---|
| Offline release controls | Test scope drift, separate decisions, risk acceptance, cost arithmetic, expiry, exclusive launch, permit consumption, repeat child verification, interruption and emergency shutdown. Verify rejection of unsupported profiles and mismatched hosted evidence. |
| Hosted CI | After separate authorization, require successful checks on the exact commit on `main`. Verify checkout, job results, secret and dependency scans and all image checks. |
| Live window | Follow the [operator checklist](OPERATOR_CHECKLIST.md#before-opening-a-window). Document the window, per-action owner and cost decisions, maximum spend, stop conditions, recovery access and closure evidence. Billing activation requires its own approval. |
| First installation | Test the [provisioning order](OPERATOR_CHECKLIST.md#first-installation-order), identity secret checks before writes and separate recovery when application services are missing. Require a verified Docker repository before submitting builds. |
| Deployment | Require a separate protected build on that commit, verified manifest and four immutable images. Validate the isolated staging boundary and approved rollback before provider changes. |

No checkpoint authorizes the next one. Never activate services to confirm readiness.
