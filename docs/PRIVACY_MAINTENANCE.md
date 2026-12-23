# Privacy maintenance and receipt recovery

Apply [migration 0033](../setup/migrations/0033_privacy_maintenance.sql)
before updating the [privacy job](../setup/privacy_job.py). The older job can
continue calling its existing SQL functions. Keep the scheduler disabled and
the database suspended until a separately approved live window. See the
[Phase 4A retention matrix, key-version policy and restore checklist](PHASE_4A_PRIVACY_MAINTENANCE.md).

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

## Chat retention

[Migration 0035](../setup/migrations/0035_chat_retention.sql) removes automatic chat deletes from owner requests and idle scans. Reads exclude sessions, shared state and artifact versions older than 720 elapsed hours. The owner can still retrieve a younger artifact by its original scope until that version expires. An expired session rejects appends, new artifacts and ID reuse until the privacy job removes the parent. Choose a fresh ID. The job drains events in batches and waits for all children before removing the session. Explicit deletion and membership erasure still cascade.

## Expiry and safe retries

| State | Earliest routine cleanup | Effect |
|---|---|---|
| Individual or ordered batch task and note receipts | More than 720 elapsed hours after creation | The receipt expires as one unit. Source records survive. Reconcile the original effect before retrying outside the window. A removed key can create another effect. |
| Action and calendar decision records | More than 720 hours after proposal expiry | Approval remains available for five minutes. Stored decisions support retries. Losing authority invalidates pending decisions immediately. |
| Pending invitations | At expiry | Replacing or cancelling an invitation invalidates its prior ID immediately. |
| Quota receipts and daily counters | Earlier than the current UTC date minus seven days | Cleanup removes receipts first, then daily counters with no remaining receipt. |
| Chat sessions, shared state, artifacts and watch inbox | Older than 720 hours under their respective update, creation or receipt clocks | Cleanup drains expired event histories in pages before removing empty sessions. Active sessions and current watch subscriptions survive. |
| Scoped memory | At its stored expiry | Expired values are already excluded from reads. |
| Goal and workflow receipts | With their durable parent | Keep them for restart and duplicate delivery. Membership erasure cascades to owner-scoped data. |

These are normal maintenance windows. Explicit deletion, loss of authority or
erasure may remove state sooner. Old backups require separate reconciliation.

## Checking a maintenance run

Activity rollup, token export and state cleanup each have a budget of
`PRIVACY_MAX_BATCHES` transactions. Each cleanup transaction can remove up to
`PRIVACY_BATCH_SIZE` rows **per state table** across 12 tables. Locked rows
remain eligible on the next run. A failed transaction rolls back independently.
Only the privacy role can invoke the maintenance function among runtime roles.

Inspect `purged`, `exported`, `batches` (nonempty export batches),
`expired_state`, `state_batches` and `state_limit_reached`. A value of 1 for
the last field means at least one table filled the final allowed batch.
Compare repeated runs with ingestion volume, lock contention and available
maintenance time. A partial batch can still leave locked rows. Capture counts
only. Stop on unexpected deletion, authorization failure or repeated backlogs
and review workload and retention settings before changing schedules.

Local checks cover [real PostgreSQL expiry boundaries](../tests/test_privacy_maintenance_postgres.py),
[reconfirmation](../tests/test_membership_postgres.py), [worker errors](../tests/test_privacy_job.py)
and [activity rollups](../tests/test_retention_postgres.py).
