# Persistent runtime phases 6–12

The table retains the original runtime numbering. The [current plan](IMPLEMENTATION_PHASES.md) starts at Phase 0. For the current 0038 candidate, also follow the [staged promotion procedure](ROLLOUT.md) and [verified suspension checklist](SHUTDOWN.md).

## What changed

| Phase | Delivered | Local evidence | Still needs an approved environment |
|---|---|---|---|
| 6 · Isolation and dependencies | 0016 removes dispatcher access from the application role. A dedicated private Toolbox exposes the bounded dispatch command. ADK is pinned to 1.40.0. | Role denial and dispatch plan tests, dependency consistency and CI audit. | Create a dedicated login inheriting only the required dispatch grants. Bind a separate pinned password secret, service identity and invoker policy. Verify denied access in both directions. |
| 7 · Decisions and parallel review | 0017 records proposals, decisions and replay receipts. 0018 joins task and calendar observations under a leased review. | Scope, changed targets, expiry, retries, cancellation and partial review tests. | Confirm that the deployed specialists propose covered actions, and access revocation stops a pending decision. |
| 8 · Note context | 0019 adds lexical retrieval and optional embedding search. Note excerpts remain untrusted evidence. | Scope, result limits, malformed responses and opt-in tests. | Review provider data handling, retrieval quality, query cost and latency before enabling embeddings. |
| 9 · Learning plans | 0020 reads a single goal snapshot. The scheduler allocates free study time and reports missing work or insufficient capacity. | Overlapping events, daylight saving changes, daily caps, blocked goals and tight deadlines. | Compare previews with a synthetic calendar and working hours in representative time zones. |
| 10 · Console | 0021 returns a bounded overview for the signed-in member. The same-origin console reads goals, opens reviews, previews schedules and handles decisions. | API and SQL isolation tests plus simulated browser interactions. | Exercise the real identity provider and target browser, keyboard navigation, sign-out and expired credentials. |
| 11 · Candidate checks | `setup.runtime_probe` checks the pinned candidate before and after five authenticated reads. | Offline plan, simulated transports, malformed payloads, slow responses, revision drift and redaction tests. | Collect real observations and a separate sustained load sample on the approved revision. |
| 12 · Promotion and recovery | `setup.runtime_release` validates two evidence files offline. The explicit `runtime-promote` action also requires an approved stage bundle, load and prior split checks. | Evidence freshness, wrong commit, wrong manifest, recovery targets, smoke failure and traffic handoff tests. | Review artifact origin and recovery reconciliation, authorize the change, watch the canary and record the outcome. |

## Try one synthetic goal

Use full mode with Identity Platform authentication and an active owner, admin or member. Open `/console` on the trusted service origin. The static shell contains no user data. Use [provider sign-in](IDENTITY.md) with a synthetic account and sign out when finished. Tokens remain in page memory. Use synthetic browser fixtures for offline work. An upstream Cloud Run IAM restriction may also require access to the service.

1. Create a [task goal](PERSISTENT_TASKS.md) from two owned lesson tasks selected with **Browse open tasks** or by ID. Keep one incomplete. Open the goal in the console.
2. Request a review. API clients start with `POST /api/reviews` and a UUID `Idempotency-Key`, then call `POST /api/reviews/{review_id}/advance`. Both branches must record observations before a recommendation is published. Read the review after an uncertain response.
3. Preview a study plan. `POST /api/learning/plan` accepts `goal_id`, `minutes_per_task` (15–180) and `daily_limit` (1–8). The horizon ends at the earlier of the deadline and the 30-day local window. The preview makes no calendar write. Select **Propose this slot**. Check the UTC instant, displayed timezone, duration and title in the inbox. Use **Book event** to approve or **Decline** to discard. A changed calendar or expired proposal requires a new preview.
4. Request a specialist task status change. Check the exact target IDs in `GET /api/approvals`. Approve or decline the proposal once with a fresh key. Reuse the same key for a lost response. Specialist deletions and status changes use this flow. The [booking API](../productivity_intelligence/booking_api.py) handles calendar creates. Authenticated task and note creation supports a single effect per explicit UUID request key. Goal completion has its own decision protocol.
5. Search notes through `POST /api/context/search`. Lexical search is the default. Semantic search needs both `semantic=true` in the request and `ENABLE_CONTEXT_EMBEDDINGS=true` on the service. The supervisor evidence tool uses lexical matches. The Notes specialist also exposes semantic search and embeds notes at creation. Excerpts included in ADK events may persist until history expires or is erased.

## Validate offline

Follow the [offline acceptance sequence](IMPLEMENTATION_PHASES.md#local-acceptance-sequence) with CPython 3.15 and the development dependencies. Use an isolated local PostgreSQL instance as described in the [task runbook](PERSISTENT_TASKS.md). The integration fixtures create and drop temporary databases and roles. Use explicit version checks in separate 3.11–3.14 compatibility runs.

```bash
python -I -B setup/check_python.py
python -m ruff check .
python -m mypy main.py productivity_intelligence setup
python -m pip check
python -m setup.verify_environment
python -m pytest
python -m setup.phase3_validate
python -m setup.runtime_probe
```

The probe plan reports `mode=plan`, `cloud_accessed=false` and `passed=false`. It cannot satisfy the promotion gate. Run the offline release validator only with the exact approved repository-root `release-manifest.txt`, the two schema 2 reports, a full commit SHA, and the expected revision. Export the reviewed nonsecret configuration for `GOOGLE_CLOUD_PROJECT`, `REGION`, `AR_REPO`, `ASSISTANT_SERVICE_NAME`, `TOOLBOX_SERVICE_NAME`, `MIGRATION_JOB_NAME`, `ALLOYDB_CLUSTER`, `ALLOYDB_INSTANCE`, `DR_RESTORE_CLUSTER`, `DR_RESTORE_INSTANCE` and any stricter latency or recovery limits. The release validator rejects missing or mismatched inputs. [runtime_release.py](../setup/runtime_release.py) performs no network requests.

```bash
python -m setup.runtime_release --probe runtime-probe.json --restore runtime-restore.json \
  --commit "$(git rev-parse HEAD)" --revision "$EXPECTED_REVISION"
```

## Operator release sequence

These steps require explicit cloud and change approval. Preserve the release manifest and reports in access-controlled storage. Validate operation logs and artifact provenance independently. The validator checks values and scope but cannot attest to the origin of operator measurements.

1. **Prepare a compatible baseline.** Use a clean checkout, the production environment and cost profile, full mode and Identity Platform. The production deploy path requires one existing revision serving 100% and preserves ingress IAM. Initial bootstrap needs a separately approved baseline. Keep workflow dispatch disabled and both triggers paused. Run [the upgrade rehearsal](../tests/test_upgrade_postgres.py) and review all 38 migrations. The five-line release manifest contains the commit, assistant, application Toolbox, migration job and dispatch Toolbox in order. The separate worker plan still needs dedicated IAM and a pinned password.
2. **Stage the candidate.** After authorization, the deployment runs migrations, updates the shared application Toolbox and reporting routines and tags the assistant with zero new traffic. A production `full` action stops after verification. Do not assume the old assistant is isolated from these shared changes. Confirm compatibility first and stop if the old revision cannot serve traffic.
3. **Rehearse recovery.** Perform an out-of-place point-in-time restore. Verify the operation identifier, measured RTO, lost-write interval and recovery marker. Reconcile ownership, erasures, revocation, queue generations, leases, decision keys, bookings and receipts. Keep the worker disconnected. With the approved drill settings in place, use `bash setup/dr_drill.sh evidence "$(git rev-parse HEAD)"` with `DR_EVIDENCE_PATH` set to a protected file. The report must name the same project, region, source and restore instances and clusters. Maximum age is 30 days. RTO and RPO ceilings are 900 and 300 seconds, subject to stricter configuration.
4. **Collect candidate evidence.** Use a fresh protected synthetic `SMOKE_ID_TOKEN` and `bash setup/phase5.sh runtime-probe runtime-probe.json`. The probe checks the approved four-image manifest and the candidate before and after the reads below. It records status, validation and latency without response bodies. Each read needs HTTP 200, bounded JSON and the expected shape within the configured ceiling, normally 2,000 ms and at most 5,000 ms.
5. **Review and authorize traffic.** Validate the reports offline. The probe must have executed in the last hour and match the approved commit, exact manifest bytes, migration checksum and revision. Verify IAM denials, real alert delivery, provider traces, sustained load and recovery evidence independently. The five reads provide no throughput or percentile measurement.
6. **Promote or stop.** Collect the independent review records, probe, recovery and load measurements described in [the stage procedure](ROLLOUT.md). The protected workflow separates probe collection from each promotion. After explicit approval of one stage, the gate verifies the observed split and both images, repeats the smoke test, rechecks the original state and verifies the resulting split. Require 5%, 25% and 100% in order. Any uncertainty stops progression. A direct production `promote` is rejected.
7. **Recover deliberately.** The production `rollback REVISION` command accepts only the exact tagged baseline and rejects the candidate. Pause workers, preserve migration history, and reconcile shared Toolbox, analytics and database changes separately. If the old service predates tag support, verify the recovery target independently before authorizing any tag assignment.

| Authenticated read | Expected projection |
|---|---|
| `GET /api/console/overview` | Up to 100 scoped goals and an update timestamp |
| `GET /api/approvals` | Up to 50 pending status or deletion proposals |
| `GET /api/watches` | At most two source subscriptions |
| `GET /api/bookings` | Up to 50 pending calendar proposals |
| `GET /api/console/tasks` | Up to 20 open tasks and a nullable cursor |

## Observe and improve

Compare candidate and baseline request errors, queue age, duplicate effects, approval latency, model cost and alert delivery. Record the sample size, period, revision, workload and thresholds with each observation. Pause on cross-tenant results, lost decisions, duplicate effects or sustained budget violations. Pause Scheduler and queue, drain active work, then use the approved rollback path to the last compatible revision. Preserve schema history and reconcile before replay.

After each rollout, turn any missed failure into a regression test. Review routing and retrieval against newly labelled synthetic cases, track irrelevant notices and update budgets only with recorded justification. Re-run the release checks for each new candidate. Refer to [release readiness](RELEASE_READINESS.md) for observed results.
