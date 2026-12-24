# Personal reporting and change data capture

Use `ANALYTICS_BACKEND=federated` and `ENABLE_DATASTREAM=false`.
Keep GCP services suspended under the [release hold](RELEASE_READINESS.md).
Live changes require a separately approved window.

## Reporting contract

[The reporting tool](../productivity_intelligence/analytics_tools.py) binds
the subject and tenant from the authenticated request. The database rechecks
active membership. A shared client must never reuse an earlier caller's scope.

The federated procedure is `get_productivity_trends_v2`. Native reporting
uses the separate table-valued function `productivity_trends_v3`. The
`personal_v1:<timezone>` result identifies the reporting contract. Preserve
each identifier independently when changing the implementation.

- Count both endpoints. The resolver recommends daily buckets through 31 days
  and monthly buckets for longer intervals. Day and week phrases are capped at
  365 days after conversion. Every interval must also fit
  `ANALYTICS_MAX_RANGE_DAYS` and the separate retention window.
- Request retained whole local days at daily or monthly grain. Reject reversed
  ranges, unsupported periods and requests that exceed the byte or time budget.
  Use a single bounded query with `job_retry=None` and caching disabled.
- Exclude synthetic activity. Empty windows, including future windows, yield
  an empty result. Do not infer zero rates from missing evidence.
- **Completion events** (`tasks_completed`) count completions during the period.
  **Completed tasks in cohort** (`completed_tasks`) count tasks created in the
  bucket and completed by the report end. An older task completed today counts as an
  activity without joining today's creation cohort.
- Validate each row against [the reporting contract](../productivity_intelligence/analytics_contract.py)
  and the configured timezone. The native counts-only path cannot return
  cohort rates. Before any switch, [reconciliation](../setup/cdc_reconcile.py)
  requires the exact deployment scope, fresh measurements, matching nonempty
  row counts and identical digests for both sources. A separate authorization
  must explicitly accept `CDC_ACCEPT_COUNTS_ONLY=true`.

## Shadow, promotion and rollback

Use the guarded `analytics` action for standalone [routine changes](../setup/bigquery_setup.py). Use the same candidate configuration and procedure name through all steps. Set `ANALYTICS_SNAPSHOT_DIR` to a protected absolute path outside the repository on each runner. Keep every path component free of symlinks. Each change needs an independent approval for its operation. Keep the prior connection and role usable and serialize all changes to this routine.

1. Set `ANALYTICS_OPERATION=shadow` with a fresh, protected directory path. The installer checks the existing five-input scoped v2 routine, saves its DDL to `prior.sql` and creates a distinct shadow without replacing existing routines or changing views. A successful readback of both definitions produces `prior.json`, which binds the random run ID, live and shadow names, region and checksums. When changing protected runners, transfer the exact bytes of `prior.json` and any `prior.sql` without newline or encoding changes. A new installation records the absence of an earlier routine. Reconcile any incompatible signature or dataset encryption mismatch separately.
2. Test current and candidate client calls against this shadow using the limited read-only fixture below. Review the saved SQL, candidate connection, output and rollback evidence independently. Record the exact SHA-256 of `prior.json` as `ANALYTICS_APPROVAL_SHA256` in the approved promotion. The local `--preflight-promotion` check validates the bundle and regenerated candidate without contacting a provider.
3. Set `ANALYTICS_OPERATION=promote`. The installer checks the approved shadow, the live state and the approved snapshot before retiring unscoped views and switching the routine. A bootstrap uses create-only DDL. Deployment and full release require this approved promotion. Readback must match the approved result.
4. On interruption, preserve the original bundle. With a fresh rollback approval for its digest, set `ANALYTICS_OPERATION=rollback` and use the guarded `analytics` action. This restores the previous definition or removes a verified new installation with no predecessor. It verifies the resulting state and refuses unrelated live changes. A retry after successful rollback makes no further change. Never restore `task_summary` or `daily_activity`. Keep the bundle and shadow for the rollback window, then retire the verified shadow with separate owner approval.

## Staged analytics credential rollover

Keep passwords out of logs, history and evidence.

1. Record the prior connection, login and enabled numeric secret version. [Migration](../setup/migrate.py) sets a reporting password only when it creates the role. An interrupted bootstrap can leave a disabled role. Have the database owner reconcile it before any promotion.
2. Have the database owner provision a separate restricted candidate login inheriting the reporting grants. Explicitly set read-only defaults and bounded timeouts on that login. Verify the absence of elevated privileges, direct subject-table access and write grants. Preserve the original login and secret. A second secret version alone cannot keep two passwords valid on one PostgreSQL login.
3. Use a new `BIGQUERY_CONNECTION_ID` and the approved create-only `analytics-connection` action with `ANALYTICS_OPERATION=shadow`, a distinct `ANALYTICS_CONNECTION_USER` beginning with `reporting_`, a dedicated `ANALYTICS_CONNECTION_SECRET` beginning with `reporting-` and a pinned positive numeric `ANALYTICS_CONNECTION_SECRET_VERSION`. Then install the shadow using that connection. Keep `ANALYTICS_DB_USER` unchanged in the migration job.
4. Exercise the candidate and current client using bounded calls with `job_retry=None`, cache disabled and explicit byte and time ceilings. Require the expected `personal_v1:<timezone>` result for an active synthetic member, zero rows for revoked and cross-tenant requests, and permission denial for writes and direct `public.subjects` reads. Record only resource identifiers, numeric versions and outcomes. Stop before promotion on any failure.
5. Promote the reviewed routine, check readers again and retain both working credentials during the rollback window. Roll back the routine to its previous connection on failure. Verify readers again before retiring either connection, login or secret under separate approval.

## CDC review threshold

The [evaluator](../setup/evaluate_cdc_trigger.py) uses schema 4. It has no activation path. Both creation and verification check every daily observation, the measurement window, aggregate sample count and review chronology. A pending report cannot pass verification. Retain the raw measurement source and signed review separately from the JSON. The SHA-256 covers compact, key-sorted UTF-8 JSON. The independent approval for `cdc-start` binds that checksum and the authorized resources.

- Set `source` to the exact `PROJECT_ID/REGION/ANALYTICS_ALLOYDB_INSTANCE` used by the reporting workload. The verification CLI requires `--expected-source` and [the wrapper](../setup/datastream_setup.sh) supplies the configured value.
- Supply aggregate `p95_seconds`, `p99_seconds`, `read_pool_cpu_percent`, `crud_degradation_percent`, `concurrent_users`, `sample_count` and `sustained_days`. Add a `daily_metrics` array. Each object repeats those fields except `sustained_days` and supplies its own timezone-aware `window_start`. Each row represents 24 hours. Ordered UTC intervals must cover the full window without gaps or overlaps. Require at least 100 samples per row and an aggregate count equal to their sum.
- Every claimed trigger must hold each day for at least seven consecutive days. The thresholds are p95 >5 s, p99 >10 s, read-pool CPU >70%, CRUD degradation >10% and concurrency ≥10. Alternating triggers and transient spikes cannot authorize activation. Counts require integers, measurements must be finite, and p99 cannot be lower than p95.
- Require `window_end ≤ measured_at ≤ reviewed_at ≤ now`, a measurement window ending within the past 24 hours and a separate reviewer. Repackaging or reviewing stale measurements cannot extend their validity. The evaluation CLI accepts `--measured-at` and otherwise uses the window end. Collect fresh measurements when the evidence expires. The threshold only signals a need for review.

## Interrupted stream preparation

[Stream handling](../setup/datastream_setup.sh) inspects the stream before any database preparation. A single explicit `NOT_FOUND` status permits creation. Uncertain status, permission failures and mixed diagnostics stop the operation. [Database preparation](../setup/cdc_database.py) inspects both objects before any writes. A fresh start requires two unused names and no resume inputs. It creates and verifies a dedicated publication and slot. The only permitted table is `public.analytics_export_events`.

For any separately authorized resume, the independent operation record must pin both `CDC_RESUME_RUN_ID` (the original 32-character lowercase hexadecimal owner label) and `CDC_RESUME_LSN` (the inactive slot's current confirmed position). Supply both through the invoking environment outside `.env`. The original publication marker must match the label and slot. The current position must equal the approved position and cannot precede creation. A changed position requires new review. A missing stream cannot turn a resume into a new activation.

Before preparation and again before starting, verify the private source endpoint, database, user, both regional connection profiles, stream identity, owner, state, publication, slot, table scope, destination dataset, merge mode, freshness, rules and backfill. Only `CREATED` and `PAUSED` are eligible. Both preparation and cleanup compare a digest of the approved database scope with the deployed job settings before opening a connection. Verify the full running stream after the change. Keep replication disabled during offline validation.

The script records stream ownership only after successful creation and matching configuration and run-label readback. On failure it deletes only its own confirmed `CREATED` stream. It must read back absence before asking the separately scoped cleanup job to remove the pair. Cleanup rechecks the publication, run ID, inactive slot and exact position and confirms both objects are gone. A pre-existing stream, uncertain result, changed slot, failed deletion or ambiguous readback leaves the operation on **HOLD**. The script reports the stream, publication, slot and run ID for reconciliation.

Logical slots can survive transaction rollback. After any interrupted or uncertain preparation, preserve the job record, inspect the stream, verify ownership against the publication marker and slot inventory, and monitor retained WAL. Obtain independent authorization for manual recovery. Never infer ownership from a name or retry by deleting a pre-existing pair. A process kill may prevent the exit trap from running. Reconcile every incomplete execution before retrying.

See [operation records](CLOUD_AUTHORIZATION.md#operation-records) for approval
scope and [privacy maintenance](PRIVACY_MAINTENANCE.md) for erasure and
restoration controls.
