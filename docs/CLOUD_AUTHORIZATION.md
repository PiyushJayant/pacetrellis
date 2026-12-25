# Cloud authorization

**[Live operations are on hold](RELEASE_READINESS.md).** Use the [operator checklist](OPERATOR_CHECKLIST.md) to review scope and approvals before any provider access.

## Offline review

Use synthetic configurations, test doubles and denied provider egress. Never source deployment secrets, sign in, query provider state or dispatch a workflow. The shell wrapper loads the checkout's `.env` even for help and plans. Exercise `plan`, `cdc-plan`, `monitoring-plan` and `dr-plan` only in a disposable fixture with synthetic values. They render local checks without provider authorization. For the five-read plans use `python -m setup.candidate_probe` and `python -m setup.staging_probe` without execution flags. Their offline results must report `passed=false` and no cloud access.

The [protected workflow](../.github/workflows/cloud-validation.yml) accepts a restricted list of actions. Hosted `monitoring-plan` and `dr-plan` skip Google authentication and SDK setup. They still use a runner and materialize protected configuration. Keep the workflow undispatched during suspension.

The shell maps `GOOGLE_CLOUD_PROJECT` to `PROJECT_ID` and
`GOOGLE_CLOUD_LOCATION` to `VERTEX_LOCATION`. Vertex AI can use `global`
while `REGION` specifies the regional infrastructure location.

## Initializing an empty project

Use `python -m setup.init_env --project PROJECT_ID` with the intended project ID.
Initialization creates five independent local database passwords, a pseudonymization
key and four UUIDs for the tenant, demo subject and two load-test identities.
The project and identity service use the same project ID. No cloud operation runs.
An existing private file is protected unless you supply `--force`. That option
replaces local credentials and IDs. It cannot reset a database or synchronize
remote secrets. Use the fresh profile only for a new installation.

Review [model and cost defaults](QUOTAS.md) and run `python -m setup.init_env --check-demo`.
Leave billing disabled and the owner and registration hook pending for offline work.

## Repairing a private demo offline

Run these commands from the repository root with the release interpreter.
They read the local file as literal assignments and do not call cloud services.
Use the first command on its own for a read-only check.

~~~sh
python -m setup.init_env --check-demo
python -m setup.init_env --migrate-demo
python -m setup.init_env --check-demo
~~~

Use migration only for an existing local demo after reviewing the mapping below.
Both profiles must explicitly say `demo`. Keep Identity Platform and controlled registration
enabled, the analytics backend federated, AlloyDB activation at `NEVER` and both service
minimums at zero. Leave scheduling, workflow dispatch, uptime checks and Datastream off.
The migration resets all acknowledgments and disables billable operations. It
preserves independent database passwords and existing pseudonymization keys.
If the key is missing, empty or still the template value, it generates a local key.
Recover the previous key first if existing pseudonyms must remain stable.

The migration preserves comments and explicit overrides, appends missing defaults
and gives colliding load fixtures dedicated UUIDs. It replaces the retired native
table default only for the original source schema and table. Check any external
use of `BIGQUERY_MCP_URL` before retiring it. Duplicate assignments, conflicting
renames, unrecognized keys and shell expressions stop migration before replacement.
Each successful write replaces the private file atomically. A repeated migration
leaves an unchanged file alone. Use `--sync` for append-only updates.

A successful local check can still report outstanding deployment requirements.
Supply `BOOTSTRAP_IDP_SUBJECT` and `IDENTITY_BEFORE_CREATE_URL` privately only after
verifying the owner and the HTTPS registration hook. The offline check validates
their syntax only. Deployment preflight and per-operation decisions still apply.
Keep the CDC host and evidence fields inactive until a separate CDC review.

## Reviewing configuration changes

Use [the template](../.env.example) to review a protected copy before an
approved operation. The [initializer](../setup/init_env.py) stops a sync
when a previous key would be replaced by a default. Review each rename,
keep billing disabled, and obtain new approval for any changed configuration.

| Previous setting | Current setting | Review |
|---|---|---|
| `LIFECYCLE_JOB_NAME` | `LIFECYCLE_JOB_PREFIX` | Keep the prefix. Review the final resume and suspend names. |
| `ALLOYDB_USER` | `APP_DB_USER` | Keep the application login and `APP_DB_PASSWORD`. Only Toolbox receives `ALLOYDB_USER` and `ALLOYDB_PASSWORD`. |
| `STRUCTURED_LOGGING` | `ENABLE_STRUCTURED_LOGGING` | Use lowercase `true` or `false` for all switches. |
| `IDENTITY_CONTROLLED_REGISTRATION` | `ENABLE_IDENTITY_CONTROLLED_REGISTRATION` | Keep registration controls enabled for private profiles. |
| `ENABLE_BILLABLE_PHASE` | `ENABLE_BILLABLE_OPERATIONS` | Always reset to `false` and leave billing unacknowledged. |
| `DR_CONFIRM` | `DR_OPERATION_ACK` | Reset to `NOT_ACKNOWLEDGED`. A new drill requires its own approval. |
| `ASSISTANT_TIMEOUT`, `TOOLBOX_TIMEOUT`, `MIGRATION_TIMEOUT` | `ASSISTANT_TIMEOUT_SECONDS`, `TOOLBOX_TIMEOUT_SECONDS`, `MIGRATION_TIMEOUT_SECONDS` | Preserve whole seconds without a suffix. |
| `UPTIME_CHECK_PERIOD` | `UPTIME_CHECK_PERIOD_MINUTES` | Keep the period in minutes. Five minutes renders as `300s`. |
| `MONITORING_ALLOYDB_CPU_THRESHOLD` | `MONITORING_ALLOYDB_CPU_THRESHOLD_PERCENT` | Use 1 through 100. |
| `MONITORING_5XX_RATE_THRESHOLD` | `MONITORING_5XX_REQUESTS_PER_SECOND_THRESHOLD` | Use a nonnegative rate. Load testing has its own error percentage. |
| `BUDGET_THRESHOLDS` | `BUDGET_THRESHOLD_FRACTIONS` | Keep the comma-separated fractions between 0 and 1. |

Set `PROBE_MAX_READ_LATENCY_MS` separately from the percentile alert.
Use the exact lowercase mode names in the template. `LOG_LEVEL` is
normalized to uppercase. `MODEL_TEMPERATURE` accepts an unsigned plain
decimal from 0 through 2. Each of `DEFAULT_TIMEZONE`, `PRIVACY_TIMEZONE`
and `LIFECYCLE_TIMEZONE` must resolve through the local IANA timezone
database. Keep separate values when the schedules use different clocks.

Generate an independent `PSEUDONYMIZATION_KEY` with at least 32 characters
and no surrounding whitespace. The assistant, deployment and privacy jobs
reject template keys. Use synthetic keys only in isolated local fixtures.

## Operation records

For each provider action choose one approval model. An independent reviewer approves `operation/v1`. Eligible isolated staging can instead use [single-maintainer preparation, decision and one-use execution](MAINTAINER_APPROVAL.md) under `operation/sole-v1`. The independent format never accepts the operator as reviewer. Neither a successful guard check nor a stored approval alone opens a live window. The [guard](../setup/cloud_guard.py) binds the action to the clean checkout, operator and configuration. It rejects missing, duplicate, unexpected, stale or modified fields. Retire the approval after use. Keep records and inventories private.

1. On a trusted POSIX control host, an administrator places the approved JSON bytes under `/etc/pacetrellis/approvals/<sha256>.json`. Use real root-owned directories and a regular root-owned file of at most 64 KiB, all without group or other write access. Restrict reads to the authorized operator group. Supply `CLOUD_APPROVAL_SHA256` separately. The operator must be a nonroot POSIX user. Native Windows can run offline checks only.
2. Protect the reviewed branch, workflow, runner privileges and secret administration independently. The `billing-enabled-production` environment supplies `CLOUD_DEPLOYMENT_ENV_FILE` for all hosted actions. Each non-plan action also requires the reviewed `CLOUD_APPROVAL_JSON` and the independently controlled `CLOUD_APPROVAL_SHA256`. The workflow verifies the record before using `GCP_WORKLOAD_IDENTITY_PROVIDER` and `GCP_DEPLOY_SERVICE_ACCOUNT` for Workload Identity Federation. The triggering actor must match the original actor.
3. [Check the deployment settings](../SECURITY.md#local-configuration-and-secrets) before approval. The [deployment shell](../setup/common.sh) rejects configuration overrides of protected wrapper markers, rollout digests, load and teardown inventory bindings, job scope, release identity and probe tokens. Review configuration-bound inputs such as CDC evidence against the exact approved configuration digest. Treat the protected shell configuration and executable paths as trusted code. Keep the approval store beyond the operator's write access. Use least-privilege IAM and protect the host and runner. Sole staging requires separate administrative and execution contexts.

The table describes the independent format. Use the [sole-maintainer field differences](MAINTAINER_APPROVAL.md#record-format) for staging self-approval.

| Fields | Required value |
|---|---|
| `schema`, `release`, `config_sha256` | `operation/v1`, exact 40-character clean Git HEAD, SHA-256 of the protected configuration bytes. |
| `operator`, `reviewer` | Exact local login or `login+actor` for Actions, and a distinct reviewer. |
| `action`, `target` | Exact command. Use the prior revision, erasure UUID, `start/end`, or `build_run_id/percent` where applicable. Use `first-install` only for [interrupted installation recovery](SHUTDOWN.md#interrupted-first-installation) with `suspend`. Otherwise use the empty string. |
| `resources` | Exact nonempty `RESOURCE_KEYS` and every populated `OPTIONAL_KEYS` value from [cloud_guard.py](../setup/cloud_guard.py), including project, region, environment, services, reporting targets, evidence paths and digests. Include the private staging metadata and the SHA-256 of each short-lived staging token as `user_sha256` and `invoker_sha256` for `staging-probe`. |
| `issued_at`, `expires_at` | Timezone-aware ISO timestamps covering the current instant, at most 24 hours apart. Retire the record after the approved action. Stop at expiry or any failed gate. |
| `currency`, `spend_cap_minor`, `stop_at_minor` | Three-letter currency matching the budget. Positive integer minor units with the stop threshold at or below the cap. Use zero for both amounts for the separately approved `suspend` and `cost-status` paths. Those two actions require no billing activation. |
| `rollback_target`, `cleanup_owner`, `cleanup_authority`, `billing_disablement_owner` | Named recovery target and accountable identities. An independent operator tracks spend, timeout, rollback and billing disablement. The guard does not meter spend or provide a watchdog. |

For [hosted check removal](SHUTDOWN.md#before-the-window), include
`SHUTDOWN_UPTIME_NAME` in `resources`. This also applies to `full` when monitoring,
hosted uptime and automatic suspension are all enabled. Review the existing check
before issuing approval. For hosted `full`, supply the same name through the
protected environment secret `SHUTDOWN_UPTIME_NAME` for the scope check and
execution. Leave it unset when the record has no check. For a [CDC resume](REPORTING.md#interrupted-stream-preparation),
include `CDC_RESUME_RUN_ID` and `CDC_RESUME_LSN`. These values come from
independently reviewed inventory and must be supplied outside `.env`.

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
provider lookup. The environment label is derived from `ENVIRONMENT`.
If `RESOURCE_LABELS` includes `environment`, its value must match.

Every staging action requires `APP_MODE=full`, `AUTH_MODE=identity_platform`,
`STAGING_PROJECT` equal to `GOOGLE_CLOUD_PROJECT` and a distinct valid
`PRODUCTION_PROJECT`. Supply the two assistant hostnames separately for
`staging-probe`. Leave the project pair empty for unrelated profiles.

`suspend` and `cost-status` skip billable preflight. Each still loads the
required configuration, verifies its own zero-spend record against the
reviewed release, project, resource inventory, operator and approval model,
and checks active project access. If either profile field selects staging,
both must be exactly `staging` and the staging prerequisites above apply.
Correct an inconsistent staging pair and obtain fresh review before retrying.
Keep billing disabled. The staging-only `suspend first-install` decision must
also bind `ALLOYDB_READ_POOL` and `ENABLE_ALLOYDB_READ_POOL` in `resources`.
A normal suspension decision cannot authorize this target.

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
| `load`, `dr-ha`, `dr-pitr` | Load needs the [independent owner inventory](MONITORING_AND_LOAD_VALIDATION.md#independent-owner-inventory-and-promotion-checks). Each drill needs its own `DR_OPERATION_ACK` value from [dr_drill.sh](../setup/dr_drill.sh). Restore out of place to an absent target ending in `-dr-restore`. Approve its deletion separately. |
| `cdc-provision`, `cdc-start`, `cdc-pause`, `cdc-reconcile` | Keep CDC locked. Any exceptional decision requires [separate evidence and acknowledgements](REPORTING.md) for Datastream, publication, slot and reconciliation. |
| `cleanup` | **Teardown-platform** removes the reviewed platform resources. Require [reviewed ownership and exact inventory](TEARDOWN_INVENTORY.md), preflight and interactive project confirmation. Incomplete or uncertain readback returns failure. |
| `deploy.sh suspend`, `deploy.sh cost-status` | Each requires its own zero-spend operation record and project access. Neither requires billing activation. See [verified suspension](SHUTDOWN.md) for drain evidence, service restrictions and billing closeout. |

## Job and workflow scope

Cloud Run Jobs use distinct migration, lifecycle and privacy identities. The [job guard](../setup/job_guard.py) checks the project ID, job and `APPROVED_JOB_SCOPE=<project>/<job>/<action>` before client initialization. The execution name must match the job followed by a hyphen and a single nonempty execution suffix. Database jobs must use a project-matching AlloyDB instance URI. Scope migration, CDC preparation and cleanup, retention, `erase/<uuid>`, resume and suspension separately. Use per-execution overrides for CDC and erasure. Never copy operator billing flags into jobs.

The hosted workflow checks the requested action and stage first. For the sole staging path, also require the [exact CI and build checks](MAINTAINER_APPROVAL.md#hosted-checks) before authentication. Combined `full` cannot supply the sole staging build. For `migrate`, `deploy`, `verify`, `promote`, `runtime-probe` and `runtime-promote` it requires a successful protected build for the exact commit. The workflow checks its own file path and the exact title `Cloud validation build at <sha>` or `Cloud validation full at <sha>`. A hosted probe requires a private repository. Rollout digests and records come from the protected environment. No candidate artifact or workflow input may supply the independent approvals. Check environment protections, operator identity and WIF grants before any authorized use.

For hosted `deploy` and `full` only, set `ANALYTICS_PRIOR_JSON` to the exact bytes of the [reviewed reporting snapshot](REPORTING.md#shadow-promotion-and-rollback) in `prior.json`. Supply its independently approved SHA-256 as `ANALYTICS_APPROVAL_SHA256`. If the snapshot records an existing routine, set `ANALYTICS_PRIOR_SQL` to the exact contents of `prior.sql`, including the final newline. Leave it unset for a first installation.

## Offline denial checks

- [Operator gates](../tests/test_operator_gates.py), [operation records](../tests/test_operation_record.py) and [shell fixtures](../tests/test_cloud_operation_gates.py) exercise configuration drift, billing and project mismatch, missing tools, credentials, invalid records, public access and emergency failure.
- [Job scope tests](../tests/test_job_guard.py) reject missing or substituted execution identities and projects. [Workflow tests](../tests/test_cloud_workflow.py) check secret provenance and plan exclusions.
- [Deployment fixtures](../tests/test_release_handoff.py) and [cleanup fixtures](../tests/test_platform_teardown.py) exercise manifest binding and fail-closed teardown. Simulated POSIX metadata cannot verify the real approval store or establish independent sign-off.

## Job ownership and recovery actions

Use the exact command in the first column as the approved action. The
evidence field records the drill result. The two deletion actions cannot
share an authorization.

| Command and approval | Scope | Drill subcommand | DR_RESULT_OPERATION |
|---|---|---|---|
| `dr-ha` | Fail over the regional primary | `ha-failover` | `ha_failover` |
| `dr-pitr` | Restore an isolated cluster | `pitr-restore` | `pitr_restore` |
| `dr-cleanup` | Delete-restore-cluster, only the reviewed restore copy | `cleanup-restore` | None |
| `cleanup` | Teardown-platform, full inventory and interactive confirmation | Separate teardown script | None |

For each project and region, the inventory check expands
`LIFECYCLE_JOB_PREFIX` with `-resume` and `-suspend` and the privacy
scheduler with `-retention`. It rejects overlapping Run jobs, Scheduler
jobs, services and image targets within each namespace before writes.
Service and job IDs use 1 to 49 lowercase characters, start with a letter
and end with a letter or digit. Leave room for derived suffixes on
the lifecycle prefix and Toolbox service. Queue and Scheduler IDs use
1 to 100 letters, digits, underscores or hyphens with a leading letter
or digit.

Disabling a schedule and full teardown both require a matching job listing
before deletion. Check the service account and approved job scope on Run
jobs. Check the invoker, HTTP method and destination on Scheduler jobs,
including the worker audience for dispatch. Missing jobs are skipped.
A mismatched owner or an unreadable listing stops removal.
