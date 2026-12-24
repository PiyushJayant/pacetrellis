# Privacy maintenance and recovery

Keep `ENABLE_SCHEDULED_PRIVACY=false` under the [release hold](RELEASE_READINESS.md).
The [privacy job](../setup/privacy_job.py) uses its dedicated
`productivity_privacy` role. Its [maintenance functions](../setup/migrations/0033_privacy_maintenance.sql)
must be present before the worker is eligible to run.

## Reconfirming an erasure

The privacy worker checks current authority again at execution. If a user
submits self-erasure and then loses access, keep that access revoked.

1. A current administrator reviews the tenant, subject, request ID and state.
   Only an owner can authorize erasure of an owner or admin. The last active
   enabled owner must survive.
2. The authorized reviewer resubmits `POST /api/privacy/erasure-requests`
   with the target `subject_id` and `confirmation` set to
   `ERASE_SUBJECT_DATA`. While the original request is pending, an eligible
   reviewer replaces a requester who has lost authority. The ID stays the
   same. SQL records the original requester and the reconfirmation time.
3. If a prior job already marked the request failed, preserve that failed
   record. A new confirmation produces a new pending ID. Use the returned ID
   for the separately approved worker execution. Never reactivate the
   account to retry. If reviewer permissions change, stop and reconfirm.
4. Verify completion and absence of subject-owned records, including
   membership-linked receipts. Check CDC tombstones during any approved
   replication validation. Reconcile completed erasures before allowing
   writers against a restored database.

## Retention and retry rules

Routine expiry uses database time. A strict 720-hour cutoff includes the
boundary in the retention window. Expiry, deletion, revocation and subject
erasure have distinct effects. Explicit deletion and membership erasure can
remove data before the routine cutoff.

| Records | Routine cleanup and recovery |
|---|---|
| Tasks, notes including embeddings, events | Remain until deleted or erased. Expiring a creation receipt leaves the source record intact. |
| `create_receipts` | More than 720 hours after creation. An ordered batch expires as one unit. Reconcile the original effect before retrying because a removed key can create another effect. |
| `action_approvals`, `calendar_bookings` | Proposals are valid for five minutes. Retain records until more than 720 hours after proposal expiry. Loss of authority invalidates pending decisions immediately. Calendar revision counters follow membership lifetime. |
| `membership_invitations` | At expiry. Replacement, cancellation or grant changes invalidate earlier IDs. Check both actor and target references on erasure. |
| `quota_receipts`, `quota_days` | Keep the current UTC day and the seven preceding days. Drain receipts before deleting empty expired buckets. Subject erasure leaves tenant totals and policy intact. |
| `scoped_memories` | Exclude at stored expiry. Maintenance or consolidation removes expired values. Explicit forgetting removes the value immediately. |
| Watches | Remove subscriptions on unsubscribe or loss of authority. Inbox entries expire more than 720 hours after receipt. Inbox cleanup leaves active subscriptions and source activity intact. |
| Chat state and sessions | Hide state and sessions more than 720 hours after update. The [chat retention rules](../setup/migrations/0035_chat_retention.sql) leave deletion to maintenance. Drain events in batches before deleting an expired session with no remaining artifacts. Use a fresh ID while an expired session blocks reuse, appends and new artifacts. |
| Chat artifacts | Each version expires more than 720 hours after creation. A younger version stays readable in its original scope even after the session expires. |
| Goals and workflows | The scanner removes completed, cancelled or failed goals more than 90 days after update. Runs, steps, reviews, observations, notifications and receipts follow their durable parent. Active and paused goals survive. |
| Dispatch | The scanner consumes transient wakeups and removes finished jobs older than 30 days. Reconcile the queue before resuming work after restore. |
| Activity and analytics export | Roll up activity older than `PRIVACY_RETENTION_DAYS` (1–3,650). Exclude synthetic rows from aggregates. Source deletion cascades to export rows. Export skips expired backlog. Tenant aggregate counts survive individual erasure. |
| Membership and subject | Revocation blocks access. Erasure deletes the target membership and its dependent records. Anonymize and disable the subject only after the final membership is gone. Preserve unrelated tenants. |
| Erasure requests | Keep the audit ledger, original requester and reconfirmation time, including failed requests. Tenant configuration, topics and migration checksums also survive subject erasure. |

## Checking a maintenance run

Activity rollup, token export and state cleanup each have a budget of
`PRIVACY_MAX_BATCHES` transactions (1–1,000). Each cleanup transaction can remove up to
`PRIVACY_BATCH_SIZE` rows (1–10,000) **per state table** across 12 tables. Locked rows
remain eligible on the next run. A failed transaction rolls back independently.
Only the privacy role can invoke the maintenance function among runtime roles.
The job checks the activity purge count against the batch limit, verifies that
every selected export row was updated and requires counts for all 12 state
tables before committing. Missing, extra, noninteger or out-of-range results
abort the affected transaction.

Inspect `purged`, `exported`, `batches` (nonempty export batches),
`expired_state`, `state_batches` and `state_limit_reached`. A value of 1 for
the last field means at least one table filled the final allowed batch.
Compare repeated runs with ingestion volume, lock contention and available
maintenance time. A partial batch can still leave locked rows. Capture counts
only. Stop on unexpected deletion, authorization failure or repeated backlogs
and review workload and retention settings before changing schedules.

The job reports the operation and status plus retention counts where applicable.
It omits erasure request IDs and provider errors. A timeout or failure exits
nonzero. Use the restricted request ledger to reconcile an interrupted erasure
before resubmitting it.

## Subject tokens and secret versions

[Tokenization](../productivity_intelligence/tokenization.py) computes HMAC-SHA256
with `PSEUDONYMIZATION_KEY` over UTF-8 `tenant:v1:{tenant_id}` or
`subject:v1:{tenant_id}:{subject_id}`. Each result is 64 lowercase hex characters.
Including the tenant in the subject input scopes the identifier to that tenant.

Never rotate the shared key to erase an individual. Rotation changes reporting
joins across tenants and leaves personal source rows intact. Use the authorized
erasure flow. Any deliberate key transition needs a separate versioned domain,
a pinned numeric secret version, a reviewed cutover time and an export and
consumer migration plan. Preserve existing tokens and key versions until all
dependent readers have moved.

## Reconciliation after an isolated restore

1. Keep user traffic and all writers off. Disable workflow dispatch, lifecycle
   scheduling, scheduled privacy and Datastream. Leave task queues and
   scheduler jobs paused. Restore to an isolated target.
2. Obtain the protected erasure ledger, revocation records and audit events
   after the restore point. Account for pending and completed erasures,
   disabled accounts, role reductions, revoked memberships, forgotten memories,
   removed watches and deleted accounts. Stop if the record is incomplete.
3. Verify the numeric pseudonymization secret version for the recovery window.
   Reapply erasures and access restrictions. Reconfirm interrupted requests
   through an authorized reviewer. Never restore access to facilitate a retry.
4. Check for surviving personal records across the table groups above,
   including embeddings, invitation references, quota receipts, export rows,
   watch data, chat artifacts and workflow history. Reconcile replication
   tombstones and downstream backups separately where applicable.
5. Invalidate stale approvals and bookings. Pause ambiguous goals and
   reconcile dispatch jobs, receipts and pending erasure state. Never infer
   fresh consent from restored records.
6. Require denial for erased identities and verify that peer and unrelated
   tenant data survived. Record recovery time and data loss against the
   approved targets. Obtain independent sign-off before any cutover.

See [identity](IDENTITY.md), [reporting](REPORTING.md) and
[workflow recovery](PERSISTENT_TASKS.md) for related controls.
