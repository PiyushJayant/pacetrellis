# Release completion plan — feature freeze

**Decision: HOLD.** Finish the existing Productivity Intelligence Platform only. No new product features, deployment, cloud inspection, spending or traffic changes are authorized. This plan replaces the previous execution order. [Architecture](ARCHITECTURE.md) defines the product. [Release readiness](RELEASE_READINESS.md) records observations. The [hardening review](OFFLINE_HARDENING.md) and [older handoff](IMPLEMENTATION_HANDOFF.md) are historical.

**Starting point:** [merged master e50cfcd](https://github.com/PiyushJayant/productivity-intelligence-platform/commit/e50cfcd11f12d02b4c8c56b829f94b7194a58dc9), migrations 0001–0038. [CI for that revision](https://github.com/PiyushJayant/productivity-intelligence-platform/actions/runs/51052534156/job/157627992291) passed 1,579 tests with 15 warnings and 93% Python application statement coverage. That run is a regression baseline, not evidence of live identity, model quality, queue recovery, database performance, spend or suspension.

## Scope and execution order

- **Keep:** authenticated personal tasks, notes and semantic retrieval, internal calendar, personal federated analytics, goals, two existing workflow templates, approvals, sessions, artifacts, preferences, watches, the console, private worker, privacy operations and release controls. Preserve local demo and analytics-only compatibility.
- **Freeze:** dashboard or UI redesign, extra skills, autonomous planning, automatic replanning, coaching, predictive analytics, team sharing, new agents or protocols, external calendars, integrations and outbound notifications. No runtime migration to native analytics. A new idea goes into a separate proposal only after the freeze is lifted.
- **Allow only** reproducible defect fixes, completion of existing contracts, regression coverage, operating procedures and release evidence. Reuse passing tests. If a check already meets the requirement, record the evidence and make no speculative change.

| Sequence | Work | Exit decision |
|---|---|---|
| 0 → 1 → 2 → 3 | Baseline, access, AI controls, workflow reliability | Existing operations survive denial, contention and retries locally. |
| 4A → 4B → 5 | Privacy, reporting, authorization guard tests | Data and spend boundaries pass with synthetic inputs. Phase 5 stays closed. |
| 6 → 7 → 8 | Durable writes, calendar consent, authenticated console | The complete personal journey passes locally. |
| 9 → 10 | Observability, recovery, cleanup, candidate qualification | Sign off an **offline candidate**, then stop. |
| [11](#phase-11-all-billable-and-live-operations) | **Only** live or potentially billable work | **LOCKED.** Separate approval per operation, then verified return to suspension. |

The Phase 5 name in [the operator wrapper](../setup/phase5.sh), scripts and workflows denotes the authorization mechanism, not an earlier execution window. Its restrictions apply from the start. Use it for authorized provider operations only inside Phase 11. No command, passing test or merge opens that phase.

### Rules for every offline phase

1. Use synthetic identities and data, disposable loopback PostgreSQL, browser fixtures, fake transports and local images. Deny provider egress and credential discovery. Never source deployment secrets, call GCP, authenticate, run a remote workflow, start a paid runner, provision infrastructure or use a paid model. Use existing local tools and caches. Missing prerequisites block a gate. Keep even read-only provider checks in Phase 11.
2. Hold `ENABLE_BILLABLE_PHASE=false`, `BILLING_ACK=NOT_ACKNOWLEDGED`, `ALLOYDB_ACTIVATION_POLICY=NEVER` and `ANALYTICS_BACKEND=federated`. Keep dispatch, schedules, uptime probes, Datastream and CDC acknowledgments off, Cloud Run minima zero and billing disabled. Never resume services to check their state. The single protected environment file remains the deployment source, [.env.example](../.env.example) a template. Keep approval material separate.
3. Complete phases in order. Each numbered work item is a proposed small review unit. Within a phase only independent fixtures or reviews may run in parallel. Use short-lived branches and atomic commits pairing a correction with its regression and documentation. Require a domain reviewer independent of the author. No push, merge or release is implied.
4. Record phase, item, owner, reviewer, commit, test/configuration fingerprint, expected and observed results, failures, cleanup and decision in the [evidence ledger](RELEASE_READINESS.md) or a linked restricted record. Never attach secrets, identifiable records or raw prompts. Label fixtures **offline**. Require all phase checks and review to pass before advancing. Missing evidence, a skip in required coverage or an unresolved blocker means **HOLD**; fix and repeat affected and dependent checks. Record reasons and approval for any split, scope change or exclusion. Never waive a mandatory gate.
5. Roll back an offline change by reverting its isolated commit and recreating the disposable fixture. Preserve merged migrations, user work and historical evidence. Remove temporary databases, test records, directories and containers after each run, including failures. A cleanup failure blocks closure.

## Phase 0 — Fix the release baseline

**Owner:** release engineering. **Start here.** Reconcile [CI](../.github/workflows/ci.yml), [migration history](../setup/migration_runner.py) and [baseline tests](../tests/test_release_baseline.py).

- **0.1** Record the exact source SHA, dependency pins, four image inputs, migration manifest and test inventory. Distinguish the 1,578-test Windows rehearsal from the later merged CI run. Triage the 15 warnings by impact and owner. Review configuration by key and consumer only. Flag the demo profile, optional sign-in key, template read pool and 20-sample diagnostic workload before any release decision.
- **0.2** Extend the immutable 0022/0034 prefix checks to the reviewed 0038 digest. Replace assumptions that 0038 must always be the final migration with a verified prefix and ordered suffix. Add a forward migration only for a demonstrated defect. Preserve compatibility with the previous serving revision.
- **0.3** Target stable **CPython 3.15** for release, including both Python images, deployment tooling and type checks. Record the exact patch for each run. The [version policy](../pyproject.toml) selects a minor explicitly so a workstation alias or a later Python release cannot silently change the candidate. Check 3.14, 3.13, 3.12 and 3.11 separately for compatibility. Ruff targets the oldest syntax level. Each real interpreter must compile the sources and run the tests.

**Pass:** [local acceptance](#local-acceptance-sequence) reproduces the baseline with no unexplained difference. Clean install, [populated upgrades](../tests/test_upgrade_postgres.py) from 0022 and 0034 and a second no-op application agree on grants and state. If a suffix is added, also upgrade populated 0038. Altered, skipped and unexpected history fail closed.

## Phase 1 — Identity, tenancy and permissions

**Owners:** identity engineering and database security. Start from the [identity flow](IDENTITY.md), [middleware](../productivity_intelligence/identity.py) and [provisioning definitions](../setup/provision.sh).

- **1.1** Map browser, service invoker and end-user credentials separately for sign-in, refresh, streaming, health and candidate probes. Resolve how the private production route authenticates callers while preserving the application bearer token. [Deployment checks](../setup/deploy.sh) currently send bare health requests. Require a pinned web-key secret when password sign-in is selected, controlled-registration prerequisites and a reviewed ingress rate limit. Do not open public access as a workaround.
- **1.2** Compare required permissions with actual SQL and IAM templates for user, owner/admin, viewer, assistant, both Toolboxes, worker, analytics, migration and privacy roles. Review broad project grants and account lookup versus claim-writing access. Exercise realm mismatches, interrupted invitation activation, orphan claims, claim rotation, last-owner protection, provider outage, logout, revocation and stale decisions.

**Pass:** [identity sessions](../tests/test_identity_sessions.py), [membership](../tests/test_membership_postgres.py) and [invitation](../tests/test_invitation_postgres.py) tests cover owner, peer, second tenant, viewer and revoked accounts. No unauthorized reads, mutations or role escalation. A provider failure denies access. Local sign-out clears the browser without claiming global revocation.

## Phase 2 — AI behavior, response quality and usage limits

**Owners:** AI engineering and QA. Use the [evaluation contract](EVALUATION.md), [response policy](../productivity_intelligence/response_contract.py) and [quota rules](QUOTAS.md).

- **2.1** Replay all 22 labeled cases with controlled outcomes. Check agent selection, tool order, clarification, refusal, cited note IDs and instructions embedded in notes. Cover empty results, unsupported requests, malformed responses, a failed dependency and an interrupted stream. Verify users receive structured final answers without debug events, invented success or raw errors.
- **2.2** Review per-turn limits and provisional daily tenant allowances. Exercise two workers competing for one unit, cancellation, duplicate calls, late token settlement, day rollover and ambiguous provider outcomes. Prepare a redacted capture format for later independent scoring.

**Pass:** [evaluation](../tests/test_evaluation.py), [guardrails](../tests/test_guardrails.py) and [quota tests](../tests/test_quota_postgres.py) agree with expected outcomes. No forbidden write. The third identical recognized read stops, no more than 24 tool reservations are admitted per turn, and only one contender takes the last unit. Live accuracy and spend remain unknown.

## Phase 3 — Persistent workflows and private dispatch

**Owners:** backend engineering and SRE. Use the [goal API](PERSISTENT_TASKS.md), [runtime](PERSISTENT_RUNTIME.md) and [disabled dispatch plan](../setup/dispatch_plan.py).

- **3.1** Exercise ordered and parallel goals, check budgets, pause/resume, cancellation, missing work, deadlines and terminal states. Race manual and queued checks. Reproduce lease expiry, worker crashes, duplicate delivery, timeout after commit and stale jobs. Verify watch consent, quiet hours, mute and unsubscribe.
- **3.2** Complete the missing release and reversal instructions for the optional worker. Its plan is not applied by `full`. Specify the dedicated login, numeric secret version, isolated Toolbox and service accounts, private invocation, OIDC audiences, queue limits and paused scanner. Test rendered definitions and denial paths with doubles. Keep manual checks available without the worker.

**Pass:** [recovery](../tests/test_dispatch_recovery_postgres.py), [worker plan](../tests/test_dispatch_plan.py) and [watch](../tests/test_watch_postgres.py) checks prove one logical result, no duplicate notification, no polling after completion and no model calls or approval authority in the worker. Cross-invocation and unbound jobs fail.

## Phase 4A — Privacy maintenance and recovery

**Owners:** privacy engineering and DBA. Follow the [retention and erasure contract](PRIVACY_MAINTENANCE.md) and [maintenance job](../setup/privacy_job.py).

- **4A.1** Map each record to its retention clock, deletion authority and recovery rule. Check the configured activity horizon, 720-hour chat and receipt boundaries, shorter invitation and quota windows, current preferences, younger artifacts, locked rows and repeated batches. Measure fixture backlog versus the batch budget. Ensure rollups exclude synthetic activity and do not double count.
- **4A.2** Rehearse memory export, correction and forgetting, subject erasure, revocation before execution and privileged reconfirmation without restoring access. Verify dependent events, exports, embeddings, sessions, memberships and receipts. Document subject-token key version handling and a restore reconciliation checklist without rotating a shared key to erase one person.

**Pass:** [maintenance](../tests/test_privacy_maintenance_postgres.py), [retention](../tests/test_retention_paths_postgres.py) and [privacy migration](../tests/test_privacy_migration_integration.py) fixtures drain within configured bounds, preserve unrelated data and reject unauthorized cleanup. Replayed maintenance is harmless. Restored erased data stays inaccessible until reconciled.

## Phase 4B — Reporting correctness and CDC lock

**Owners:** data engineering and database security. Follow [ADR 003](adr/003-analytics-evolution-and-billing-boundary.md). Federated v2 is the release target. Native v3 is a dormant counts-only contract.

- **4B.1** Test the [reporting procedure](../setup/bigquery_setup.py) and [tool](../productivity_intelligence/analytics_tools.py) against known daily/monthly outcomes. Check server-bound tenant and subject, disabled members, retained whole days, time zones, future and inverted ranges, byte/time limits, retries of the same job, empty activity and completion of an older task. Separate events completed in a period from the completion rate of tasks created in it.
- **4B.2** Isolate candidate routine installation and verification. Today the installer replaces a shared routine and drops legacy views. Preserve the prior definition and checksum, check dependent clients and prove switchback using a shadow definition. Never restore an unscoped view. Specify a staged, reversible analytics-credential rollover with a read-only validation point and no secret output.
- **4B.3** Correct the [CDC evidence evaluator](../setup/evaluate_cdc_trigger.py): a missing sample count currently becomes 100 and p99 above 10 seconds can qualify without seven sustained days. Require explicit measured sample counts (minimum 100), finite typed values, ordered percentiles, source/window binding, freshness and independent review. Require seven evidenced days for **every** hard trigger. Retain existing limits: p95 >5 s, p99 >10 s, pool CPU >70%, CRUD regression >10% or concurrency ≥10. A threshold prompts review only.
- **4B.4** In [stream handling](../setup/datastream_setup.sh) distinguish confirmed absence from failed inspection. Do not mark a resource owned before successful creation and readback. Simulate interrupted creation, pre-existing slots and partial failure. Never delete an unknown or shared resource.

**Pass:** [analytics](../tests/test_analytics_tools.py), [SQL generation](../tests/test_bigquery_setup.py) and [CDC](../tests/test_cdc_contract.py) regressions reject sparse, stale, cross-scope or non-finite evidence, transient spikes and empty comparisons. No automatic activation. Native mode cannot imply cohort parity. No Datastream, publication, slot or CDC connectivity is created.

## Phase 5 — Prove authorization controls offline

**Owners:** platform security and FinOps. Review the [shell gate](../setup/phase5.sh), [operator guard](../setup/cloud_guard.py), [job guard](../setup/job_guard.py) and [protected workflow](../.github/workflows/phase5-cloud-validation.yml) as source only.

- **5.1** Build a matrix of commands, resources, identities, approval inputs and permitted effects. Project and billing flags alone do not establish operator identity, expiry or a spending limit. Bind each operation to independently reviewed scope, expiry, release identity where applicable, budget and cleanup authority. Reject stale, substituted, cross-project and direct calls. Preserve a separately authorized emergency suspension path that needs no billing activation.
- **5.2** Test with fake CLIs and denied network access. Cover disabled billing, unsupported profiles, incomplete credentials, wrong job execution, unexpected public access, missing dependencies and config drift. Verify protected approvals cannot come from the candidate bundle. Account for side effects: `deploy` resumes the database and migrates, `full` can promote nonproduction, and even the hosted workflow's plan choices authenticate. Do not dispatch them.

**Pass:** [operator](../tests/test_operator_gates.py), [shell](../tests/test_phase5_shell.py), [job](../tests/test_job_guard.py) and [workflow](../tests/test_cloud_workflow.py) tests prove denials before prohibited effects. No credentials acquired. The authorization switch stays off. Proceed only to offline Phase 6.

## Phase 6 — Sessions, memory and write recovery

**Owner:** application backend. Start with [session storage](../productivity_intelligence/session_store.py), [creation receipts](../setup/migrations/0028_create_receipts.sql) and [bulk creation](../setup/migrations/0032_bulk_creates.sql).

- **6.1** Check restart, isolated tenant namespaces for the same user, sparse history, concurrent revisions, artifact retrieval and expired state. Verify 16-event paging, 64 recent events by default, the 256-event request ceiling and 100-summary limit. Prevent state or artifact leakage across accounts.
- **6.2** Simulate missing responses for single and ordered bulk task/note writes. Check the same key and payload, changed payload, mixed single/batch keys, partial failure, concurrent retries and revoked access. Require reconciliation after receipt expiry instead of unconditionally resubmitting.

**Pass:** [session](../tests/test_session_postgres.py), [receipt](../tests/test_create_receipts_postgres.py) and [batch](../tests/test_bulk_creates.py) tests demonstrate bounded reads, one durable effect per supported retry, atomic failed batches and no replay disclosure after revocation.

## Phase 7 — Consent, scheduling and calendar accuracy

**Owners:** application engineering and QA. Use [action approvals](../productivity_intelligence/action_api.py), [planning](../productivity_intelligence/learning_api.py) and [booking](../productivity_intelligence/booking_api.py).

- **7.1** Test approved, declined, expired and competing task status, deletion and calendar decisions. Reject chat-only confirmation and stale target versions. Simulate task, deadline, preference and calendar changes, including edit-then-undo.
- **7.2** Exercise realistic availability, conflict, partial capacity, time-zone, daylight-saving gap/fold and unresolved legacy event cases. Keep previews read-only. Require the owner to confirm an unresolved source zone and offset against the displayed revision. Never guess legacy times.

**Pass:** [action](../tests/test_action_approvals_postgres.py), [booking](../tests/test_booking_postgres.py) and [planning](../tests/test_learning_postgres.py) suites prove five-minute proposal expiry, no effect without valid consent, a single event on retry and safe rejection of stale or ambiguous slots.

## Phase 8 — Console and complete user journey

**Owners:** frontend engineering and QA. Extend existing [browser coverage](../tests/test_console_browser.py) and the [three-exercise scenario](../tests/test_learning_journey.py) without redesigning the console.

- **8.1** Test keyboard navigation, focus after errors, readable status announcements, task selection across pages, competing tabs, token expiry, stream interruption and sign-out. Confirm the UI renders a final answer rather than intermediate tool traces. Define supported browsers and record accessibility defects on existing screens.
- **8.2** Prepare a repeatable authenticated test from sign-in through task/note creation, retrieval, goal launch, review, preview, decision, lost response, task completion and personal report. Repeat forbidden steps as a peer, another tenant and a revoked user. [Current smoke](../setup/smoke_test.py) uses direct Toolbox writes and a raw synthetic ledger query. Keep that as a separate infrastructure test. Add user-level assertions through the real API contract using local doubles here.
- **8.3** Replace release-critical Python assertions with explicit checks that work in optimized mode. Record partial writes and cleanup failures as a failed run. Keep the original error visible in sanitized form.

**Pass:** local HTTP, SQL and browser results agree. No double booking, unauthorized mutation, exposed credentials, silent cleanup failure or incomplete success message. Reporting fixtures distinguish excluded smoke records from artificial records eligible for reports in a disposable dataset.

## Phase 9 — Monitoring, performance and evidence

**Owners:** SRE and data engineering. Use [telemetry policy](TELEMETRY.md), [monitoring specification](../setup/monitoring_spec.py), [load runner](../setup/load_test.py) and [runtime probe](../setup/runtime_probe.py).

- **9.1** Test success, failure and timeout events for API, model, Toolbox, reporting, worker and privacy paths. Match alerts to emitted metrics, labels, thresholds, resources and active channels. Cover readiness, startup, latency, 5xx, authorization, query failures, database saturation, stalled jobs and quota stops. Verify redaction of identifiers, payloads, URLs, exceptions and credentials. Keep external exporters off pending review.
- **9.2** Prepare owner-scoped data generators, independent fixture inventories, load profiles, cleanup manifests and a measurement worksheet for Phase 11. Reject missing, duplicate, mis-sized, expired or inconsistent evidence. Distinguish liveness, registered agents, five protected read probes, end-to-end smoke and sustained performance. The default 20 samples are diagnostic only.
- **9.3** The release probe requires production settings. Rehearse equivalent staging-only checks of overview, approvals, watches, bookings and tasks with a separate staging identity and target. Make staging evidence ineligible for promotion. Never weaken the production probe or mislabel its environment.

**Pass:** [inventory drift](../tests/test_inventory_drift.py), [tracing](../tests/test_runtime_tracing.py), [probe](../tests/test_runtime_probe.py) and [load tests](../tests/test_load_evidence.py) catch broken selectors, leaked fields and false positives with fake providers. No local run is reported as real load, successful alert delivery or model accuracy.

## Phase 10 — Release, rollback and shutdown rehearsal

**Owners:** release engineering, DBA, SRE and an independent change approver. Work only with [offline rollout](ROLLOUT.md), [shutdown fixtures](../tests/test_shutdown.py) and simulated CLI responses.

- **10.1** Design separate bootstrap and upgrade paths. Production requires one known ready revision serving 100%. A missing baseline blocks ordinary deployment. Model a restricted first install without opening anonymous access. Prove compatibility across SQL, both Toolboxes, reporting, jobs, worker and assistant before changing shared dependencies. Rehearse previous-version clients, credential rollover, interrupted upgrades and recovery per component.
- **10.2** Bind the exact source, protected build, five-line release manifest, four immutable digests, migration digest, baseline, candidate, load, probe and restore evidence to one release. Test independent approval hashes, freshness, single traffic writer, wrong revision, missing records, partial updates and drift after smoke. Preserve rollback targets. A traffic reversal cannot undo writes, schema, IAM or queues.
- **10.3** Correct cleanup failure handling. [Bulk cleanup](../cleanup/cleanup_all.sh) suppresses failures and prints success. It is never a temporary-resource cleanup mechanism. Require an exact run-owned inventory, readback of absence and a nonzero result for uncertain outcomes. Rehearse failed and cancelled jobs, scheduler pause, queue drain, worker evidence, leftover tags and minimum instances. Provide an independent operator deadline and escalation path even if the runner disappears. Successful `full` auto-suspension is insufficient.
- **10.4** Repeat local acceptance on the exact candidate. Record each Python version, dependency result and regression outcome separately. Inspect all four local images for expected contents, manifests and secret exclusions. Compare CI coverage with release requirements, including both Toolbox manifests and migration dependencies. Review dependency advisories, history secret scan, lint, type checks, YAML, Bash, browser, SQL and regression results. Missing offline checks keep the candidate on hold and Phase 11 locked.

**Pass:** [stage](../tests/test_stage_gate.py), [rollback](../tests/test_rollout.py), [release](../tests/test_runtime_release.py), [upgrade](../tests/test_upgrade_postgres.py) and shutdown rehearsals pass in both success and injected-failure cases. No unknown resources or unresolved offline security, data-loss, spend or recovery blockers. Independent reviewers sign the candidate, scope, action list and cleanup plan.

**Mandatory stop:** mark the candidate `OFFLINE-QUALIFIED / LIVE-UNVERIFIED` only after those reviews. Remain suspended indefinitely. Do not infer permission to execute Phase 11.

## Phase 11: All billable and live operations

**LOCKED. No action in this section is approved.** This is the sole phase for all GCP access, authenticated tests, paid runners, hosted builds, live migrations, infrastructure, model or embedding calls, telemetry, DR, traffic and shutdown verification. Apply the [operator checklist](OPERATOR_CHECKLIST.md) and Phase 5 controls to every applicable action. No automatic progress. A partial window ends with **11.8**, including every failure, cancellation or timeout.

**11.0 — Entry.** The project owner and FinOps reviewer must approve each exact action in writing: project ID, region, environment, resource list, operator, SHA, UTC start/end, currency and maximum incremental spend, observation frequency, stop threshold, rollback and immediate cleanup authority. Name the operator responsible for disabling billing and an independent verifier before any enablement. Reserve time and budget for shutdown. No project substitution. If billing is disabled, enabling it requires its own approval. Never enable it just to inspect state. Missing authority or limits mean stop.

**11.2–11.6 are isolated staging only.** No production mutation or traffic is part of those steps. Separate paid actions and repeated windows require fresh authorization, even within one row. At any stop, skip directly to 11.8. A new window rechecks the approved target, prior results, resource state and evidence freshness before resuming.

| Step and owner | Work only in that approved window | Required result before continuing |
|---|---|---|
| **11.1 — Release engineer and cloud owner** | Verify protected exact-commit CI and any metered scans. Check scope, billable dependencies, quota, region, credentials, baseline, IAM, budget and emergency access. Obtain actual cost estimates for primary, read pool, network, storage, builds, logs, tests and restores. | Successful trusted checks, approved budget alerts before database spend and operator-enforced stop conditions. Budget alerts alone cannot enforce the cap. |
| **11.2 — Platform and security** | Use isolated staging and synthetic accounts. Review private networking, restricted ingress, service identities, pinned secrets, key and backup policy, optional perimeter dry-run scope and the credential rollover plan. Build and attest the four images. Review the read-pool cost and matching federation target explicitly. | Record actual access denials and digests. No shared blanket grants, public Toolbox, automatic schedules or unapproved pool. Any security enforcement change requires its own decision. |
| **11.3 — DBA and release engineer** | In isolated staging rehearse clean installation, populated upgrades and replay on AlloyDB, including extensions, embedding dimensions and semantic ranking. Apply SQL before matching Toolboxes, routines and jobs. Deploy the restricted staging candidate and verify grants, bounded federation plans and prior routine recovery. | Confirm checksums, prior-client compatibility, job scope, matching identities and recovery for each component. No combined workflow or production credentials. |
| **11.4 — Identity, product and QA** | Verify registration restrictions, sign-in, refresh, revocation, claim recovery and accessibility in supported browsers. Resolve staged legacy timestamps with the authorized owner. Repeat Phase 8, check four specialists and five staging reads, and independently capture the 22 labeled outcomes, usage and latency. Validate an eligible task completion through the personal procedure and chat. | Require 22/22 via `setup.evaluate_contracts --results` plus human review of grounding, refusals and final answers. No leaks, invalid approvals or duplicate effects. Counts and cohorts must match known facts. Verify exclusion of smoke records separately. Clean synthetic user data immediately after each test. |
| **11.5 — SRE, privacy and data** | Verify credential rotation and rollback, maintenance backlog, erasure and actual alert delivery/recovery. For separately approved worker validation only, test private invocation, throttling, retries, redelivery and drain. Measure personal analytics load on the isolated approved fixture, database utilization and transactional latency. | Meet the evidence limits below. Record actual costs, report plans and user-scoped counts. Stop triggers and remove test data and temporary infrastructure immediately after each validation. Unvalidated optional paths remain disabled. |
| **11.6 — Recovery owner** | Separately approve a high-availability failover on a suitable regional test instance and an out-of-place point-in-time restore. Verify application recovery, recovery marker and real lost-write interval. Reconcile memberships, erasures, decisions, receipts, leases and queue generations before allowing writers. | Record distinct operation IDs, verified recovery time and data loss. HA alone does not demonstrate restore. Immediately remove the named temporary restore and confirm absence. |
| **11.7 — Change approver, optional** | Default: **no production change**. Only after staging sign-off, verified staging cleanup, a change to the suspension mandate and a new authorized production window, confirm one compatible serving baseline at 100% or stop for separate private bootstrap. Recheck 11.1–11.3 for production, rehearse rollback, then stage the production candidate at 0%. | Require fresh production-bound smoke, probe, load, restore and monitoring evidence before traffic. Never reuse staging results or expose real data to a test fixture. If safe isolated measurement is impossible, hold. Review each [5%, 25%, 100% step](ROLLOUT.md) separately, recheck digests and split before and after. Any drift, incident or cost breach stops promotion. Roll back authorized components and reconcile effects. |
| **11.8 — Cloud owner, mandatory** | Immediately remove only verified run-owned fixtures, restores, test users, benchmarks and staging resources. Follow [verified suspension](SHUTDOWN.md) for remaining resources. Record residuals, last activity, actual spend to date and an owner for delayed billing review. | Confirm no active writers, no open temporary resources, paused jobs and queue, no public invocation or wake-up probes, stopped instances and independent billing readback. A failed check is an open incident, never a successful close. |

### Measurement and stop rules

- **Load:** apply the [rollout contract](../setup/rollout.py) or tighter approved limits. Exactly 1M or 10M verified personal events per profile, at least 30 seconds, peak concurrency ≥5, ≥100 successes in ≤200 attempts, errors ≤1%, p95 ≤5 s and p99 ≤10 s. Approve each scale separately. A benchmark cannot establish seven sustained days.
- **Recovery and promotion:** verified restore within 30 days, RTO ≤900 s and RPO ≤300 s or stricter configured objectives. Refresh load and probe evidence within one hour for each stage. Each required preceding canary window must be non-overlapping, within the hour, ≥5 minutes and ≥100 requests with zero errors or critical incidents, p95 ≤2 s and p99 ≤5 s. Observe the final stage too.
- **CDC remains locked:** no provisioning, backfill or cutover in the baseline release. Only sustained measured evidence under 4B can open a separate decision within Phase 11. Require explicit additional approvals, nonempty matching four-count reconciliation before cutover, signed acceptance of lost cohort reporting, replication-lag and retained-WAL controls, and independent rollback. Never extend a window to collect trigger days.
- **Stop and suspend:** halt new work at the earliest of the spend threshold, shutdown reserve, authorization expiry or a failed gate. Pause schedulers before queue delivery, drain and fence workers, verify every routed/tagged revision, reconcile jobs and leases, and stop the read pool before the primary. Verify `STOPPED` and `NEVER`, zero service minima **and actual instance counts**. Inventory retained storage, backups, images, secrets, logs and replication. The suspension script does not disable billing. The named operator must separately restore the disabled billing state and obtain independent readback. If evidence is unavailable, keep restrictions, escalate and do not claim zero charges.
## Local acceptance sequence

Use these checkpoints in order from the repository root. Check every exit status. Stop at the first failure and retain sanitized evidence. Never substitute a shared test environment or a cloud service for a missing tool.

**Release and compatibility checks.** Start with 3.15. For each compatibility version repeat the Python checks independently with a separate environment. Pass the selected minor explicitly to both interpreter checks (for example, `--expected 3.13`) and to mypy (`--python-version 3.13`). Only 3.15 can provide release evidence. If a prerequisite is missing, mark that check and its dependent checks blocked. Independent offline diagnostics can continue. Record skipped or unavailable coverage and keep the decision on hold. Run shared image and repository checks once per candidate.

1. **Isolate.** Start a clean, disposable environment with provider egress blocked, no credentials, no home-directory credential mounts, no deployment configuration and an explicit environment allowlist. Set `PYTHON_DOTENV_DISABLED=1` and the suspension flags above. Select the installed CPython 3.15 executable explicitly and create a new temporary virtual environment. In it, run `python -I -B setup/check_python.py` before installation. Install only local wheels with `python -m pip install --no-index --find-links <local-wheel-directory> --only-binary=:all: -r requirements-dev.txt`. Run `python -m pip check`, `python -m setup.verify_environment`, `python -m ruff check .` and `python -m mypy main.py productivity_intelligence setup`.
2. **Prove target ownership before pytest.** Create a dedicated disposable PostgreSQL instance for this run. Compare all five `TEST_POSTGRES_*` settings (host, port, database, user and test-only password) with the new fixture's inventory without printing values. Require an explicit loopback address, a verified local process or container, a unique run directory and no tunnel. [SQL fixtures](../tests/test_release_postgres.py) create and remove databases and fixed role names. Refuse missing or mismatched settings and concurrent suites. Vector and embedding functions are substitutes.
3. **Exercise the application.** Set `TEST_CHROMIUM` to a verified local browser executable with sandboxing enabled. Use `python -m pytest -ra --basetemp <fresh-child>` with a new, nonexistent child of a unique temporary directory. Pytest can remove the supplied path. Never reuse an existing directory. Inspect the summary for missing browser/SQL coverage or required skips even if the exit status is zero.
4. **Check contracts.** Run `python -m setup.evaluate_contracts`, `python -m setup.phase3_validate` and `python -m setup.runtime_probe` without execution flags. The offline probe must report `passed=false` and `cloud_accessed=false`. Rehearse the remaining [CI checks](../.github/workflows/ci.yml) locally with cached inputs and an offline scanner database. No uploads, remote builds or live advisory queries.
5. **Always finalize.** Record results, fixture identities, limitations and any blocked checks. In a failure-safe cleanup step, stop and remove only the verified test-owned instance, temporary data, containers, environment and test directories. Verify absence even after interruption. Resolve any discrepancy before signing off.
