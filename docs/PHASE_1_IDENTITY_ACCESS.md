# Phase 1 — Identity, tenancy and permissions

**HOLD (offline work in review) · 22 December 2026.** Identity engineering and
database security own 1.1 and 1.2. All work uses synthetic identities,
disposable loopback PostgreSQL and offline doubles. No GCP calls, live
credentials, billing changes or service activations are part of this record.
See the [phase plan](IMPLEMENTATION_PHASES.md#phase-1--identity-tenancy-and-permissions)
and [identity flow](IDENTITY.md).

## 1.1 · Credential and endpoint separation

Separate browser, service-invoker and end-user credentials on every route:

| Route / flow | Browser / caller input | Private Cloud Run invoker header | Application bearer header | Provider credential (server-side) |
|---|---|---|---|---|
| `GET /console`, `/console.css`, `/console.js` | Unauthenticated static shell (no user data) | External HTTPS LB + Serverless NEG (private ingress) | None | None |
| `POST /auth/sign-in` | Same-origin JSON (`email`, `password`, optional `invitation_id`), `Sec-Fetch-Site: same-origin` | External HTTPS LB + Serverless NEG + Cloud Armor rate limit | None (returns tokens with `Cache-Control: no-store`) | `X-Goog-Api-Key` (`IDENTITY_PLATFORM_WEB_API_KEY` from pinned secret version) + ADC for lookup/claim sync |
| `POST /auth/refresh` | Same-origin JSON (`refresh_token`), `Sec-Fetch-Site: same-origin` | External HTTPS LB + Serverless NEG + Cloud Armor rate limit | None (never syncs claims; checks active DB grant) | `X-Goog-Api-Key` + ADC for account lookup |
| `POST /run`, `POST /run_sse` (streaming) | User turn payload (no client-authored events/state/role) + optional UUID `Idempotency-Key` | External HTTPS LB + Serverless NEG | `Authorization: Bearer <Identity Platform ID token>` | ADC for `accounts:lookup`; per-call OIDC token for private Toolbox |
| `GET /api/*` (tasks, goals, bookings, approvals, tenant admin) | Authenticated JSON | External HTTPS LB + Serverless NEG | `Authorization: Bearer <Identity Platform ID token>` | ADC for `accounts:lookup`; per-call OIDC token for private Toolbox |
| `GET /healthz`, `/health`, `/readyz` | Operator / candidate verifier | `X-Serverless-Authorization: Bearer <invoker OIDC token>` (via stdin `-H @-` in [deploy.sh](../setup/deploy.sh)) | None | None |
| Candidate probes & smoke (`setup/runtime_probe.py`, `setup/smoke_test.py`) | Operator / approved workflow | Optional `X-Serverless-Authorization: Bearer <ASSISTANT_INVOKER_TOKEN>` (stripped from `gcloud` env, never on argv or redirects) | `Authorization: Bearer <SMOKE_ID_TOKEN>` (end-user JWT preserved intact) | Smoke Toolbox checks separately mint `Authorization: Bearer <toolbox OIDC>` |

### Private production route and prerequisites

- **Dual-auth separation:** Private Cloud Run services (`--no-allow-unauthenticated`) authenticate service invokers via `X-Serverless-Authorization` while forwarding `Authorization: Bearer <end-user ID token>` unchanged to FastAPI. [deploy.sh](../setup/deploy.sh), [smoke_test.py](../setup/smoke_test.py) and [runtime_probe.py](../setup/runtime_probe.py) now use `X-Serverless-Authorization` without exposing tokens on argv, redirects, `gcloud` subprocesses or JSON evidence.
- **No anonymous workaround:** Never add `allUsers` or `--allow-unauthenticated` in production. Browser traffic in Phase 11.2 must enter through an External HTTPS Load Balancer + Serverless NEG (`--ingress=internal-and-cloud-load-balancing`) with Cloud Armor rate limiting covering `/auth/sign-in` and `/auth/refresh` (and API abuse bounds).
- **Web-key secret enforcement:** [common.sh](../setup/common.sh) and [deploy.sh](../setup/deploy.sh) now fail closed if production `AUTH_MODE=identity_platform` + `APP_MODE=full` omits `IDENTITY_PLATFORM_WEB_API_KEY_SECRET` (Secret Manager name only, pinned to a numeric version). [provision.sh](../setup/provision.sh) now grants `ASSISTANT_SA` `roles/secretmanager.secretAccessor` on that named secret when set.
- **Controlled registration:** [common.sh](../setup/common.sh) now validates that `IDENTITY_CONTROLLED_REGISTRATION=true` with `AUTH_MODE=identity_platform` supplies an HTTPS `IDENTITY_BEFORE_CREATE_URL` without embedded credentials before any GCP call (matching [identity_setup.py](../setup/identity_setup.py)).
- **Local sign-out:** Clicking Sign out in [console.js](../productivity_intelligence/console/console.js) clears in-memory tokens, timers, controllers and DOM state without claiming global provider revocation.

## 1.2 · SQL and IAM permission matrix

| Principal / Role | SQL privileges (migrations 0001–0038) | IAM template ([provision.sh](../setup/provision.sh) / [dispatch_plan.py](../setup/dispatch_plan.py)) | Gaps & review flags for Phase 11.2 |
|---|---|---|---|
| `viewer` (app user) | Read-only tenant-scoped access where allowed by API/SQL; `tenant_actor_role` returns `viewer`. Denied all tenant admin & escalation functions (`42501`). | End-user JWT + live DB check only. | Verified offline in `test_membership_postgres.py` and `test_identity_sessions.py`. |
| `member` (app user) | Personal tasks/notes/events/goals/bookings/approvals scoped to `(tenant_id, subject_id)`. Denied tenant admin & peer escalation (`42501`). | End-user JWT + live DB check only. | Verified offline; peer cannot list, provision, update, revoke or erase another user. |
| `admin` (app user) | Tenant member listing, non-privileged provisioning/revocation/invitations, non-owner erasure request/reconfirmation. Cannot modify `owner`/`admin` (`42501`). | End-user JWT + live DB check only. | Verified offline; cannot invite or modify privileged roles. |
| `owner` (app user) | Full tenant membership administration including privileged roles and sole-owner protection (`23514` blocks last-owner removal/demotion/self-erasure). | End-user JWT + live DB check only. | Verified offline including concurrent demotion + revocation lock test. |
| `productivity_app` (assistant Toolbox, `TOOLBOX_SA`) | `USAGE` on `public, google_ml`; CRUD on `tasks, notes, events`; `SELECT` on `tenants, tenant_memberships`; `EXECUTE` on membership, invitation, `authorize_session`, runtime, workflow, create, review, context, skill & embedding functions. Revoked from `activity_events`, `membership_invitations`, `subjects` (table), `dispatch_task_command`, `workflow_runs/steps/receipts`, `goal_reviews`, `create_receipts`. | `TOOLBOX_SA`: `roles/alloydb.client`, `roles/logging.logWriter`, `secretAccessor` on `APP_DB_SECRET`. | Broad project-level `roles/alloydb.client`; verify no access to `dispatch_command` (0016) or `erase_subject_data` on AlloyDB in Phase 11.3. |
| `ASSISTANT_SA` (assistant runtime) | Connects only via private Toolbox (`TOOLBOX_SA`); no direct DB credentials. | `roles/aiplatform.user`, `roles/mcp.toolUser`, `roles/bigquery.jobUser`, `roles/bigquery.dataViewer`, `roles/bigquery.connectionUser`, `roles/logging.logWriter`, `roles/serviceusage.serviceUsageConsumer`; `roles/run.invoker` on `TOOLBOX_SERVICE_NAME`; `secretAccessor` on `PSEUDONYMIZATION_SECRET` and (now) `IDENTITY_PLATFORM_WEB_API_KEY_SECRET`. | **Broad project grants:** `roles/bigquery.dataViewer` is project-wide instead of scoped to `BIGQUERY_DATASET`. **Identity Platform gap:** `provision.sh` grants neither `roles/firebaseauth.viewer` (lookup) nor claim-writing permission (`accounts:update` requires `roles/firebaseauth.admin` or a custom role — do **not** grant broad `firebaseauth.admin` without separating lookup vs claim-writing or reviewing a minimal custom role in Phase 11.2). |
| `productivity_dispatch` (dispatch Toolbox, `workflow-toolbox`) | `USAGE` on `public`; `EXECUTE` on `dispatch_command` only. Revoked from `dispatch_task_command`, `dispatch_jobs`, `task_wakeups`, `goal_reviews`, `invitation_command`, `authorize_session`. | Separate dedicated login inheriting only `productivity_dispatch`, pinned `DISPATCH_DB_PASSWORD` secret. | Offline plan only ([dispatch_plan.py](../setup/dispatch_plan.py)); not applied by `full`. Cross-Toolbox denial must be verified in Phase 11.2. |
| Worker (`workflow-runtime`, `workflow-scan`, `workflow-work`) | None directly; `workflow-runtime` calls `dispatch-toolbox` only. | `scan`/`work`: `roles/run.invoker` on worker URL; `runtime`: `run.invoker` on `dispatch-toolbox`, `cloudtasks.enqueuer` on queue, `iam.serviceAccountUser` on `work`. | Offline plan only; queue and Scheduler stay paused. |
| `productivity_analytics` (BigQuery federation) | `USAGE` on `public`; `SELECT` on `activity_events, tenants, tenant_memberships` (read-only defaults from 0004). | BigQuery connection SA receives project-level `roles/alloydb.client` ([deploy.sh](../setup/deploy.sh)). | Project-wide `roles/alloydb.client`; restrict instance/network scope in Phase 11.2. |
| `MIGRATION_SA` (`productivity-migrate`) | Connects with `ADMIN_DB_USER` (`postgres`) to apply verified SQL migrations and reconcile role timeouts. | `roles/alloydb.client`, `roles/logging.logWriter`, `secretAccessor` on all 5 DB secrets + `PSEUDONYMIZATION_SECRET`. | High privilege job identity; keep single operator/approved-job scope (`APPROVED_JOB_SCOPE`) and no Scheduler trigger. |
| `PRIVACY_SA` (`productivity_privacy`) | `USAGE` on `public`; `EXECUTE` on `list_unpseudonymized_activity`, `apply_activity_subject_tokens`, `rollup_and_purge_activity`, `erase_subject_data`, `mark_erasure_request_failed`, `purge_expired_state` (0033). | `roles/alloydb.client`, `roles/logging.logWriter`, `secretAccessor` on `PRIVACY_DB_SECRET` + `PSEUDONYMIZATION_SECRET`. | Scheduler stays disabled (`ENABLE_SCHEDULED_PRIVACY=false`). |
| `LIFECYCLE_SA` / `SCHEDULER_SA` | None. | `LIFECYCLE_SA`: custom role (`alloydb.instances.get,update`) + `roles/logging.logWriter`. `SCHEDULER_SA`: `roles/run.invoker` on lifecycle/privacy Cloud Run Jobs. | Custom lifecycle role is project-scoped; conditionalize to configured cluster/instances in Phase 11.2. |
| `DEPLOYER_MEMBER` | None. | `roles/iam.serviceAccountTokenCreator` on `ASSISTANT_SA`, `roles/iam.serviceAccountUser` on `SCHEDULER_SA`. | Sensitive impersonation grant; restrict deployer principal and review audit logs in Phase 11.2. |

## Verification gaps closed offline

- [test_identity_sessions.py](../tests/test_identity_sessions.py): added realm mismatch (token `firebase.tenant` and lookup `tenantId`), orphan claims blocking cross-tenant invitation overwrite, provider outage 503 (`accounts:lookup` HTTP 503 and ADC `GoogleAuthError`), and `/api/tenant/members` enforcing DB role (`viewer`/`member` 403, `admin`/`owner` 200) over a claimed `owner` role.
- [test_membership_postgres.py](../tests/test_membership_postgres.py): added explicit `viewer` and peer `member` denials across all admin/escalation/erasure SQL functions.
- [test_phase0_release.py](../tests/test_phase0_release.py): added production `verify_candidate()` `X-Serverless-Authorization` stdin test (including `/healthz` 404 fallback to `/health`), `smoke_test.py` dual-header and whitespace-token rejection test, `deploy_assistant()`/`provision.sh` web-key secret checks, and `common.sh` `validate_config()` checks for production web-key secret and controlled-registration HTTPS hook.
- [test_runtime_probe.py](../tests/test_runtime_probe.py): added optional `ASSISTANT_INVOKER_TOKEN` forwarding, `gcloud` env stripping, evidence redaction and malformed-token denial test.

Live IAM enforcement, Identity Platform `beforeCreate` hook execution, Cloud Armor rate limiting, web-key referrer/API restrictions, cross-Toolbox denials and lookup/claim-writer separation remain **Phase 11.2** work.

## Offline verification · 22 December 2026

Base commit: `master` `83edfa9` ([PR #3](https://github.com/PiyushJayant/productivity-intelligence-platform/pull/3)), branch `codex/phase-1-identity-tenancy`. All runs held `PYTHON_DOTENV_DISABLED=1`, `ENABLE_BILLABLE_PHASE=false`, `BILLING_ACK=NOT_ACKNOWLEDGED`, `ALLOYDB_ACTIVATION_POLICY=NEVER`, `ANALYTICS_BACKEND=federated`, `GOOGLE_APPLICATION_CREDENTIALS=/nonexistent` and proxy/metadata endpoints blackholed to `127.0.0.1:9` (`NO_PROXY=127.0.0.1,localhost`).

| Check | Result |
|---|---|
| Dependency & static checks (Python 3.11.18) | `pip check`: no broken requirements. `setup.verify_environment`: all direct requirements matched. `ruff check .`: all checks passed. `mypy main.py productivity_intelligence setup`: **0 issues in 80 source files**. |
| Disposable PostgreSQL 16.16 ownership | `pid=51011`, `host(inet_server_addr())=127.0.0.1`, port `55434`, database, user, socket dir and `data_directory` verified against `postmaster.pid`. |
| Full pytest suite (`TEST_CHROMIUM=/usr/bin/google-chrome`, sandbox enabled, fresh `--basetemp`) | **1,605 passed, 0 failed, 0 errors, 0 skips, 15 warnings** in 244.65 seconds (+19 tests over Phase 0). **93% coverage** (3,912 statements, 284 missed; `identity.py` 97%, `identity_provider.py` 87%, `session_api.py` 95%, `tenant_admin.py` 94%). |
| Contracts & offline probe | [evaluate_contracts.py](../setup/evaluate_contracts.py): **22 cases valid**. [phase3_validate.py](../setup/phase3_validate.py): passed (evidence SHA-256 `15b1a66624df018d1a9e03cc78488dcf026ac622b279264f4c041f7894cf9650`, migration digest `8dab73cb2d8d1f7b1718bc0a86fc2f3f3feafbca68ce60dfbbff69f9e791b428`). [runtime_probe.py](../setup/runtime_probe.py): `mode=plan`, `passed=false`, `cloud_accessed=false`, `cloud_change_performed=false`. YAML parse: 8 files. |
| Shell, JS & secret scan | ShellCheck (`setup/`, `cleanup/`), `bash -n` (9 scripts), `node --check` (`console.js`), and `gitleaks --no-git --redact`: all passed with no leaks found. |

**Cleanup verified.** Disposable PostgreSQL 16 cluster stopped and temporary run directory removed; no temp run directories remain in `/tmp`, no `postgres` processes are running and no `.coverage*` files remain. **HOLD pending independent review and sign-off before Phase 2.** No GCP calls, credentials or remote workflows ran; live suspension remains unverified (Phase 11 only).
