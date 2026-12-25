# Security policy

**[Live operations are on hold](docs/RELEASE_READINESS.md).** Keep GCP services suspended and billing disabled. Use synthetic data, isolated test environments and denied provider egress. Do not source deployment secrets, dispatch hosted workflows or query providers during [offline validation](docs/RELEASE_ACCEPTANCE.md#local-acceptance-sequence).

## Dependency and release controls

Verify the [development requirements](requirements-dev.txt), including all runtime, deployment and migration dependencies, in a fresh CPython 3.15 environment. Check installed versions, wheel hashes, the installer and any bundled build tools against the approved inputs. Review the exact installed dependency graph against staged advisory records. Do not suppress findings. Missing records, skipped packages, unresolved findings and failed checks block qualification. Recheck the deployed image contents and dependency graph independently of workstation results.

Require a clean reviewed commit, a protected build, four immutable images and their five-line manifest. Verify the complete [stage evidence](docs/ROLLOUT.md), including independent approval digests, probe, restore, load, owner inventory and cleanup. Retain the previous compatible version and [component recovery procedure](docs/RELEASE_AND_RECOVERY.md). A successful check grants no permission to deploy.

## Service boundaries

- Use private invoker IAM in staging and production. Never authorize a request based on host, URL reconstruction or a client-supplied identity header. At the [trusted ingress](docs/IDENTITY.md), strip client-supplied invoker headers, bind the upstream to a fixed private service and preserve the separate end-user bearer. Keep invoker tokens out of browser code.
- Protect Toolbox with Cloud Run IAM. Keep database credentials and administrative interfaces private. The worker has its own identity and a separate dispatch Toolbox image and login. That login must inherit only the required `productivity_dispatch` grants. Keep the worker and both triggers disabled until service-to-service and application-role SQL denials are verified.
- Require owner decisions for authenticated task status changes and deletion of tasks, notes and calendar entries. Proposals expire after five minutes. Recheck the target on approval. A rewrite may invalidate a proposal even if visible text is unchanged. Invalidate pending approvals during recovery.

## Provider and session boundaries

[Invitation acceptance](docs/IDENTITY.md) requires a verified account, fresh matching claims and a live grant. Review provider lookup and claim-writing permissions separately. Keep the claim writer exclusive. Restrict credential endpoints at ingress. Sign-out clears local state. Revoke provider sessions separately when credentials may have been compromised. Inspect [telemetry controls](docs/TELEMETRY.md) before enabling any exporter.

## Personal scope and consent

The application Toolbox binds tenant and creator on personal reads and mutations. Tenant administration does not grant access to another member's personal records. Authenticated calendar creates require a five-minute proposal and an HTTP decision. A changed calendar invalidates a pending approval. A prior approved booking can be replayed with its original operation key without another insert. Review the [booking contract](docs/PERSISTENT_RUNTIME.md) before changing callbacks or grants.

A UUID creation key on `/run` or `/run_sse` covers one task or note per tenant and subject. The receipt contains a fingerprint and original ID. The same key namespace covers one ordered batch at `POST /api/creations`. An explicit key reused for different input is rejected while retained. Reconcile the original effect after the [720-hour retry window](docs/PRIVACY_MAINTENANCE.md). Require an explicit source zone and offset before interpreting a legacy calendar entry. Do not put user content, identity tokens or pseudonymization secrets in diagnostics.

[Single-maintainer staging](docs/MAINTAINER_APPROVAL.md) requires a separate protected request and later written decision, one-use authorization, cost and time limits, and recovery access outside the runner. An administrator can override local controls. Archive evidence separately. Production still requires independent approval. Keep Phase 11 on hold.

## Local configuration and secrets

The ignored `.env` contains protected deployment settings. Keep per-operation approval material and temporary credentials separate. The deployment shell executes it as trusted code. Keep the file and its backups confidential, restrict local access and use only approved encrypted backup storage. Never commit, attach, print or include it in logs, images, build contexts or support requests. Retire local copies securely with the deployment authority.

- On a trusted deployment host, `python setup/init_env.py --project PROJECT_ID` initializes a new configuration. Review every setting before use, including the identity project and registration hook. Use LF line endings. Generate independent passwords for administrator, application, reporting, privacy and CDC roles and a separate pseudonymization key. Never overwrite an active configuration to refresh the template.
- Before deployment, compare private configuration keys with [the template](.env.example). For an existing `.env`, run `python setup/init_env.py --sync` to add missing keys. Review all values privately, replace placeholders and remove duplicate or obsolete entries. Update the protected `CLOUD_DEPLOYMENT_ENV_FILE` for hosted runs before requesting approval.
- Set `APP_MODE=full` for all specialists (the default) or `APP_MODE=analytics_only` for reporting alone. Keep the defaults `ENABLE_BILLABLE_OPERATIONS=false` and `BILLING_ACK=NOT_ACKNOWLEDGED` outside an [approved billing window](docs/CLOUD_AUTHORIZATION.md#operator-actions-and-effects).
- Supply [operation approvals](docs/CLOUD_AUTHORIZATION.md#operation-records), job markers, release bindings, inventory digests and short-lived credentials through independent protected channels. An edited configuration changes its digest and invalidates an approval tied to the old bytes.
- Use least-privilege access to numeric Secret Manager versions for Toolbox and Cloud Run Jobs. Changing the local file alone does not rotate a database login, invalidate an old credential or update a running revision. Coordinate each rotation with the affected database and service owners. Verify the new version before retiring the prior one.
- Existing reporting logins require a [separate credential rollover](docs/REPORTING.md#staged-analytics-credential-rollover) with a second restricted login and reviewed connection. The migration sets a reporting password on role creation only. Changing a pseudonymization key also requires a continuity plan for erasure and reporting.

## Analytics retention

Deleting a task, note or calendar entry removes its operational content. A separate activity ledger excludes free-form content and maintains scoped reporting counts. Treat identifiers and timestamps as sensitive operational metadata. Follow [privacy maintenance](docs/PRIVACY_MAINTENANCE.md) for subject tokenization, tombstones, aggregation and retention. A record deletion alone cannot establish erasure from receipts, backups, downstream copies or restored data.

Exclude synthetic smoke activity from user-facing reporting. Keep analytics federated and [CDC locked](docs/REPORTING.md). Reconcile erasures and access revocations before returning a restored copy to service.

## Lifecycle automation

Keep scheduled lifecycle and privacy activity disabled during suspension. The production cost profile also prohibits scheduled lifecycle automation. The scheduler identity invokes designated lifecycle and privacy jobs. It must remain separate from their execution identities. The lifecycle custom role grants only `alloydb.instances.get` and `alloydb.instances.update`. The job changes activation policy for configured instances. Do not grant it broad database administration or deletion rights. Use [verified suspension](docs/SHUTDOWN.md) to check triggers, service access, capacity and billing separately.
