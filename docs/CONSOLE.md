# Console and user journey

The [console](../pacetrellis/console/index.html) at `/console`
uses [same-origin requests](../pacetrellis/console/console.js).
Keep production ingress closed under the [release hold](RELEASE_READINESS.md). The [identity guide](IDENTITY.md)
describes sign-in, invitations and the separate service and user credentials.

## Using the console

1. Sign in to the intended tenant as a member, admin or owner. A viewer can
   sign in but cannot access the console. Sign in again if the
   session expires or a refresh fails. Sign-out clears in-memory credentials, timers,
   requests and displayed state. It does not revoke all provider sessions.
2. Choose existing task IDs in the order you want the workflow to use them.
   Review the outcome and deadline. The deadline label identifies the browser's
   IANA zone. If it changes, review the deadline again. Choose another time if a clock change skips or repeats the local
   time. Goal deadlines require one unambiguous instant.
3. Launch the goal and review remaining tasks and calendar conflicts.
   A study preview leaves the calendar unchanged. It checks at most 30 local
   dates and stops at the deadline. A capacity warning applies only until
   the displayed cutoff. If a calendar needs confirmation, open **Settings →
   Calendar time zones** (linked from Approvals as **Fix missing event time
   zones**) and select **Review missing time zones** before running the preview
   again.
   Check the proposed time,
   duration and zone, then find the matching pending proposal in the inbox.
4. Inspect each proposal before deciding. Confirm only the displayed slot,
   task IDs and status. For events missing a time zone, supply the timezone
   and UTC offset and confirm the exact revision. If another tab has already
   acted, refresh the inbox. Never approve a substituted or malformed pending
   item.
5. Review the final answer after streaming completes. An interruption or
   invalid answer can follow a committed action. Check the current state
   before retrying. The console retains the key for an unverified operation
   during the session. Keep the same payload and key for that retry.

Workspace navigation uses three primary tabs plus the top-right **user profile menu**:

- **Goals** — Assistant chat (with lazy **Recent chats** resume and **New chat**
  reset), goal rail, **New goal** (with **Create tasks first** and collapsible
  **Advanced options** for `source_request` and `check_interval_seconds`), goal
  details (**Load details** via `GET /api/task-goals/{goal_id}` for source
  request, check schedule, failure reason, notices, **Edit goal**, and
  `MARK_TASK_DONE` confirmation; lazy **Load tasks** with **Propose done**),
  workflow runs/templates plus a collapsible **Custom workflow graph** builder
  (`POST /api/workflows`), progress review (including read-only **Refresh
  status** via `GET /api/reviews/{review_id}`), study schedule preview, and
  risk-grouped approvals inbox.
- **Notes** — **Create tasks & notes** atomic batch dialog (`POST /api/creations`),
  keyword/semantic search with collapsible search options, and a read-only note
  viewer backed by `GET /api/console/notes/{note_id}`.
- **Activity** — Delivered task and calendar notifications with a link to
  notification rules.
- **Account menu** (top-right profile dropdown) — Shows role, last-updated
  time, account ID, workspace ID, **Refresh**, **Settings**, and **Sign out**.
  **Settings** contains **General** (time zone, language, clock format, work
  hours, provenance display, and **Record observation** / **Confirm** actions),
  **Notifications** (watch subscriptions and quiet hours), **Calendar time
  zones** (lazy review of unzoned events), **Privacy** (self-service erasure
  requests), and role-gated **Admin** (members, pending invitations via
  `GET /api/tenant/invitations`, and tenant erasure requests).

See [workflow recovery](PERSISTENT_TASKS.md), [consent and scheduling](PERSISTENT_RUNTIME.md)
and [reporting](REPORTING.md) for the underlying API contracts.

## Rehearse a goal offline

Use a synthetic member, a fake identity provider and local browser and API fixtures.

1. Select **Browse open tasks** and choose two lesson tasks you own. Leave one incomplete.
2. Open the goal and request a [review](PERSISTENT_RUNTIME.md#reviews-and-study-slots).
   Check that the review observes both tasks and calendar availability. After a lost response,
   read the review before retrying.
3. Preview a study plan, then select **Propose this slot**. Match the UTC instant,
   displayed zone, duration and title in the inbox. Use **Book event** or **Decline**.
   Preview again if the calendar changes or the proposal expires.
4. Ask for a task status change. Verify the target IDs and optional `targets`
   summaries (`id`, `title`, `kind`) in `GET /api/approvals`
   and confirm that chat alone leaves the task unchanged. Test a lost decision
   response using the same request key.
5. Check [context search](ARCHITECTURE.md#evidence-and-reporting) with a private
   note. Keep provider calls simulated, including any embedding requests.

## Session and retry behavior

- **Create tasks & notes** and **Create tasks first** show errors in the dialog.
  Retry an unverified batch without changing its entries to reuse the operation
  key. A verified receipt locks that batch. Close the dialog and reopen it to
  create another batch. Date-only tasks keep the chosen date. For timed tasks,
  enter the time in the displayed browser zone. The server derives the task date
  from that instant in the workspace zone, which may be a different calendar day.
- Goal creation requires HTTP 201 and a matching active goal at version 1,
  including the selected tasks in order. A transition requires HTTP 200,
  the same goal, the next version and the requested state. If a receipt is
  missing, incomplete or inconsistent, keep the same tab open and retry
  the unchanged request. The console retains its draft and retry key.

- `GET /api/console/overview` returns up to 100 owner-scoped goals, prioritizing
  active deadlines. The status filter applies to this set only.
- Numeric IDs and positive versions must be integers from 1 to
  9,007,199,254,740,991 so browsers can return them exactly.
- The task picker reads 20 open tasks per page from `GET /api/console/tasks`
  with `before_id`. Events missing time zones load only on explicit review.
- The browser keeps tokens in page memory. Within 30 seconds of expiry,
  concurrent requests share one `POST /auth/refresh` call per session.
  The console checks the returned tenant and subject. A rejected identity or sign-out clears the workspace. An aborted
  request can still have committed.
- Use **Send** or **Ctrl/⌘ + Enter** to start a turn. In browsers that support
  the Web Speech API, **Dictate** fills the message box for review using the
  browser's speech recognition service (audio may be sent to the browser vendor)
  and never sends automatically. **Stop** waits for the final transcript.
  Leaving Goals, hiding the page, starting a new chat, resuming a chat,
  sending or signing out cancels dictation and ignores late results. The browser creates
  the chat session under the authenticated user and sends `POST /run_sse`.
  It limits the stream to 120 seconds and 1 MiB, then refreshes the inbox
  after a complete answer. A progress marker after an earlier answer requires
  a fresh final answer. If the stream ends there, the console keeps the draft
  and retry key and displays an interruption. The operation key protects supported creates.
  A repeated turn can still consume model usage.
- Approval dialogs initially focus **Go back**. Closing sends no decision.
  Check that the returned ID, action and state match what was displayed.
  A booking approval must return a positive event ID. A decline must leave
  it empty. An identical retry in the same tab uses its prior key until a
  receipt is verified. Other tabs have independent keys.

## Browser and accessibility checks

The [browser fixture](../tests/test_console_browser.py) uses sandboxed
Chromium with synthetic routes. Check keyboard navigation, task selection
across pages, competing approvals, malformed receipts, interrupted streams,
token expiry and sign-out during a request. Include the authenticated HTTP
response fixture so the rendered output also exercises the server's filter.
This scope does not establish Firefox, WebKit, mobile or assistive-technology
support.

Errors take focus where a field can be corrected and use assertive alerts.
Progress and completion use polite status announcements. Verify that invalid
goals preserve input, invalid zones and offsets identify the offending field,
and model or tool internals never appear in the final answer.

## Authenticated journey and infrastructure smoke

The [offline journey](../tests/test_learning_journey_postgres.py) exchanges synthetic
credentials, checks `/auth/me`, replays lost task and note creation responses,
retrieves context, reviews a goal and approves a proposed study booking.
A model double exercises the real `/run` mutation callback. Task status must
stay pending until approval. The federation double runs generated reporting
SQL in disposable PostgreSQL to check caller isolation, synthetic exclusion
and revocation, including replay of a captured query.

[Infrastructure smoke](../setup/smoke_test.py) performs direct Toolbox writes
and queries synthetic activity through federation. It is a live operation
requiring separate [operator approval](OPERATOR_CHECKLIST.md).

The conversation check requires the expected tool call, its matching result
and a separate final model answer. The note title must match the run in
the retrieved rows and the answer must include its marker. The analytics
result must be scoped to the caller. Intermediate text, hidden thoughts
and truncated output cannot prove success. Offline fixtures cover these checks.

The smoke test registers a unique title or session ID before sending each write.
If a creation reply is lost, only one exact title match in a caller-scoped
lookup permits deletion. Missing or ambiguous matches leave cleanup unconfirmed.
Require exactly one matching positive ID in update, readback and delete results.
Check distinct completion and deletion activity for the same synthetic task,
tenant and subject. An empty list can indicate revoked access or pagination. It cannot prove
absence. A lost session creation response still triggers cleanup of the
run-specific URL. An explicit HTTP 409 conflict fails the smoke and preserves
the pre-existing session. Unknown cleanup fails the run, retains the sanitized primary
error and suppresses the success marker.

## Frontend development

The console UI source lives in `frontend/` (React 19, Vite, TypeScript) and builds into the three committed static files served by FastAPI (`pacetrellis/console/index.html`, `console.js`, and `console.css`):

```bash
npm --prefix frontend ci
npm --prefix frontend run dev        # local Vite dev server
npm --prefix frontend run lint       # ESLint (blocks dangerouslySetInnerHTML)
npm --prefix frontend run typecheck  # strict TypeScript check
npm --prefix frontend test       # Vitest unit tests
npm --prefix frontend run build      # deterministic IIFE + single CSS output
```

Keep `pacetrellis/console/*` in sync with `frontend/` — [CI](../.github/workflows/ci.yml) rebuilds and fails on drift (`git diff --exit-code -- ../pacetrellis/console`). No inline scripts, inline styles, or external CDNs are permitted under the console CSP.

