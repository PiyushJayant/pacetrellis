# Phase 10 release, rollback and shutdown

**Phase 11 is locked.** Keep billing disabled and services suspended. The [single-maintainer process for PR #15](IMPLEMENTATION_PHASES.md#single-maintainer-review-for-pr-15) covers the tested candidate, scope, merge and cleanup. Independent review remains mandatory before live work. Record decisions and verification results only in [release readiness](RELEASE_READINESS.md).

## Offline acceptance

Rehearse release, database and reliability operations with local files, disposable fixtures and simulated CLI responses. Use a synthetic project and identities. Never source deployment secrets or dispatch a workflow during this review. For PR #15 the sole maintainer owns the change decision after reviewing the evidence for all four responsibilities. Other candidates require independent review.

| Check | Required evidence |
|---|---|
| [Local acceptance](IMPLEMENTATION_PHASES.md#local-acceptance-sequence) | Release CPython 3.15 and separate 3.11–3.14 compatibility results. Verify fresh installs, dependency hashes and advisories, direct pins, lint, types, browser, PostgreSQL and application regressions. Record required skips as blockers. |
| [Repository checks](../.github/workflows/ci.yml) | Review the CI definition as source. Rehearse deterministic evaluations, contracts, YAML parsing, script and JavaScript checks, secret scanning of source and history, and offline advisory coverage across development, runtime, setup and migration packages. |
| [Images](../setup/image_contract.py) | Build the assistant, application Toolbox, dispatch Toolbox and migration image locally from the same clean candidate using verified offline inputs. Compare payloads, separate Toolbox manifests and secret exclusions. Check migration imports and the migration manifest with pulling and networking disabled. Synthetic archive tests alone cannot qualify the images. |
| [Database upgrades](../tests/test_upgrade_postgres.py) | Compare a clean installation, populated upgrades from 0022 and 0034, grants and a no-op replay. If extending 0038, include its populated upgrade. Reject history drift. Preserve the serving revision's schema and grants. |
| [Rollout](../tests/test_rollout.py), [stage](../tests/test_stage_gate.py), [recovery](../tests/test_runtime_release.py) | Exercise success, stale and incomplete records, incompatible targets, approval substitution, candidate drift after smoke, wrong splits, partial updates and interruption. |
| [Suspension](../tests/test_shutdown.py) and [teardown](../tests/test_cleanup_all.py) | Rehearse failed and cancelled jobs, stale leases, tagged revisions, public grants, trigger ordering, residual capacity, failed reads, ownership drift and incomplete deletion. Require a recovery path independent of the runner. |

A missing check, unresolved security or recovery defect, unknown resource, unverified cleanup or missing offline decision keeps the candidate on hold. Only after all offline gates pass may the release owner record `OFFLINE-QUALIFIED / LIVE-UNVERIFIED`. Stop there. Any cloud access, metered scan, build provenance lookup or change of suspension mandate requires separate authorization.

## First installation and upgrades

These are rehearsal requirements for a separately approved window. Apply the [operation controls](PHASE_5_AUTH_CONTROLS.md) to every provider action.

| Situation | Required decision |
|---|---|
| No known baseline | Stop ordinary deployment. A failed lookup cannot prove absence. Only a successful project- and region-scoped inventory showing no assistant permits review of a separate `bootstrap-assistant` operation. |
| Private first installation | Require private staging or production, full mode, Identity Platform, zero assistant minimum, a verified release manifest, pinned secrets, prepared schema and private Toolbox. The first revision receives 100% immediately. Verify invoker IAM, absence of public grants, candidate digest and that the initial revision is the serving baseline. Independently verify smoke and access before use. |
| Existing private service | Require one known ready revision serving 100%, the expected service name, a current observed generation and a complete traffic inventory before `assistant`, `deploy` or `full`. Record its revision and immutable image. The candidate starts at zero ordinary traffic. Recheck the same serving baseline and private IAM policy before and after staging. Verify that anonymous requests to the candidate health endpoint are denied before authenticated smoke. Stop on a disabled invoker check or any public binding. Preserve the baseline for rollback. |
| Interrupted or ambiguous change | Stop automated retries. Reconcile actual resource identities, SQL history, reader compatibility, pinned credentials, grants and serving state before approving recovery. Remove only verified run-owned temporary resources. |

Verify both the serving and candidate clients against the shared schema, Toolbox manifests, reporting procedure and job contracts before a change. A [deployment](../setup/deploy.sh) resumes AlloyDB, migrates and updates the application Toolbox and reporting routine before staging the assistant. These shared effects can reach the serving revision immediately. The dispatch Toolbox and worker require their own reviewed deployment, private identities and cross-service denials. Keep dispatch and both triggers off. Rehearse [credential rollover and reporting recovery](REPORTING.md) without retiring the previous connection early.

## Release and promotion records

1. Verify one clean source commit and one protected build record for that commit. The [build logic](../setup/deploy.sh) archives the exact commit for all four builds. Its five-line `release-manifest.txt` contains the commit, assistant image, application Toolbox image, migration image and dispatch Toolbox image in that order. Require full digest references and the exact five LF-terminated lines produced by the build. Deployment, [runtime probes](../setup/runtime_probe.py) and release checks reject symbolic links, CRLF, a missing final LF and trailing data, even if a supplied hash matches.
2. Bind the approved baseline and requested change to that release. The [stage bundle](ROLLOUT.md#review-the-next-stage) also contains the production probe, restore, load and cleanup reports. Supply a separate owner inventory and independent approval hashes. Check the migration digest, scope, time bounds, measured results and provenance before approval.
3. Permit one traffic writer and one approved transition at a time. The production sequence is 0 → 5 → 25 → 100%. The [stage gate](../setup/stage_gate.py) verifies the baseline and candidate, repeats smoke, rechecks state before changing traffic and checks the resulting split. Observe every stage including 100%. Staging cannot promote.
4. A failed postcheck can mean traffic already moved. Freeze further changes. Verify the exact prior tagged revision before an approved traffic reversal. A failing candidate may require emergency recovery. Confirm the reconciled service is ready with 100% on the same rollback revision after the write. Stop on missing, stale or conflicting readback. Use [component recovery](ROLLOUT.md#review-one-rollback) for the worker, both Toolboxes and reporting. Reconcile writes, receipts, leases, IAM and queues separately. Never reverse migration history by editing applied SQL.

## Deadline and escalation

Before any separately authorized window, name an independent operator able to suspend resources and disable billing if the runner disappears. Name an escalation owner and a separate verifier. Set a hard UTC stop at the window end minus the shutdown reserve. Stop new work at the earliest of that time, approval expiry, the spending threshold or a failed gate. An automatic suspension at the end of `full` can be interrupted or never reached.

Follow [verified suspension](SHUTDOWN.md) for ordered drain, readback, retained costs and billing closeout. Treat uncertain readback as an open incident. Use [full platform teardown](TEARDOWN_INVENTORY.md) only for a separately approved destructive operation. A failed drill, abandoned bootstrap or expired test window authorizes no bulk deletion.
