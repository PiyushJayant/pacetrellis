# Release and recovery

**[Live operations are on hold](RELEASE_READINESS.md).** Use local files,
synthetic identities and simulated providers for [offline acceptance](RELEASE_ACCEPTANCE.md).
Each provider action, including inspection, requires separate
[cloud authorization](CLOUD_AUTHORIZATION.md#operation-records). Keep private
evidence outside the checkout except for the ignored release manifest.

## Verify release inputs

Verify one clean source commit and one protected build record for that commit. The [build logic](../setup/deploy.sh) archives the exact commit for all four builds. Its five-line `release-manifest.txt` contains the commit, assistant image, application Toolbox image, migration image and dispatch Toolbox image in that order. Require full digest references and the exact five LF-terminated lines produced by the build. Deployment, [runtime probes](../setup/candidate_probe.py) and release checks reject symbolic links, CRLF, a missing final LF and trailing data, even if a supplied hash matches.

The offline validator requires the exact approved repository-root `release-manifest.txt`, the two schema 2 reports, a full commit SHA and the expected revision. Set `EVIDENCE_DIR` to the protected folder containing the probe and restore reports outside the checkout. Export the reviewed nonsecret configuration for `GOOGLE_CLOUD_PROJECT`, `REGION`, `AR_REPO`, `ASSISTANT_SERVICE_NAME`, `TOOLBOX_SERVICE_NAME`, `MIGRATION_JOB_NAME`, `ALLOYDB_CLUSTER`, `ALLOYDB_INSTANCE`, `DR_RESTORE_CLUSTER`, `DR_RESTORE_INSTANCE` and any stricter latency or recovery limits. The release validator rejects missing or mismatched inputs. [runtime_release.py](../setup/runtime_release.py) performs no network requests.

```bash
python -m setup.runtime_release --probe "${EVIDENCE_DIR:?}/runtime-probe.json" \
  --restore "${EVIDENCE_DIR:?}/runtime-restore.json" \
  --commit "$(git rev-parse HEAD)" --revision "$EXPECTED_REVISION"
```

This command checks the probe and restore records only. Check its exit code. A pass does not authorize execution or validate the separate stage, load, inventory and cleanup records. Use only synthetic records during offline rehearsal.

## First installation and upgrades

These are rehearsal requirements for a separately approved window. Apply the [operation controls](CLOUD_AUTHORIZATION.md) to every provider action. Follow the [first installation order](OPERATOR_CHECKLIST.md#first-installation-order) when the build repository does not yet exist.

| Situation | Required decision |
|---|---|
| No known baseline | Stop ordinary deployment. A failed lookup cannot prove absence. Only a successful project- and region-scoped inventory showing no assistant permits review of a separate `bootstrap-assistant` operation. |
| Private first installation | Require private staging or production, full mode, Identity Platform, zero assistant minimum, a verified release manifest, pinned secrets, prepared schema and private Toolbox. The first revision receives 100% immediately. Verify invoker IAM, absence of public grants, candidate digest and that the initial revision is the serving baseline. Independently verify smoke and access before use. |
| Existing private service | Require one known ready revision serving 100%, the expected service name, a current observed generation and a complete traffic inventory before `assistant`, `deploy` or `full`. Record its revision and immutable image. The candidate starts at zero ordinary traffic. Recheck the same serving baseline and private IAM policy before and after staging. Verify that anonymous requests to the candidate health endpoint are denied before authenticated smoke. Stop on a disabled invoker check or any public binding. Preserve the baseline for rollback. |
| Interrupted or ambiguous change | Stop automated retries. Reconcile actual resource identities, SQL history, reader compatibility, pinned credentials, grants and serving state before approving recovery. Remove only verified run-owned temporary resources. |

Verify both the serving and candidate clients against the shared schema, Toolbox manifests, reporting procedure and job contracts before a change. A [deployment](../setup/deploy.sh) resumes AlloyDB, migrates and updates the application Toolbox and reporting routine before staging the assistant. These shared effects can reach the serving revision immediately. The dispatch Toolbox and worker require their own reviewed deployment, private identities and cross-service denials. Keep dispatch and both triggers off. Rehearse [credential rollover and reporting recovery](REPORTING.md) without retiring the previous connection early.

### Database replay

For a populated installation, recover the approved database and login names,
tenant IDs, secret versions and existing worker inventory before migration.
Changing a default name cannot move data. The job refuses to create the new
default database when it finds the earlier default on the same cluster.
Verify any custom names separately. Stop on an uncertain ownership mapping.

The [runner](../setup/migration_runner.py) takes both release families' locks
and uses the recorded baseline to select one complete SQL history. Blank
installations use PaceTrellis. For the `6e1d550` history it reproduces the
38 original templates and checks the complete archived manifest before role
or model substitution. Only the two documented comment-only checksum pairs
for 0001 and 0004 are accepted as earlier variants. Mixed histories, gaps,
unknown versions, conflicting grants or provenance, and drift block migration.
Keep the original checksums and timestamps. Never replay an installed prefix.
Any new SQL suffix needs an explicit compatibility review for both histories.

For the original schema, retain its topic objects, subject records, note
binding and `productivity_dispatch` group. New installations use
`pacetrellis_dispatch`. Require direct grants to the existing service roles
and use the verified `dispatch_role` from the migration evidence when
reviewing worker access. Record the schema `lineage`, the release template
digest `manifest_sha256` used by release checks and the actual ordered
`installed_manifest_sha256` separately. Compare the installed digest to
the inventory for that history. The [database rehearsals](../tests/test_migrate_config.py)
exercise populated 0022, 0034 and 0038 upgrades and replay with the original
application login. Confirm both clients and the dispatch permission boundary
in isolated staging before serving.

The [migration job](../setup/migrate.py) creates new roles with login disabled.
Only the application, reporting, privacy and CDC accounts created by that run
receive passwords and login access after the checks pass. Replay preserves
existing passwords and login state even if a secret version changed. Review
rotation, reactivation and interrupted account creation separately. Verify
that the serving clients can still connect before any traffic change.

A fresh baseline records the embedding endpoint, model and vector width on
`public.notes.embedding`. Before changing roles, an upgrade checks that
binding, vector type, installed note commands and grants against the applied
migration versions. A matching width alone cannot establish compatibility.
Stop on an unmarked or mismatched database, including populated version 0038.
Do not stamp existing vectors with an assumed model. Establish their origin
independently and review any forward migration and re-embedding separately.

## Point-in-time restore

Rehearse against synthetic records offline. A live drill requires a separately
approved out-of-place target and distinct cleanup authority. Keep the worker
disconnected. Record a marker before the drill and verify its presence, row
counts, elapsed recovery time and actual lost-write interval after restoration.
Reconcile ownership, [erasures and revocations](PRIVACY_MAINTENANCE.md#reconciliation-after-an-isolated-restore),
job generations, leases, bookings and receipts before serving.

Preserve the reviewed project, region, source and target instance and cluster names. Supply `DR_RESULT_OPERATION=pitr_restore`, `DR_OPERATION_ID`, `DR_MEASURED_RTO_SECONDS`, `DR_MEASURED_RPO_SECONDS` and `DR_RECOVERY_VERIFIED=true` only after independent verification. The script sources the checkout configuration. Use a disposable synthetic copy for rehearsals. Invoke [dr_contract.py](../setup/dr_contract.py) through `bash setup/dr_drill.sh evidence "$(git rev-parse HEAD)"` with a fresh protected `DR_EVIDENCE_PATH`. Require a passing schema 2 report within 30 days, recovery time at most 900 seconds and recovery point at most 300 seconds. Apply stricter configured limits. HA timing alone cannot qualify.

## Production promotion and rollback

1. Complete the [staging and production checks](OPERATOR_CHECKLIST.md#separate-staging-from-production).
   Stage the compatible build without ordinary traffic. Use a private
   invoker and a separate authenticated synthetic user. Keep existing
   credentials and the verified baseline available for rollback.
2. Collect [probe and load evidence](MONITORING_AND_LOAD_VALIDATION.md)
   under their own approvals. Verify alert delivery, cost and
   [export privacy](TELEMETRY.md) independently.
3. Bind the [stage bundle](ROLLOUT.md#review-the-next-stage) and separately
   reviewed load inventory to one release. Require exact source, migration
   and image digests. Recheck the serving state before and after smoke and
   the observed traffic split after each change. Staging cannot promote.
4. If the postcheck fails, assume traffic may have moved. Freeze changes.
   For an approved reversal, verify the prior tagged target before the write
   and a ready service with all traffic on that target afterward. Stop on
   stale or conflicting readback. Use [component recovery](ROLLOUT.md#review-one-rollback)
   for the worker, both Toolboxes and reporting. Reconcile writes, receipts,
   leases, IAM and queues separately. Never reverse migrations by editing applied SQL.

## Shutdown and escalation

Apply the [window deadline and escalation rules](OPERATOR_CHECKLIST.md#evidence-and-closeout)
even if the runner disappears. Automatic suspension at the end of `full`
can be interrupted or never reached.

Follow [verified suspension](SHUTDOWN.md) for ordered drain, readback, retained costs and billing closeout. Treat uncertain readback as an open incident. Use [full platform teardown](TEARDOWN_INVENTORY.md) only for a separately approved destructive operation. A failed drill, abandoned bootstrap or expired test window authorizes no bulk deletion.
