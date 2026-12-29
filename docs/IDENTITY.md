# Identity, invitations and permissions

The assistant accepts Identity Platform tokens in full authenticated mode. The
[middleware](../pacetrellis/identity.py) verifies the signature,
project, issuer and provider realm. Every protected request checks account status,
provider revocation time and current custom claims, then compares the signed
tenant, role and membership version with the active database grant. A provider
outage or a missing or malformed `validSince` revocation timestamp blocks
access. Health checks and static console assets
are exempt from application authentication. Private service ingress still applies.

The assistant calls the Toolbox tool `authorize_session`, which reads
`role`, `claim_id` and `valid_since` from `public.authorize_session`.
Keep the Toolbox definition and assistant caller together in each release.
The chat SDK uses `appName`, `userId` and `sessionId` on the wire. The
server maps them to Python names at the request boundary.

## Credentials and private ingress

Staging and production access stay closed. Both the application and deployment
checks reject disabled authentication for either environment or cost profile.
Before any authorized live validation, the owner
must review the following route and demonstrate that direct access is denied.

| Boundary | Credential handling |
|---|---|
| Browser → trusted same-origin proxy | Use the external HTTPS load balancer with a serverless NEG and rate limits for sign-in, refresh and API traffic. Allow no anonymous Cloud Run invoker. |
| Proxy → private assistant | Strip client-supplied `X-Serverless-Authorization`. Inject a short-lived service identity token for the canonical service URL on a fixed upstream. Preserve the user's `Authorization` header. Refuse redirects and keep invoker tokens out of JavaScript. |
| Console and health checks | `GET /console`, `/console/console.css`, `/console/console.js`, `/console/favicon.svg`, `/favicon.ico`, `/health`, `/healthz` and `/readyz` need no application bearer. |
| Account exchange | The browser supplies the credentials listed under [session lifecycle](#session-lifecycle). Only the server uses the restricted Identity Platform web key. |
| Authenticated API and chat | Send the end-user ID token in `Authorization: Bearer …`. The server verifies the provider and live membership before accepting the tenant scope. |
| Service calls | The assistant invokes its private Toolbox with a separate service token. [Candidate probes](../setup/candidate_probe.py) and [smoke checks](../setup/smoke_test.py) keep service and user tokens separate. Never include either in arguments, redirects, logs or evidence. |

## Prepare the web key before first provisioning

Full staging and production installations require a dedicated
`IDENTITY_PLATFORM_WEB_API_KEY_SECRET` in the approved project. Keep the key
value out of configuration, logs and review records. In modes that allow
lookup only or disabled authentication, omit the secret when password
exchange is off.

A fresh project may need a separate approved setup step before
[provisioning](../setup/provision.sh). During that authorized window, confirm
Secret Manager is enabled and have the authorized key owner install a
restricted Identity Platform web key as an enabled version in its own secret.
Keep the name distinct from database, dispatch and pseudonymization secrets.
Confirm the provisioning operator can list enabled APIs and version metadata.
This check needs no access to the web key value. Never enable an API or create
a key to test readiness during a hold.

Provisioning checks the enabled API inventory and resolves one positive
numeric version using the newest enabled version metadata before any project
writes. An unavailable API, missing secret, disabled versions, denied lookup
or ambiguous result stops provisioning. Verify the target, permissions and
the key owner's preparation before a newly approved attempt. This check
cannot verify key contents or restrictions. The existing grant gives the
assistant access to that secret. At deployment, confirm the numeric version
again and review any change before allowing sign-in.

## Bootstrap the first owner

Deployment checks identity settings before provisioning. The installer and
preflight share the same validation for registration URLs and claim names.
Reject whitespace in a hook URL and choose distinct, non-reserved tenant and
role claims. Preflight checks that the owner claims fit the 1,000-character
limit for `customAttributes` after compact JSON encoding, including escapes.
Leave room for existing claims. During authorized setup the installer checks
the combined record against the same limit before any policy or account write.
Correct invalid settings before retrying.

The offline plan reports the selected project and realm, password policy and
whether a registration hook URL was supplied. It omits the account UID and
hook URL. Controlled registration requires a credential-free HTTPS
`IDENTITY_BEFORE_CREATE_URL`. Controlled registration is mandatory for private
identity setup and assistant deployments. Even a successful setup reports
`registration_enforcement_verified=false`. During an approved window, verify
that the hook rejects an unapproved account in the target realm.

During an approved identity window, [identity setup](../setup/identity_setup.py)
uses the existing account named by `BOOTSTRAP_IDP_SUBJECT`. Match the exact UID
and project used by [database migration](../setup/migrate.py). The database
derives the subject ID from issuer and UID. Changing the provider realm on an
existing database requires reviewing those mappings for collisions first.
`DEFAULT_TENANT_ID` is the application tenant UUID. The independent
`IDENTITY_PLATFORM_TENANT_ID` selects the provider realm.

- With an empty realm, the job uses project accounts and project sign-in
  configuration. Controlled registration updates the project's `beforeCreate`
  trigger and preserves other triggers.
- With a realm, all account reads and writes and the password policy update
  target that tenant. Controlled registration requires the project to already
  have the matching `beforeCreate` hook. A missing or different hook stops the
  job before any writes. Verify the hook's actual enforcement for this realm
  during the approved window.

The job checks the exact account, realm, enabled status and existing claims
before changing policy. It preserves unrelated attributes
and refuses conflicting owner or tenant claims and any `app_membership_id`.
Use the membership flow for accounts that already have a versioned grant.
Keep a single claim writer active throughout bootstrap.

Policy and account updates are separate requests. If a response is lost, keep
traffic on hold. During an authorized retry, use the same settings. Setup
rechecks the account, skips an already matching claim write and reads back
the full claim set before reporting success. Stop on mismatches and reconcile
the provider account and live database grant before attempting another write.
Confirm the owner can sign in with fresh credentials once the matching database
grant exists.

## Joining an existing tenant

1. An active owner or admin sends `POST /api/tenant/invitations` with an existing
   Identity Platform `external_subject` and a `role`. The tenant comes from the
   caller. Only owners can invite privileged roles. The API returns a UUID and
   expiration. It sends no email. Give the intended recipient the invitation ID
   through an approved private channel. Never put the ID in a URL.
2. The recipient submits email, password and `invitation_id` through the console.
   The [session API](../pacetrellis/auth_session_api.py) verifies the
   account and resolves the pending grant by invitation ID and derived subject.
   It refuses to overwrite another application tenant. The provider adapter
   preserves unrelated custom attributes when writing the role, tenant and
   `app_membership_id`. It then verifies a newly issued ID token.
3. [Migration 0030](../setup/migrations/0030_membership_invitations.sql) rechecks
   the inviter, target, role and expiry under the tenant lock and atomically
   activates membership and consumes the invitation. The response includes a
   short-lived ID token, refresh token, expiry in seconds, subject, tenant and role.
   A final membership check also runs on sign-in and refresh.

The [membership adapter](../pacetrellis/membership.py) translates
`actor_subject_id` and `target_subject_id` to the existing SQL payload keys
`actor` and `target`. The invitation commands are `issue`, `prepare`,
`accept`, `cancel` and `list`.

Invitations expire after 24 hours. Active owners and admins may read pending
invitations via `GET /api/tenant/invitations` (capped at 200 rows; owners see
all tenant pending invitations while admins see only invitations they issued).
Issuing another for the same subject and
tenant replaces the previous invitation. The issuing admin or an owner may
cancel it with `DELETE /api/tenant/invitations/{invitation_id}`. Changed grants
invalidate pending invitations. An interrupted provider update can leave signed
claims without an active grant. They confer no access. Retry the original invite
while valid. If activation already committed, sign in without the invite. After
cancellation or expiration, reconcile any orphaned provider claims before
onboarding that account to a different tenant.

## Session lifecycle

- `POST /auth/sign-in` accepts JSON fields `email`, `password` and optionally
  `invitation_id`. `POST /auth/refresh` accepts only `refresh_token`. Both are
  credential exchanges with fixed error responses and no response caching.
  Sign-out clears the local page. It does not globally revoke provider sessions.
- Existing bootstrap grants have no version until their authority changes.
  The `/api/tenant/members` administrative API remains available.
  A direct provision also requires a provider tenant claim before sign-in.
  Revocation blocks both new API requests and refresh. Role changes and
  reactivation rotate the binding and require fresh password authentication
  after the change. A refresh never synchronizes claims.
- A provider account has one application tenant claim. Cross-tenant switching,
  concurrent external claim writers and public registration are outside this
  flow. Keep the provider claim writer exclusive. No credential goes to ADK.

## Activation requirements

Password exchange is off until the assistant receives
`IDENTITY_PLATFORM_WEB_API_KEY`. An approved deployment can reference the
restricted key by `IDENTITY_PLATFORM_WEB_API_KEY_SECRET` in Secret Manager.
Full staging and production deployments require this secret. The
[deployer](../setup/deploy.sh) resolves its numeric version. Install membership
and invitation functions and the matching private Toolbox before routing traffic.
Drain callers that lack version and revocation checks before changing grants.

## Permission boundaries

The application derives authority from the active, tenant-scoped grant.
[Membership policy](../setup/migrations/0024_revoked_erasure.sql) and
[invitation rules](../setup/migrations/0030_membership_invitations.sql)
serialize conflicting changes. No user role confers cloud IAM permissions.

| Role | Authority |
|---|---|
| `viewer` | Read permitted resources within scope. No membership administration, approvals or dispatch authority. |
| `member` | Work with personal tasks, notes, events, goals and approvals. No peer administration or escalation. |
| `admin` | List members, manage nonprivileged users and invitations, and handle permitted erasure requests. Cannot change owners or admins. |
| `owner` | Manage privileged roles too. The last active owner cannot be revoked, demoted or erased. |

### Identity Platform access by mode

The [operation record](CLOUD_AUTHORIZATION.md#identity-resources) binds the
assistant's service account, project, provider realm and API operations.
The [runtime adapter](../pacetrellis/identity_provider.py)
uses the assistant's application default credentials for both account operations.
The browser web key is only for password and refresh exchanges.

| Runtime configuration | Required Identity Platform access |
|---|---|
| Disabled authentication for local or demo use | None. Omit the web key secret. |
| Identity Platform without password exchange | Account lookup for revocation, status and current claims. Omit the web key secret. |
| Full Identity Platform with a web key secret | Account lookup and custom claim updates. Only a fresh sign-in can synchronize a changed grant or activate an invitation. A refresh cannot write claims. |

The [infrastructure template](../setup/provision.sh) grants access to the
selected secret. It does not create Identity Platform account permissions.
An approval record documents the required access and cannot establish actual IAM
bindings. Before live use, obtain independent least-privilege review. In a
separately authorized live window, verify effective access and denials
for the exact runtime principal. Stop if lookup is unavailable, a lookup-only
principal can write, or the claim writer has unreviewed privileges. Verify
bootstrap operator privileges separately and keep a single claim writer active.

### Principal inventory

| Principal | Access to review |
|---|---|
| `ASSISTANT_SA` | Invokes the private assistant Toolbox without a database password. Uses the pseudonymization and web-key secrets. Review project-wide model, MCP, BigQuery job, data and connection grants, especially dataset scope. |
| `TOOLBOX_SA` / `pacetrellis_app` | Uses the app database secret and AlloyDB client permission. Direct task, note and event access and scoped SQL functions for membership, sessions and workflows. Deny raw activity, invitations, workflow internals, dispatch and erasure execution. |
| Dispatch group from the migration result | Dedicated login can execute `dispatch_command`. No direct job tables or assistant functions. See [worker identity and recovery](PERSISTENT_TASKS.md). |
| `pacetrellis_analytics` | Read-only access to activity, tenants and membership for federation. Review the connection service identity's AlloyDB scope and [reporting controls](REPORTING.md). |
| `MIGRATION_SA` | Administrative SQL, database and pseudonymization secrets. Require an approved job scope, exclusive execution and no scheduled trigger. |
| `PRIVACY_SA` / `pacetrellis_privacy` | Dedicated database and pseudonymization secrets. Tokenization, rollup, erasure, failure and expiry functions only. Keep [privacy scheduling](PRIVACY_MAINTENANCE.md) disabled. |
| `LIFECYCLE_SA` and `SCHEDULER_SA` | Review the project-scoped instance get/update role and job invocation grants against the approved resource inventory. Keep triggers paused. |
| `DEPLOYER_MEMBER` | Review token creation on the assistant identity and use of the scheduler identity. Treat both as impersonation privileges. |

[Console behavior](CONSOLE.md) covers local sign-out and retries.
Keep access closed under the [release hold](RELEASE_READINESS.md).
