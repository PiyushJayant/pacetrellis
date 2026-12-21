# Persistent runtime phases 6–12

The [runtime guide](PERSISTENT_RUNTIME.md) describes the API and deployment topology. The [enterprise Phase 5 boundary](IMPLEMENTATION_PHASES.md) still controls billable execution. The numbers below track the next increments of the persistent agent project.

## What changed

| Phase | Delivered | Local evidence | Still needs an approved environment |
|---|---|---|---|
| 6 · Isolation and dependencies | 0016 removes dispatcher access from the application role. A dedicated private Toolbox exposes the bounded dispatch command. ADK is pinned to 1.40.0. | Role denial and dispatch plan tests, dependency consistency and CI audit. | Create a dedicated login inheriting only the required dispatch grants. Bind a separate pinned password secret, service identity and invoker policy. Verify denied access in both directions. |
| 7 · Decisions and parallel review | 0017 records proposals, decisions and replay receipts. 0018 joins task and calendar observations under a leased review. | Scope, changed targets, expiry, retries, cancellation and partial review tests. | Confirm that the deployed specialists propose covered actions, and access revocation stops a pending decision. |
| 8 · Note context | 0019 adds lexical retrieval and optional embedding search. Note excerpts remain untrusted evidence. | Scope, result limits, malformed responses and opt-in tests. | Review provider data handling, retrieval quality, query cost and latency before enabling embeddings. |
| 9 · Learning plans | 0020 reads a single goal snapshot. The scheduler allocates free study time and reports missing work or insufficient capacity. | Overlapping events, daylight saving changes, daily caps, blocked goals and tight deadlines. | Compare previews with a synthetic calendar and working hours in representative time zones. |
| 10 · Console | 0021 returns a bounded overview for the signed-in member. The same-origin console reads goals, opens reviews, previews schedules and handles decisions. | API and SQL isolation tests plus simulated browser interactions. | Exercise the real identity provider and target browser, keyboard navigation, sign-out and expired credentials. |
| 11 · Candidate checks | `setup.runtime_probe` checks the pinned candidate before and after three authenticated reads. | Offline plan, simulated transports, malformed payloads, slow responses, revision drift and redaction tests. | Collect real observations and a separate sustained load sample on the approved revision. |
| 12 · Promotion and recovery | `setup.runtime_release` validates two evidence files offline. The explicit `runtime-promote` action repeats smoke and revision checks. | Evidence freshness, wrong commit, wrong manifest, recovery targets, smoke failure and traffic handoff tests. | Review artifact origin and recovery reconciliation, authorize the change, watch the canary and record the outcome. |

## Try one synthetic goal

Use full mode with Identity Platform authentication and an active owner, admin or member. Open `/console` on the trusted service origin. The static shell contains no user data. Use a short-lived test ID token and sign out when finished. The page holds the token in memory. An upstream Cloud Run IAM restriction may also require access to the service.

1. Create a [task goal](PERSISTENT_TASKS.md) from two owned lesson tasks. Keep one incomplete. Open the goal in the console.
2. Request a review. API clients start with `POST /api/reviews` and a UUID `Idempotency-Key`, then call `POST /api/reviews/{review_id}/advance`. Both branches must record observations before a recommendation is published. Read the review after an uncertain response.
3. Preview a study plan. `POST /api/learning/plan` accepts `goal_id`, `minutes_per_task` (15–180) and `daily_limit` (1–8). The horizon ends at the earlier of the deadline and the 30-day local window. No calendar event is booked.
4. Request a specialist task status change. Check the exact target IDs in `GET /api/approvals`. Approve or decline the proposal once with a fresh key. Reuse the same key for a lost response. Specialist deletions and status changes use this flow. Direct creation, the goal-specific completion protocol and demo mode retain their own behavior.
5. Search notes through `POST /api/context/search`. Lexical search is the default. Semantic search needs both `semantic=true` in the request and `ENABLE_CONTEXT_EMBEDDINGS=true` on the service. Model-facing search uses lexical matches only. Excerpts included in ADK events may persist until history expires or is erased.

## Validate offline

Use an isolated local PostgreSQL instance as described in the [task runbook](PERSISTENT_TASKS.md). The integration fixtures create and drop temporary databases and roles. Run from the repository root with Python 3.11 or later and the development dependencies.

```bash
python -m ruff check .
python -m mypy main.py productivity_intelligence setup
python -m pip check
python -m pytest
python -m setup.phase3_validate
python -m setup.runtime_probe
```

The probe plan reports `mode=plan`, `cloud_accessed=false` and `passed=false`. It cannot satisfy the promotion gate. The release validator reads files locally, requires a full commit SHA and a specific revision, and exits nonzero on any rejected input.

```bash
python -m setup.runtime_release --probe runtime-probe.json --restore runtime-restore.json \
  --commit "$(git rev-parse HEAD)" --revision "$EXPECTED_REVISION"
```

## Operator release sequence

These steps require separate authorization for cloud access and for traffic changes. Do not commit credentials, operation reports or release manifests. Keep evidence in an access-controlled artifact store. Check the exact source commit, project, operation log and artifact provenance independently. The files contain operator-supplied measurements. The restore schema carries no cluster or commit identity.

1. Rehearse migrations 0001–0022 on an empty database and an upgraded copy. Match the approved manifest and require a no-op second pass. Quarantine legacy sessions of uncertain ownership. Keep dispatch off and both triggers paused. Review the [separate service plan](PERSISTENT_RUNTIME.md) and pin the dispatch image independently of the three-image application release manifest.
2. Complete an approved out-of-place point-in-time restore. Reconcile ownership, erasures, revoked access, approvals, job generations and receipts before reconnecting any worker. Record the actual operation ID, measured recovery time and data loss interval. Export a verified `pitr_restore` result using `python -m setup.dr_contract --result --evidence runtime-restore.json` with the drill settings. The maximum age is 30 days. The time and data loss targets cannot exceed 900 and 300 seconds respectively. Stricter configured limits apply.
3. After approval, use `bash setup/phase5.sh runtime-probe runtime-probe.json` from a clean checkout with the pinned release manifest, full mode, the production environment and production cost profile and a fresh synthetic user token. The probe checks the console overview, approvals and watches in order. Each must return HTTP 200, bounded JSON and the expected shape within the configured latency limit (default 2,000 ms, maximum 5,000 ms). Three individual reads cannot establish p95 latency or load capacity.
4. Validate both evidence files offline. Require a passing executed probe from the last hour, matching the commit, revision and ordered migration checksum. Review load tests, alerts, IAM, recovery records and the previous revision independently. Stop on stale evidence or an unexplained mismatch.
5. Only after change approval, use `bash setup/phase5.sh runtime-promote runtime-probe.json runtime-restore.json`. This path revalidates the build and evidence, runs a fresh synthetic smoke check and compares the candidate again before moving **100%** of traffic. The GitHub cloud workflow does not expose this operator command. Existing `promote` and `full` actions retain their original smoke-only behavior. Restrict access to those actions when the runtime evidence policy is required.

## Observe and improve

Compare candidate and baseline request errors, queue age, duplicate effects, approval latency, model cost and alert delivery. Record the sample size, period, revision, workload and thresholds with each observation. Pause on cross-tenant results, lost decisions, duplicate effects or sustained budget violations. Pause Scheduler and queue, drain active work, then use the approved rollback path to the last compatible revision. Preserve schema history and reconcile before replay.

After each rollout, turn any missed failure into a regression test. Review routing and retrieval against newly labelled synthetic cases, track irrelevant notices and update budgets only with recorded justification. Re-run the release checks for each new candidate. Refer to [release readiness](RELEASE_READINESS.md) for observed results.
