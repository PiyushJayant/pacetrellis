# Security policy

## Runtime dependency policy

The ADK 1.40.0 dependency range admits OpenTelemetry API 1.45.2 and Starlette
1.x. The upgrade retires the five historical Starlette exclusions. Run the
runtime advisory scan with no ignored findings. A failed scan blocks release.

### Service boundaries

- Cloud Run's Google Front End validates the service host before Starlette.
- No application authorization decision is based on `request.url`, host, or
  path reconstruction.
- Toolbox authorization occurs at Cloud Run IAM before its application server.
- Database credentials and administrative interfaces are not exposed publicly.

- The worker has a separate Toolbox image, service account and SQL group.
  Its dedicated login must inherit only the `productivity_dispatch` role.
  Keep the worker and its triggers disabled until the cross-service IAM
  denials and application-role SQL denials have both been verified.
- Authenticated task status changes and deletes of tasks, notes and calendar
  entries require an owner decision in the approvals API. Proposals expire
  after five minutes. Invalidate outstanding approvals during any restore.
  A rewritten target may require a new proposal even if its text is unchanged.

## Local configuration secret boundary

The git-ignored `.env` is intentionally the single deployment source of truth and
contains database password and pseudonymization-key values. Treat it as a secret:

- Create it with `python setup/init_env.py --project PROJECT_ID`.
- Never commit, upload, print, attach, or paste it into logs or support requests.
- Store workstation backups only in an approved encrypted secret store.
- Use independent values for administrator, application, and analytics users,
  plus an independently generated pseudonymization key.
- Rotate a password by editing only `.env` and rerunning provisioning and migration;
  provisioning adds a Secret Manager version and Cloud Run pins the resolved number.
- Delete `.env` securely when the local deployment authority is retired.

Cloud Run never receives these values as ordinary environment variables. Toolbox
and migration revisions refer to Secret Manager numeric versions.

## Analytics retention boundary

Hard deletion removes task titles and descriptions, note titles/content/tags,
and calendar event details from operational tables. A separate append-only
analytics ledger intentionally excludes free-form user content. It retains
tenant/subject identifiers until the privacy worker applies an HMAC subject
token and the configured retention workflow rolls old rows into anonymous daily
aggregates. The native BigQuery path must not be activated until write-time
pseudonymization and CDC schema validation are complete.

Treat ledger identifiers and timestamps as pseudonymous operational metadata.
Deleting the AlloyDB cluster through the complete cleanup workflow removes both
operational records and this ledger. Synthetic deployment activity is marked at
write time and excluded from user-facing BigQuery views.

## Lifecycle automation boundary

Optional scheduled lifecycle automation uses separate scheduler and lifecycle
identities. The scheduler can invoke only the lifecycle Cloud Run Jobs. The
lifecycle identity receives a project custom role containing only
`alloydb.instances.get` and `alloydb.instances.update`; it does not receive the
predefined AlloyDB Administrator role. The job implementation only changes the
configured instance activation policy and never deletes database resources.
