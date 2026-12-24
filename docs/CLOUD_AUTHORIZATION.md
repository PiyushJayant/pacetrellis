# Cloud authorization

**[Live operations are on hold](RELEASE_READINESS.md).** Use the [operator checklist](OPERATOR_CHECKLIST.md) to review scope and independent approvals before any provider access.

## Offline review

Use synthetic configurations, test doubles and denied provider egress. Never source deployment secrets, sign in, query provider state or dispatch a workflow. The shell wrapper loads the checkout's `.env` even for help and plans. Exercise `plan`, `cdc-plan`, `monitoring-plan` and `dr-plan` only in a disposable fixture with synthetic values. They render local checks without provider authorization. For the five-read plans use `python -m setup.runtime_probe` and `python -m setup.staging_probe` without execution flags. Their offline results must report `passed=false` and no cloud access.

The [protected workflow](../.github/workflows/cloud-validation.yml) accepts a restricted list of actions. Hosted `monitoring-plan` and `dr-plan` skip Google authentication and SDK setup. They still use a runner and materialize protected configuration. Keep the workflow undispatched during suspension.

## Operation records

For each provider action, an independent reviewer approves one exact scope. Neither a successful guard check nor a stored approval alone opens a live window. The [guard](../setup/cloud_guard.py) binds the action to the clean checkout, operator and configuration. It rejects missing, duplicate, unexpected, stale or modified fields. Retire the approval after use. Keep records and inventories private.

1. On a trusted POSIX control host, an administrator places the approved JSON bytes under `/etc/productivity-intelligence/approvals/<sha256>.json`. Use real root-owned directories and a regular root-owned file of at most 64 KiB, all without group or other write access. Restrict reads to the authorized operator group. Supply `CLOUD_APPROVAL_SHA256` separately. The operator must be a nonroot POSIX user. Native Windows can run offline checks only.
2. Protect the reviewed branch, workflow, runner privileges and secret administration independently. The `billing-enabled-production` environment supplies `CLOUD_DEPLOYMENT_ENV_FILE` for all hosted actions. Each non-plan action also requires the reviewed `CLOUD_APPROVAL_JSON` and the independently controlled `CLOUD_APPROVAL_SHA256`. The workflow verifies the record before using `GCP_WORKLOAD_IDENTITY_PROVIDER` and `GCP_DEPLOY_SERVICE_ACCOUNT` for Workload Identity Federation. The triggering actor must match the original actor.
3. [Check the deployment settings](../SECURITY.md#local-configuration-and-secrets) before approval. The [deployment shell](../setup/common.sh) rejects configuration overrides of protected wrapper markers, rollout digests, load and teardown inventory bindings, job scope, release identity and probe tokens. Review configuration-bound inputs such as CDC evidence against the exact approved configuration digest. Treat the protected shell configuration and executable paths as trusted code. Keep the approval store beyond the operator's write access. The check relies on IAM and independent control of the host and runner.

| Fields | Required value |
|---|---|
| `schema`, `release`, `config_sha256` | `operation/v1`, exact 40-character clean Git HEAD, SHA-256 of the protected configuration bytes. |
| `operator`, `reviewer` | Exact local login or `login+actor` for Actions, and a distinct reviewer. |
| `action`, `target` | Exact command. Use the prior revision, erasure UUID, `start/end`, or `build_run_id/percent` where applicable. Otherwise the empty string. |
| `resources` | Exact nonempty `RESOURCE_KEYS` and every populated `OPTIONAL_KEYS` value from [cloud_guard.py](../setup/cloud_guard.py), including project, region, environment, services, reporting targets, evidence paths and digests. Include the private staging metadata and the SHA-256 of each short-lived staging token as `user_sha256` and `invoker_sha256` for `staging-probe`. |
| `issued_at`, `expires_at` | Timezone-aware ISO timestamps covering the current instant, at most 24 hours apart. Retire the record after the approved action. Stop at expiry or any failed gate. |
| `currency`, `spend_cap_minor`, `stop_at_minor` | Three-letter currency matching the budget. Positive integer minor units with the stop threshold at or below the cap. Use zero for both amounts for the separately approved `suspend` and `cost-status` paths. Those two actions require no billing activation. |
| `rollback_target`, `cleanup_owner`, `cleanup_authority`, `billing_disablement_owner` | Named recovery target and accountable identities. An independent operator tracks spend, timeout, rollback and billing disablement. The guard does not meter spend or provide a watchdog. |

### Identity resources

For `assistant`, `bootstrap-assistant`, `deploy`, `full` and `provision`, include
`AUTH_MODE`, `APP_MODE`, `ASSISTANT_SA_NAME` and the exact service account email
in `identity_runtime_account`. The assistant cannot reuse the application
Toolbox, migration, privacy, lifecycle or scheduler account. Bind
`identity_runtime_capabilities` to the [required access](IDENTITY.md#identity-platform-access-by-mode).

| Configuration | Exact capability value |
|---|---|
| Authentication disabled | `none` |
| Identity Platform without password exchange | `accounts:lookup` |
| Full Identity Platform with password exchange | `accounts:lookup,accounts:update`. Include `IDENTITY_PLATFORM_WEB_API_KEY_SECRET` by name only. |

For these authenticated actions and `identity`, include `IDENTITY_PLATFORM_PROJECT_ID`
matching the approved project, `IDENTITY_PLATFORM_TENANT_ID` (empty for project
accounts), `IDENTITY_TENANT_CLAIM` and `IDENTITY_ROLE_CLAIM`. Private deployments
require controlled registration and full mode requires a web key secret.

Include `AUTH_MODE` for `identity` and `migrate`. Authenticated migration also
binds the identity project and provider realm. For `identity` and authenticated
`migrate`, `deploy` and `full`, include `DEFAULT_TENANT_ID` and
`identity_bootstrap_subject_sha256`, the lowercase SHA-256 of the exact UTF-8
bootstrap UID. Keep the UID and key material out of approvals. Review the
bootstrap operator's policy and account updates separately from runtime IAM.

## Operator actions and effects

For billing-dependent operations, pair `ENVIRONMENT` and `COST_PROFILE` exactly.
If either selects production, both must be `production`. If either selects
staging, both must be `staging`. Use lowercase values. Other environments use
`demo` or `lean` cost profiles. A mismatched pair blocks deployment before a
provider lookup. Preserve separate zero-spend authorization for `suspend` and
`cost-status` even when a deployment profile is invalid.

Use [cloud_operations.sh](../setup/cloud_operations.sh) for billing-dependent actions during an approved live window. The wrapper requires `ENABLE_BILLABLE_OPERATIONS=true` and `BILLING_ACK=I_ACKNOWLEDGE_GCP_CHARGES`. It validates configuration and the operation record before billing and active-project lookups. Only after confirming the active project and billing status does the wrapper set `CLOUD_OPERATION_ACTIVE`, `CLOUD_APPROVED_PROJECT` and `CLOUD_APPROVED_ACTION`. It binds `CLOUD_OPERATION_TARGET` to the requested resource or stage when required. Shell and Python children recheck authorization. The two [emergency actions](SHUTDOWN.md) below have separate gates. The production cost profile requires regional AlloyDB, at least two vCPUs, configured notification channels and scheduled lifecycle automation disabled.

| Action | Identity, scope and effects |
|---|---|
| `preflight`, `cdc-status`, `monitoring-validate` | The operator or authorized deployer reads project access, stream state or monitoring inventory. Even read-only checks require a live window. |
| `runtime-probe`, `staging-probe` | The approved operator supplies separate invoker and user credentials. Use a new private output path outside the checkout or the probe's own ignored default. Paths are checked before billing and reserved exclusively before service reads. Follow the [probe requirements](MONITORING_AND_LOAD_VALIDATION.md#candidate-probes). |
| `identity`, `provision`, `security` | The authorized operator configures Identity Platform in the matching project, infrastructure, service identities, KMS or perimeter controls. Enforced perimeter changes need `VPC_SC_ENFORCEMENT_ACK`. |
| `build`, `migrate`, `toolbox`, `assistant`, `bootstrap-assistant`, `lifecycle`, `privacy` | The deployer builds a clean commit and writes the five-line manifest. Component deployments require that verified manifest. Migration resumes AlloyDB and runs the privileged migration job. [Bootstrap](RELEASE_AND_RECOVERY.md#first-installation-and-upgrades) requires proven absence. |
| `analytics-connection`, `analytics`, `native` | Use the [reporting protocol](REPORTING.md) for a separate create-only credential change or a reviewed routine change. Keep the native backend locked. |
| `deploy`, `full` | Both require approved analytics promotion and a reviewed prior snapshot. Deployment resumes AlloyDB, migrates, updates the application Toolbox and reporting, stages the assistant and configures maintenance. `full` also provisions, configures identity when selected, builds, verifies, optionally configures monitoring and can promote demo or lean traffic. Staging and production stop short of promotion. |
| `verify`, `promote`, `runtime-promote`, `rollback REVISION` | Verification can write synthetic records. Identity Platform smoke requires a fresh `SMOKE_ID_TOKEN`, including for `full`. The deployer obtains a private invoker token for the canonical service audience and checks the tagged target again. Only demo and lean profiles allow direct `promote`. Staging cannot promote. Production requires the [stage gate](ROLLOUT.md). Staging and production rollbacks require separate approval and a tagged baseline. |
| `resume`, `monitoring-apply` | Resume changes database and service capacity. It can restore public access outside private profiles, restart configured maintenance schedules and apply monitoring. Monitoring apply mutates the reviewed resources. |
| `privacy-erase REQUEST_UUID` | The operator confirms `ERASE_REQUEST_<uuid>` for one irreversible erasure. The privacy job receives a per-execution scope. |
| `load`, `dr-ha`, `dr-pitr`, `dr-cleanup` | Load needs the [independent owner inventory](MONITORING_AND_LOAD_VALIDATION.md#independent-owner-inventory-and-promotion-checks). Each drill needs its own `DR_CONFIRM` value from [dr_drill.sh](../setup/dr_drill.sh). Restore out of place to an absent target ending in `-dr-restore`. Approve its deletion separately. |
| `cdc-provision`, `cdc-start`, `cdc-pause`, `cdc-reconcile` | Keep CDC locked. Any exceptional decision requires [separate evidence and acknowledgements](REPORTING.md) for Datastream, publication, slot and reconciliation. |
| `cleanup` | Full teardown only. Require [reviewed ownership and exact inventory](TEARDOWN_INVENTORY.md), preflight and interactive project confirmation. Incomplete or uncertain readback returns failure. |
| `deploy.sh suspend`, `deploy.sh cost-status` | Each requires its own zero-spend operation record and project access. Neither requires billing activation. See [verified suspension](SHUTDOWN.md) for drain evidence, service restrictions and billing closeout. |

## Job and workflow scope

Cloud Run Jobs use distinct migration, lifecycle and privacy identities. The [job guard](../setup/job_guard.py) checks the project ID, job and `APPROVED_JOB_SCOPE=<project>/<job>/<action>` before client initialization. The execution name must match the job followed by a hyphen and a single nonempty execution suffix. Database jobs must use a project-matching AlloyDB instance URI. Scope migration, CDC preparation and cleanup, retention, `erase/<uuid>`, resume and suspension separately. Use per-execution overrides for CDC and erasure. Never copy operator billing flags into jobs.

The hosted workflow checks the requested action and stage first. For `migrate`, `deploy`, `verify`, `promote`, `runtime-probe` and `runtime-promote` it requires a successful protected build for the exact commit. The workflow checks its own file path and the exact title `Cloud validation build at <sha>` or `Cloud validation full at <sha>`. A hosted probe requires a private repository. Rollout digests and records come from the protected environment. No candidate artifact or workflow input may supply the independent approvals. Check environment protections, operator identity and WIF grants before any authorized use.

For hosted `deploy` and `full` only, set `ANALYTICS_PRIOR_JSON` to the exact bytes of the [reviewed reporting snapshot](REPORTING.md#shadow-promotion-and-rollback) in `prior.json`. Supply its independently approved SHA-256 as `ANALYTICS_APPROVAL_SHA256`. If the snapshot records an existing routine, set `ANALYTICS_PRIOR_SQL` to the exact contents of `prior.sql`, including the final newline. Leave it unset for a first installation.

## Offline denial checks

- [Operator gates](../tests/test_operator_gates.py), [operation records](../tests/test_operation_record.py) and [shell fixtures](../tests/test_cloud_operation_gates.py) exercise configuration drift, billing and project mismatch, missing tools, credentials, invalid records, public access and emergency failure.
- [Job scope tests](../tests/test_job_guard.py) reject missing or substituted execution identities and projects. [Workflow tests](../tests/test_cloud_workflow.py) check secret provenance and plan exclusions.
- [Deployment fixtures](../tests/test_release_handoff.py) and [cleanup fixtures](../tests/test_platform_teardown.py) exercise manifest binding and fail-closed teardown. Simulated POSIX metadata cannot verify the real approval store or establish independent sign-off.
