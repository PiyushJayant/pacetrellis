# Offline rollout and component recovery

**[Live rollout is on hold](RELEASE_READINESS.md).** Every stage requires a [reviewed operation](CLOUD_AUTHORIZATION.md#operation-records), the [owner inventory and cleanup receipt](MONITORING_AND_LOAD_VALIDATION.md#independent-owner-inventory-and-promotion-checks), and a fresh decision for the exact build and percentage.

Use [setup.rollout](../setup/rollout.py) to review one assistant traffic step or one component rollback. It reads local files and nonsecret environment settings. There is no apply mode. Every result includes `execution_authorized=false`, `cloud_accessed=false` and `requires_cloud_approval=true`. Keep the billing gate closed.

The production entry point accepts one independently approved stage at a time. After separate authorization, the form is `bash setup/cloud_operations.sh runtime-promote BUNDLE BUILD_RUN_ID PERCENT`. The stage must be 5, 25 or 100, starting from 0, 5 or 25 respectively. The [stage gate](../setup/rollout_stage_gate.py) calls the same planner, checks the serving generation, readiness, candidate tag, both digests and exact traffic split before and after smoke, and checks the new split after the update. Only the candidate and approved baseline may have routes, including zero-percent tags. The candidate tag is required. The rollback tag must point to the approved baseline and may be absent only before the first 5% step. Reconcile stale tags from another release under separate approval before staging. Preserve the prior revision and its recovery evidence. A failed postcheck means traffic may have moved. Stop, inspect and reconcile before any further operation. There is no cross-command transactional lock, so allow only one traffic writer.

The protected workflow separates probe collection from promotion. Approval must cover the exact bytes of the two records, probe, restore, load and cleanup reports, the independent seed inventory and the selected stage. Obtain evidence before approving a change. Require a fresh approval and observation window for every next stage. Never derive the trusted hashes from workflow inputs.

The protected `runtime-probe` workflow action stores a short-lived restricted artifact for private repositories. Use the approved local collection path when a private artifact cannot be guaranteed. For the separate `runtime-promote` workflow action, the protected values `ROLLOUT_BASELINE_JSON`, `ROLLOUT_CHANGE_JSON`, `ROLLOUT_PROBE_JSON`, `ROLLOUT_RESTORE_JSON`, `ROLLOUT_LOAD_JSON` and `ROLLOUT_CLEANUP_JSON` must be byte-identical to the six reviewed files. Supply the same restricted `LOAD_INVENTORY_JSON` and `LOAD_INVENTORY_SHA256` reviewed for the load run. Supply both independent approval hashes and the selected build run. The direct `promote` command remains limited to demo/lean deployments.

## Prepare a trusted review

1. The release owner obtains the successful protected build record, repository, run ID, commit and image digests from the independent build system. Verify the workflow identity, trusted source, artifact origin and any signatures before accepting a record. Use the five-line `release-manifest.txt` from that build for stage review. Keep it at the checkout root.
2. The recovery owner identifies one previously verified, compatible baseline. Save its record as `baseline.json`. The operator records current state and the requested action in `change.json`. Keep these files in the same local review directory. Preserve all evidence bytes, including line endings. Do not include credentials, user records or raw logs.
3. Supply the lowercase SHA-256 of each file from its **separate protected approval record** in `ROLLOUT_BASELINE_SHA256` and `ROLLOUT_CHANGE_SHA256`. Never derive the trust settings from the submitted files. Matching digests establish byte identity. Independent review establishes who produced the evidence and whether the measurements are trustworthy.
4. Supply the reviewed inputs in the operator process using the table below. Use the verified interpreter. The planner never sources a deployment file.

| Applies to | Required settings |
|---|---|
| All components | `GOOGLE_CLOUD_PROJECT`, `REGION`, `ASSISTANT_SERVICE_NAME`, `TOOLBOX_SERVICE_NAME` and `AR_REPO`. For a deployed worker, provide `WORKER_SERVICE_NAME`, `DISPATCH_SCHEDULER_NAME` and `DISPATCH_QUEUE` even while paused. |
| Reporting and stage review | `BIGQUERY_DATASET` and `BIGQUERY_ANALYTICS_PROCEDURE`. |
| Production stage | `DEFAULT_TIMEZONE`, `MIGRATION_JOB_NAME`, `ALLOYDB_CLUSTER`, `ALLOYDB_INSTANCE`, `DR_RESTORE_CLUSTER` and `DR_RESTORE_INSTANCE`. Include the approved latency and recovery limits. |
| Load and cleanup review for a stage | `LOAD_TEST_TENANT_ID`, `LOAD_TEST_SUBJECT_ID`, `LOAD_TEST_FIXTURE_EVENTS`, `LOAD_TEST_RANGE_DAYS`, `LOAD_INVENTORY_PATH` and `LOAD_INVENTORY_SHA256`. Keep the independently pinned inventory outside the checkout. |

Export the reviewed `LOAD_TEST_P95_LIMIT_SECONDS`, `LOAD_TEST_P99_LIMIT_SECONDS`,
`LOAD_TEST_MAX_ERROR_RATE_PERCENT`, `LOAD_TEST_QUERY_TIMEOUT_SECONDS` and
`LOAD_TEST_MAX_BYTES_BILLED` for the standalone planner. It reads the process
environment. Both the measured contract and the result must meet the stricter
of the configured limits and the [qualification limits](MONITORING_AND_LOAD_VALIDATION.md#load-profiles-and-cleanup).

## Evidence files

JSON is UTF-8 with unique keys, finite numbers and timezone-aware ISO timestamps. Each evidence file must be a regular file of at most 64 KiB. Reject symbolic links and preserve exact bytes. The following fields are required in both records.

| Field | Required value |
|---|---|
| `schema_version`, `evidence_type`, `generated_at` | Integer 1, type `rollout_baseline` or the requested action `stage` / `rollback`, and the review time. Baseline review within 30 days. Observation within one hour and no earlier than the baseline review. |
| `project`, `region`, `component`, `target` | Exact approved scope from the table below. Use one component per directory. |
| `revision`, `image` | For Cloud Run services only. Use a service-prefixed revision and full Artifact Registry URI ending in `@sha256:` and 64 lowercase hex digits. Baseline and observed revisions must differ. |
| `ddl_sha256` | For reporting only. Supply the checksum of the complete federated procedure definition. The two records must identify different definitions. |

Include the following build fields in the baseline and in a stage request. A rollback needs **only the prior build**. It remains available if the candidate failed or candidate evidence is missing.

| Field | Required value |
|---|---|
| `repository`, `workflow` | `PiyushJayant/productivity-intelligence-platform`, `.github/workflows/cloud-validation.yml` |
| `event`, `build_action`, `conclusion` | `workflow_dispatch`, `build` or `full`, `success` |
| `run_id`, `release_sha` | Positive integer and full 40-character lowercase commit SHA |

The change record includes `baseline_sha256` matching the independently approved baseline and `compatible: true` after checking both revisions against the shared schema, permissions and reporting contracts. Include the observed candidate revision and digest for a stage, or the currently affected version for rollback.

## Review the next stage

Place the [probe](../setup/candidate_probe.py), [restore result](../setup/dr_contract.py), [load result](../setup/load_test.py) and [cleanup receipt](../setup/load_inventory.py) alongside `baseline.json` and `change.json` as `probe.json`, `restore.json`, `load.json` and `cleanup.json`. Pin the four reports in the change record with `probe_sha256`, `restore_sha256`, `load_sha256` and `load_cleanup_sha256`. Include `release_manifest_sha256` for the checkout manifest. [Runtime release validation](../setup/runtime_release.py) rechecks the five bounded responses, revision, migration manifest, project, out-of-place restore, RTO and RPO. The load result must identify this commit, project, region, dataset, procedure and reporting timezone. The reviewer rechecks the runner's query limits, inclusive date range and consistency of elapsed time, peak concurrency and reported mean latency. A run crossing midnight may use the previous local end date.

The required progression is **0 → 5 → 25 → 100%**. Record the next `percent`, the exact current two-revision `traffic` map (including a zero for the initial candidate) and one ordered measurement window per completed nonzero stage. For example, a request for 25% contains these additional fields.

```json
{
  "percent": 25,
  "traffic": {"assistant-00001": 95, "assistant-00002": 5},
  "windows": [{
    "percent": 5,
    "started_at": "2030-03-04T10:00:00Z",
    "ended_at": "2030-03-04T10:06:00Z",
    "requests": 120,
    "errors": 0,
    "critical_incidents": 0,
    "p95_ms": 950,
    "p99_ms": 1500
  }]
}
```

The initial 5% request has `windows: []`. The 100% request includes the 5% and 25% windows. All windows must end before or at their review timestamp. Use actual candidate measurements. Count any authorization leak, lost decision, duplicate effect, queue outage or budget violation as a critical incident.

The probe, restore, load and cleanup timestamps must all be at or before
`change.json`'s `generated_at`. The inventory must precede or coincide with
measurement, followed by cleanup. Replacing evidence requires review of the
updated bundle and its hashes. Freshness is checked again at use.

**Required thresholds** apply to each independently approved stage. Refresh probe and load evidence within one hour. Check the [restore age and recovery limits](RELEASE_AND_RECOVERY.md#point-in-time-restore) and [load qualification criteria](MONITORING_AND_LOAD_VALIDATION.md#load-profiles-and-cleanup). Apply any stricter approved limits. Each non-overlapping canary window must fall within the past hour and cover at least five minutes and 100 requests, with zero errors or incidents, p95 at most 2 seconds and p99 at most 5 seconds. Observe the final 100% stage independently.

With the independently verified input values in the PowerShell session, review one step and check its exit status.

```powershell
& $python -m setup.rollout stage --bundle $reviewDirectory --component assistant --commit $candidateSha --run-id $candidateRunId --percent 25
if ($LASTEXITCODE -ne 0) { throw 'Stop and reconcile stage evidence.' }
```

## Review one rollback

A rollback review uses `baseline.json`, `change.json` and, for reporting, `prior.sql`. Set `evidence_type` to `rollback` in the change record. Supply the last verified baseline's SHA and build run ID. This example reviews the worker.

```powershell
& $python -m setup.rollout rollback --bundle $reviewDirectory --component worker --commit $baselineSha --run-id $baselineRunId
if ($LASTEXITCODE -ne 0) { throw 'Stop and reconcile recovery evidence.' }
```

| Component | Exact target and artifact | Additional recovery checks |
|---|---|---|
| `assistant` | Assistant service, assistant image | Verify the previous revision and its rollback tag before independently approved recovery. |
| `worker` | Dedicated worker service, assistant image | Require `scheduler_paused: true`, `queue_paused: true`, `in_flight: 0`. Verify worker entry point and private caller identities. |
| `toolbox` | Application Toolbox service, same-named image | Check application grants and that the assistant still cannot invoke dispatch operations. |
| `dispatch-toolbox` | Toolbox service name with `-dispatch`, same-named image | Require the same pause and drain fields as the worker. Confirm the isolated dispatch role. |
| `reporting` | `project.dataset.procedure`, approved federated SQL | Include exact UTF-8 `prior.sql` bytes for the named procedure. Confirm its digest, review all SQL, and compare personal and cross-subject results on an isolated copy. |

Reject any target mismatch, stale report, unexpected traffic split or missing approval. A valid plan identifies the selected target and lists the other components left unchanged. Recheck actual state before any separately approved action. Traffic recovery leaves shared SQL history, persisted writes, queues and other services intact. Keep triggers paused until job IDs, leases and decisions reconcile. The planner never reverses migrations, runs SQL, changes CDC, replays jobs or issues cloud commands. [Synthetic regression tests](../tests/test_rollout.py) exercise each target and failure boundary.
