# Runtime release runbook

**Phase 11 is locked.** Keep GCP services suspended and billing disabled. Live actions require separate independent approval. Use the [release plan](IMPLEMENTATION_PHASES.md) for sequencing and [release readiness](RELEASE_READINESS.md) for evidence. Product behavior is documented in [persistent runtime](PERSISTENT_RUNTIME.md) and the [console guide](CONSOLE.md).

## Try one synthetic goal

During offline validation use browser fixtures, a synthetic member, local test data and a fake identity provider. Exercise the authenticated full-mode console journey. Live sign-in, provider calls and real user data are outside this rehearsal.

1. Create a [task goal](PERSISTENT_TASKS.md) from two owned lesson tasks selected with **Browse open tasks** or by ID. Keep one incomplete. Open the goal in the console.
2. Request a review. API clients start with `POST /api/reviews` and a UUID `Idempotency-Key`, then call `POST /api/reviews/{review_id}/advance`. Both branches must record observations before a recommendation is published. Read the review after an uncertain response.
3. Preview a study plan. `POST /api/learning/plan` accepts `goal_id`, `minutes_per_task` (15–180) and `daily_limit` (1–8). The horizon ends at the earlier of the deadline and the 30-day local window. The preview makes no calendar write. Select **Propose this slot**. Check the UTC instant, displayed timezone, duration and title in the inbox. Use **Book event** to approve or **Decline** to discard. A changed calendar or expired proposal requires a new preview.
4. Request a specialist task status change. Check the exact target IDs in `GET /api/approvals`. Approve or decline the proposal once with a fresh key. Reuse the same key for a lost response. Specialist deletions and status changes use this flow. The [booking API](../productivity_intelligence/booking_api.py) handles calendar creates. Authenticated task and note creation supports a single effect per explicit UUID request key. Goal completion has its own decision protocol.
5. Search notes through `POST /api/context/search`. Lexical search is the default. Semantic search needs both `semantic=true` in the request and `ENABLE_CONTEXT_EMBEDDINGS=true` on the service. The supervisor evidence tool uses lexical matches. The Notes specialist also exposes semantic search and embeds notes at creation. Excerpts included in ADK events may persist until history expires or is erased.

## Validate offline

Follow the [local acceptance sequence](IMPLEMENTATION_PHASES.md#local-acceptance-sequence) for CPython 3.15, separate 3.11–3.14 compatibility checks, fixture ownership, the complete regression suite and cleanup. Review the [image and recovery checks](PHASE_10_RELEASE_SHUTDOWN.md#offline-acceptance) on the same commit. Plan mode on either probe must show `cloud_accessed=false` and `passed=false`.

Run the offline release validator only with the exact approved repository-root `release-manifest.txt`, the two schema 2 reports, a full commit SHA, and the expected revision. Export the reviewed nonsecret configuration for `GOOGLE_CLOUD_PROJECT`, `REGION`, `AR_REPO`, `ASSISTANT_SERVICE_NAME`, `TOOLBOX_SERVICE_NAME`, `MIGRATION_JOB_NAME`, `ALLOYDB_CLUSTER`, `ALLOYDB_INSTANCE`, `DR_RESTORE_CLUSTER`, `DR_RESTORE_INSTANCE` and any stricter latency or recovery limits. The release validator rejects missing or mismatched inputs. [runtime_release.py](../setup/runtime_release.py) performs no network requests.

```bash
python -m setup.runtime_release --probe runtime-probe.json --restore runtime-restore.json \
  --commit "$(git rev-parse HEAD)" --revision "$EXPECTED_REVISION"
```

This command checks the probe and restore records only. Check its exit code. A pass does not authorize execution or validate the separate stage, load, inventory and cleanup records. Use only synthetic records during offline rehearsal.

## Operator release sequence

These steps describe separate, future approvals under the [operator checklist](OPERATOR_CHECKLIST.md). Guard each operation with its own [reviewed scope](PHASE_5_AUTH_CONTROLS.md#operation-records). Preserve private evidence outside the checkout, apart from the required ignored release manifest. Independently verify build provenance and measurements.

1. **Establish the baseline.** Determine the [bootstrap or upgrade path](PHASE_10_RELEASE_SHUTDOWN.md#first-installation-and-upgrades). Keep the worker and triggers off. Before enabling the worker, verify a dedicated login with only the dispatch grants, pinned secret, private Toolbox and denial of cross-service access in both directions.
2. **Stage a compatible candidate.** Verify shared dependencies before migration. Preserve the serving revision, its rollback tag, previous reporting definition and working credentials. Require private ingress and an authenticated synthetic user. Test access revocation, changed proposals, uncertain responses, working hours in representative time zones, keyboard navigation, sign-out and session expiry. Review retrieval quality, cost and provider data handling before enabling embeddings.
3. **Measure recovery.** For an out-of-place point-in-time restore, record a marker before the drill. Verify row counts, recovery marker, elapsed recovery and lost-write interval after restoration. Reconcile ownership, erasure, revocation, job generations, leases, bookings and receipts before serving. Keep the worker disconnected.
4. **Record the restore.** Preserve the reviewed project, region, source and target instance and cluster names. Supply `DR_RESULT_OPERATION=pitr_restore`, `DR_OPERATION_ID`, `DR_MEASURED_RTO_SECONDS`, `DR_MEASURED_RPO_SECONDS` and `DR_RECOVERY_VERIFIED=true` only after independent verification. Use [dr_contract.py](../setup/dr_contract.py) through `bash setup/dr_drill.sh evidence "$(git rev-parse HEAD)"` with a fresh protected `DR_EVIDENCE_PATH`. Require a passing schema 2 report within 30 days, recovery time at most 900 seconds and recovery point at most 300 seconds. Apply stricter configured limits. HA timing alone cannot qualify.
5. **Collect measurements.** Follow the [probe and load protocol](PHASE_9_MONITORING_EVIDENCE.md). Confirm staging isolation, private caller and user identity, the production revision before and after all reads, and release and migration digests. Verify alert delivery and [export privacy](TELEMETRY.md) separately.
6. **Review one traffic change.** Follow the [stage procedure](ROLLOUT.md) for 5%, 25% and 100% in order. Observe the last stage too. Record period, revision, workload, request errors, approval latency, queue age, duplicate effects, model costs and alert delivery. Stop on drift, disclosure, lost decisions, duplicate effects or budget violations. Preserve rollback targets.
7. **Recover or close.** Pause the scanner and queue, drain active work and reconcile leases. Reversing traffic leaves shared effects intact. Review each [component rollback](ROLLOUT.md#review-one-rollback) separately. Complete [verified suspension](SHUTDOWN.md) and independent billing readback even on failure. Turn missed failures into regression fixtures before retrying.
