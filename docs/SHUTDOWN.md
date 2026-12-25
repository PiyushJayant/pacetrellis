# Verified suspension

**Keep billing disabled and the deployment suspended.** This procedure applies only during a separately authorized shutdown. Offline rehearsals use synthetic responses. See [the operator checklist](OPERATOR_CHECKLIST.md) for authorization, deadlines and escalation.

For [single-maintainer staging](MAINTAINER_APPROVAL.md#protected-linux-execution), use `python -I -B setup/maintainer.py suspend` or `python -I -B setup/maintainer.py cost-status` under separate decisions and permits. The direct deployment commands below apply to independent approvals. The same verification, retry and escalation rules apply to both paths.

## Reconcile existing resources

Check the approved project and region for resources created under older names. Provisioning inspects Cloud Run services and AlloyDB clusters before creating resources. If a required API is disabled, its inventory runs immediately after authorized API enablement. A failed inventory stops the operation. First installation also checks for an existing assistant before bootstrap.

Unconfigured prior service names, prior application labels, worker entry points and default database clusters require review. Check custom names and other regions separately. An unrelated name prefix alone does not establish ownership. Keep the actual resource IDs in the approved inventory. Never create replacements, rename or delete resources to clear a failed check. An active older schedule or unfinished job must be reconciled before shutdown can be verified.

Monitoring stops before writing if it detects an earlier name for a managed alert, log metric or health log exclusion. Reconcile the inventory before retrying.

An existing hosted liveness check under the previous display name still requires the exact approved ID and verified HTTPS target. Multiple matches block removal. Reconcile the existing check before enabling a replacement. Disabling a check requires its own reviewed scope.

## Before the window

Identify the approved project, region and resources. Review inherited IAM, external traffic sources, scheduled writers, active maintenance and replication slots. Stop unrelated writers and reconcile any active CDC stream separately. A paused stream can still retain WAL. Record the responsible operator and escalation path.

Keep `ENABLE_BILLABLE_OPERATIONS=false`, `BILLING_ACK=NOT_ACKNOWLEDGED` and `ALLOYDB_ACTIVATION_POLICY=NEVER` for a manual shutdown. Both `suspend` and `cost-status` require separate [operation records](CLOUD_AUTHORIZATION.md#operation-records) with `spend_cap_minor=0` and `stop_at_minor=0`. Neither requires activating billing. Bind each action to the exact operator, clean checkout, protected configuration and resources. Verify project access and the matching active project. Billing and API restrictions can block inspection. Escalate such failures without enabling billing.

To remove a hosted check, bind `SHUTDOWN_UPTIME_NAME` to the independently
verified full name `projects/PROJECT/uptimeCheckConfigs/ID` in the operation
record. Supply the value outside `.env` for manual or automatic suspension
and for monitoring reconciliation that disables the check. Verify one matching
display name and ID, the configured assistant service host in the approved
project and region, and HTTPS GET on port 443 at `/health` with certificate
validation. Stop on ambiguity or drift. Recheck immediately before deletion
and verify absence by both name and ID. Leave the value unset when there is
no check to remove.

For a new deployment with automatic suspension, keep `ENABLE_UPTIME_CHECK=false`.
A `full` deployment with monitoring, hosted uptime and automatic suspension
enabled can reuse only an existing check. The provider assigns new IDs after
creation, too late for the operation record. The wrapper requires the approved
name before any cloud lookup. Deployment verifies the check before provisioning.
Monitoring verifies it again before writes and after reconciliation. A missing,
replaced or mismatched check stops the operation. If a later check fails, verify
suspension separately and escalate any resources still running.

For a deployed worker, configure all three values even when dispatch is already disabled.

| Setting | Resource |
|---|---|
| `WORKER_SERVICE_NAME` | Dedicated worker service |
| `DISPATCH_SCHEDULER_NAME` | Scheduler job that invokes the scanner |
| `DISPATCH_QUEUE` | Cloud Tasks queue in the configured region |

The dispatch Toolbox service is `TOOLBOX_SERVICE_NAME` with the suffix `-dispatch`. Leave all three settings empty only where dispatch has never been deployed or has been fully removed.

## Interrupted first installation

Use this path only during an approved, isolated staging installation that
stopped before the assistant existed. It stops the database without creating
missing services. It cannot certify full suspension or turn off billing.

Before provisioning, prepare a distinct zero-spend `suspend` decision with
target `first-install`. Record the approved cluster and instance names, plus
`ALLOYDB_READ_POOL` and `ENABLE_ALLOYDB_READ_POOL`. Bind the reviewed shutdown
configuration with billing disabled and activation set to `NEVER`. Keep
Datastream and workflow dispatch off. Leave worker, dispatch queue and
scheduler, uptime approval and drain inputs unset.

1. Confirm ownership against the installation record, stop external writers
   and verify the actual inventory. This path requires an existing primary.
   If creation is still pending or the primary is absent, use alternate
   recovery access to reconcile outstanding operations and retained resources.
   If the planned pool was never created, use a separately reviewed
   configuration and decision for the primary alone. A failed lookup
   cannot prove absence.
2. For a single maintainer, run `python -I -B setup/maintainer.py suspend first-install`
   with the dedicated permit. An independently approved operator uses
   `bash setup/deploy.sh suspend first-install`. Confirm the exact project.
3. The recovery check requires one matching cluster, no regional service
   except an optional private Toolbox with zero minima, no uptime checks,
   no unpaused schedules and no unfinished jobs. It verifies this inventory
   before and after stopping the approved instances, pool first, with
   `STOPPED` and `NEVER` read back for each.
4. If the assistant exists, use ordinary suspension. On missing, ambiguous
   or changing evidence, use the approved alternate recovery access and
   escalate immediately. Do not create services to pass a check. Review
   retained resources, billing and delayed charges even after a successful
   database stop.

## During the authorized window

1. Run `bash setup/deploy.sh suspend`. If either `ENVIRONMENT` or `COST_PROFILE` identifies staging or production, type the exact project ID before any changes. Within a separately approved `full` deployment only, explicit `AUTO_SUSPEND_AFTER_DEPLOY=true` allows that deployment to suspend its own project without another prompt.
2. The script pauses configured lifecycle and retention schedules and the dispatch scanner, then pauses queue delivery. It removes service-level public invoker grants for both `allUsers` and `allAuthenticatedUsers`, restores invoker IAM checks, removes the hosted uptime probe and sets service minima to zero. It checks all routed revisions, including tags. It preserves traffic routes, maximum limits and private IAM bindings.
3. If this run paused a dispatch trigger, the script stops with a nonzero status before stopping the database. Keep the triggers paused. Wait for active requests and writes to finish, reconcile job IDs and leases, and verify dispatch is disabled on **every routed worker revision**. Any needed change to an immutable revision requires a separate approved release. Positive revision minima, manual scaling, unexpected public grants or an unverified worker block final suspension.
4. With dispatch deployed, obtain fresh independent drain evidence as described below. Bind its digest in the newly approved operation record and repeat the same command under that approval. In an installation without dispatch the script skips that gate. It checks the service and trigger state again, rejects unfinished migration, lifecycle and privacy executions, and checks for the configured primary and read pool. A previously deployed pool remains in scope even if its feature flag is now off.
5. The script stops the read pool before the primary. It waits for `STOPPED` and checks that the activation policy is `NEVER` on each instance. A failed read, failed change, timeout, missing configured resource or unresolved state returns a nonzero exit status. Pause the rollout, keep successful restrictions in place, correct the cause and repeat. Already verified resources need no further writes.

## Drain record

The operator who independently checked the worker and dispatch state supplies the exact evidence file and an approved SHA-256 digest over its original bytes through separate trusted channels. Set `SHUTDOWN_DRAIN_PATH` to the local file and separately export `SHUTDOWN_DRAIN_SHA256` with the approved lowercase digest in the operator process. Deployment configuration cannot issue or change the approval. Keep both outside version control. Never accept a digest asserted by the evidence itself.

The record must be at most 16 KiB, use a UTC observation time ending in `Z` within the preceding ten minutes, and list the sorted unique worker revisions currently receiving traffic or referenced by tags. Extra or duplicate fields, mismatched resource names, positive counts, future timestamps and stale observations fail verification. The example is deliberately stale. Reject it as evidence.

```json
{
  "schema_version": 1,
  "observed_at": "2020-01-01T00:00:00Z",
  "project": "test-project",
  "region": "us-central1",
  "worker": "worker",
  "worker_revisions": ["worker-001"],
  "dispatch_toolbox": "toolbox-dispatch",
  "scheduler": "scan",
  "queue": "work",
  "scheduler_paused": true,
  "queue_paused": true,
  "dispatch_disabled": true,
  "in_flight": 0,
  "active_writes": 0,
  "leases_reconciled": true
}
```

## Close the window

Verify both service-level and inherited access. Require zero actual instances as well as zero minima, no active writers, no wake-up probes, stopped database instances and a complete account of remaining replication and storage. The named operator must restore disabled billing and obtain independent readback. Keep an open incident until all required states are confirmed. Record actual spend to date, a delayed billing reviewer and the next check. Zero minima permit scale-down but do not prove every container has exited. The script leaves retained databases, backups, images, logs and secrets in place and does not change billing. `bash setup/deploy.sh cost-status` reports configured estimates and the primary instance state. It cannot establish the final invoice or prove shutdown. Use the [operator checklist](OPERATOR_CHECKLIST.md) for sign-off. Resuming services, queue delivery, scanning or public access requires separate approval.

## Offline checks

Run `python -m pytest tests/test_shutdown.py` with the verified interpreter and a fresh unique `--basetemp`. The suite injects a stateful CLI double and uses only the relevant function definitions, without sourcing deployment configuration. It covers failed inspections, trigger ordering, second-pass drain evidence, both instance states, tagged revisions, manual production confirmation and repeated execution.
