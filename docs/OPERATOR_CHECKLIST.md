# Live operations checklist

**[Phase 11 is on hold](RELEASE_READINESS.md).** Offline release approval covers Phases 0–10 only. This checklist grants no permission to authenticate, spend, perform a provider read or change infrastructure.

## Before opening a window

1. Require [offline acceptance](RELEASE_ACCEPTANCE.md) and a recorded decision. Review and sign the exact candidate, scope, action list and cleanup plan. Use [separate preparation and approval sessions](MAINTAINER_APPROVAL.md) for eligible sole-maintainer staging or require an independent reviewer. Obtain separate written approval to open the live window.
2. Obtain separate written approval from the project owner and FinOps reviewer for each exact operation. Name the project, region, environment, resources, operator, clean commit, UTC start and end, currency, incremental spend cap, observation interval, stop threshold, rollback and immediate cleanup authority. No project substitution. Billing enablement needs its own decision.
3. Set a hard UTC deadline before the window ends. Reserve time and budget for shutdown. Name a cleanup owner, a billing-disablement operator with access independent of the runner, an escalation owner and a verifier. A sole maintainer may fill these staging roles with a separate recovery channel and documented readback. Otherwise require independent verification. Prepare separate zero-spend records for suspension and cost inspection bound to the shutdown configuration. Billing alerts cannot enforce a cap.
4. Use the [action matrix and operation records](CLOUD_AUTHORIZATION.md). The [single-maintainer supervisor](../setup/maintainer.py) invokes the same billing wrapper or emergency path as independent operations. Never run a solo record directly through the underlying scripts. Emergency suspension and cost inspection use [separate zero-spend checks](SHUTDOWN.md). Keep all approval material and credentials outside deployment configuration. A guard cannot replace least-privilege IAM.

## Separate staging from production

Confirm the exact commit and separately authorized hosted CI result. Check
regional quotas, least-privilege credentials, recovery access and budget
alerts before database spend. Estimate database, network, storage, build,
logging, test and recovery costs.

### First installation order

Use separate approvals for each step. Keep the combined `full` action
outside the single-maintainer path.

1. Verify the isolated project, billing decision and [identity prerequisites](IDENTITY.md#prepare-the-web-key-before-first-provisioning).
   Confirm the owner UID, registration hook and dedicated web key. Prepare
   [interrupted installation recovery](SHUTDOWN.md#interrupted-first-installation)
   before spending.
2. For a new project, run the approved `provision` action before `build`.
   Provisioning enables the build APIs and creates the regional Docker
   repository. It can also start the database before applying its stop policy.
   Verify actual state and costs. Stop and reconcile partial results on failure.
3. Run the protected `build` on the same commit. Verify all four image
   digests and the release manifest before migration or deployment. An
   existing installation with verified prerequisites can proceed directly
   to the protected build.

### Staging checks

Use isolated staging and synthetic accounts for the following checks. Do
not use production credentials or route production traffic. Recheck target,
resource state and evidence freshness for each window. Renew authorization
for every additional action or repeat.

- Review networking, service identities, secret pins, key and backup policy,
  optional perimeter enforcement and read-pool cost. Attest each image.
- Rehearse the [installation or upgrade](RELEASE_AND_RECOVERY.md#first-installation-and-upgrades)
  with real managed extensions, correct embedding dimensions, semantic ranking,
  bounded reporting and prior-client compatibility. Apply SQL before the
  corresponding Toolboxes, routines and jobs.
- Test registration restrictions, supported browser accessibility, all four
  specialists, five staging reads and the [console journey](CONSOLE.md).
  Require every case in the [evaluation manifest](EVALUATION.md) to pass
  `python -m setup.evaluate_contracts --results FILE`. Review the actual
  grounding, refusals, final answers, usage and latency independently.
  Check a known personal task completion through chat and the reporting
  procedure, including the expected cohort and synthetic exclusion.
- Verify maintenance, erasure, alert delivery and [load](MONITORING_AND_LOAD_VALIDATION.md#load-profiles-and-cleanup).
  Test worker retries, throttling, redelivery and drain only under a distinct
  authorization. Leave unvalidated features disabled.
- Approve failover on a suitable regional test instance and an
  [out-of-place restore](RELEASE_AND_RECOVERY.md#point-in-time-restore)
  separately. Remove each run's temporary resources under approved cleanup
  authority and verify their absence.

Keep production unchanged until staging passes, cleanup is verified and a
new production window is authorized. Recheck build, target, access, budget
and compatibility against production. Rehearse rollback before deploying
a candidate without ordinary traffic. Use only production-bound measurements
for release. Stop if data isolation cannot be demonstrated.

## Review by owner

| Responsible operator | Evidence before continuing | Stop and recover |
|---|---|---|
| Release engineer | Reviewed clean SHA, successful exact-commit CI, dependency and secret scans, four inspected immutable images and release manifest. Obtain protected build records and baseline and change digests independently. | Reject mutable tags, unknown origin, digest drift or an upgrade without a known baseline. Use the [separate first-install procedure](RELEASE_AND_RECOVERY.md#first-installation-and-upgrades) only after proving absence. Preserve the previous version. |
| Cloud owner | Written authorization, target identity and cost limits, protected environment, private ingress, least-privilege app, worker and maintenance accounts. Verify authenticated cross-service denials. | Stop for project mismatch, unintended public access, billing drift or excessive grants. Keep the gate closed. |
| Database and privacy owners | Rehearse clean installation and [supported upgrades](RELEASE_ACCEPTANCE.md#acceptance-by-capability) out of place. Verify checksums, empty replay, grants, vector operations and erasure tombstones. Snapshot reporting DDL and each service version. | Abort on drift or unsupported extension. Freeze writes, restore out of place and reconcile memberships, erasures, task and event decisions, job generations and receipts before serving. |
| Identity and product owners | Exercise [invitation, login, refresh and revocation](IDENTITY.md) with approved synthetic users. Repeat the Kolkata learner journey with exact approval and a lost response. Verify legacy source zones, cross-tenant denial, quota holds and delayed usage. | Stop on disclosure, stale access, duplicate writes, orphan grants or unreviewed spend. Disable the affected path, revoke access and reconcile pending state. |
| Data engineer | Start with federated reporting. Use the approved, isolated [load profile](MONITORING_AND_LOAD_VALIDATION.md#load-profiles-and-cleanup). Compare the seed inventory with report counts. Validate subject boundaries, query ceilings and routine rollback. | Stop for mismatched counts, wrong contract, stale reconciliation or excess latency. Restore the approved prior routine and keep CDC disabled. Monitor retained WAL if a separately approved stream exists. |
| Reliability engineer | Prove duplicate and crash recovery, worker isolation, controlled queue replay, budget enforcement, alert delivery and [redaction](TELEMETRY.md). Bind five authenticated probe reads and load evidence to the candidate. Record independent restore operation, source, target, elapsed recovery and data loss. | Pause scheduler first, then queue. Drain workers and reconcile leases. Reject incomplete evidence, failed smoke or a restore outside the [recovery limits](RELEASE_AND_RECOVERY.md#point-in-time-restore). |
| Change approver | Review [stage evidence](ROLLOUT.md) for each step. Record actual observed canary windows, incident count and decision. | Verify the expected traffic progression and prior split at each gate. Halt on drift or regressions. Review a separate rollback plan per affected component. A traffic reversal leaves schema, stored effects, queues and other services unchanged. |
| Cloud owner at window close | Record paused schedules and queue, no unfinished jobs, drained workers, stopped primary and read pool, zero service minima and actual instance counts. Account for retained storage and replication. Obtain independent billing-disablement readback. | If shutdown cannot be verified, escalate immediately to the named operator. Keep writers and traffic gated. Record exceptions and repair evidence before requesting another window. |

## Evidence and closeout

Use [the measurement worksheet](MONITORING_AND_LOAD_VALIDATION.md#measurement-worksheet) and [load inventory](MONITORING_AND_LOAD_VALIDATION.md#independent-owner-inventory-and-promotion-checks) for owner scope, profile limits and independent cleanup. A matching report total cannot establish the physical ledger size or bytes scanned. Record query job IDs and cost independently.

Stop at the earliest of a failed check, the spend threshold, approval expiry or the shutdown deadline. Remove only verified run-owned fixtures, test users and temporary resources. Check for residuals and record actual spend. Follow [verified suspension](SHUTDOWN.md) on success, failure or interruption. Preserve the incident record for any uncertain response. Assign delayed billing review and retained-resource follow-up before requesting another window. Never use [full teardown](TEARDOWN_INVENTORY.md) to remove temporary fixtures.
