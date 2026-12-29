# Sessions, creation receipts and consent

In full authenticated mode, the [identity service](IDENTITY.md) binds the
tenant and user on each request. The database rechecks the active tenant,
subject and membership in the transaction. Never accept owner or tenant IDs
from clients as authority. Keep Toolbox private and its operational commands
out of model toolsets.

See [task goals and workflows](PERSISTENT_TASKS.md) for manual checks, private
dispatch, budgets and recovery. [The console](CONSOLE.md) uses the same APIs.

## Sessions and artifacts

The authenticated ADK service URI is `pacetrellis://private`. App, subject, tenant and membership scope precede access to session state and artifacts. Session IDs use 1–128 ASCII letters, digits, hyphens or underscores. The [session store](../pacetrellis/chat_session_store.py) uses [bounded summary reads](../setup/migrations/0038_session_summaries.sql). The list returns the newest 100 session summaries without state. An older active session is still accessible by ID.

The default history is the newest 64 matching events in append order over at most four 16-event reads. Set `GetSessionConfig.num_recent_events` to request up to 256. A timestamp alone retains the default limit. A window limits reads and leaves older events stored. A changed revision, failed page or cancelled read invalidates the partial result. Retry from the first page. The cursor follows
append order even when timestamps tie or revision numbers have gaps.

App state stays private to the membership. Each session uses a revision marker and unique event IDs. Re-read on conflict. An old handle cannot append to a recreated session. [Artifacts](../pacetrellis/artifact_store.py) accept text or inline data with a MIME type up to 512 KiB of serialized part data. A `user:` filename shares data only across sessions within the membership.

Provider errors and unsafe model text become a generic reply failure on
append and on history reads. Reconcile any attempted write before retrying.

After 720 elapsed hours of inactivity, session reads exclude expired state.
Use a fresh session ID. Artifact versions expire independently from their
creation times. A younger artifact under an expired session remains readable
in its original scope. See [privacy maintenance](PRIVACY_MAINTENANCE.md) for
physical cleanup and restore rules.

## Creation receipts

Authenticated members, admins and owners can create tasks and notes.
The [creation API](../pacetrellis/action_api.py) keeps the
operation key in request metadata, outside the model's arguments.

| Input | Receipt contract |
|---|---|
| `POST /run` or `/run_sse` with a UUID `Idempotency-Key` | One distinct task or note creation can claim the key. Resending the same operation and fields returns the recorded ID. A different creation needs a separate key or an explicit batch. |
| Chat without an explicit key | Matching creates within one request share a request-local key. A new HTTP request does not inherit that protection. |
| `POST /api/creations` | Include a UUID `Idempotency-Key` and an ordered `items` list of 1–32 objects. Each object has `operation` (`create_task` or `create_note`) and the corresponding `args`. The complete batch commits under one key. |

[Single writes](../setup/migrations/0028_create_receipts.sql) and
[ordered batches](../setup/migrations/0032_bulk_creates.sql) share a key
namespace for each tenant and owner. Changed content, order or command type
conflicts. A failure during an item or its embedding rolls back the batch
including activity, export records and receipts. A replay returns the original
IDs with `replayed=true`, even if an item has since been deleted. The receipt
does not prove that the item still exists. Access loss blocks replay.

Record the original request, operation key, signed-in account, tenant and
first submission time together. After a timeout or HTTP 503, a caller can
retry the same creation request with the same key and identity during
the 720-hour receipt window. Changing the key risks creating a second item.
If the window has ended or the original submission time is unknown, inspect
the stored tasks and notes before deciding whether to submit again. Escalate
ambiguous matches for user review. Receipts can expire while the created
items remain, so the server offers no exactly-once guarantee beyond 720 hours.

## Consent and scheduling

Chat may propose a status change, deletion or calendar event. A confirmation
string supplied in chat or tool arguments cannot authorize execution. In the
authenticated UI, inspect the exact target IDs, status or slot, then make a
separate decision. Proposals expire after five minutes. Refresh the inbox
before replacing a stale proposal. Keep the original UUID key for an identical
decision retry.

| Endpoint | Request and effect |
|---|---|
| `GET /api/approvals` | Inspect pending specialist proposals for task status changes or deletion of tasks, notes and calendar events. Pending entries include optional `targets` summaries (`id`, `title`, `kind`) aligned with `ids`. A separate booking decision is required for calendar creation. Authenticated task and note creation uses receipts. The workflow's goal command approval is separate. |
| `POST /api/approvals/{approval_id}/approve` or `/decline` | Supply a UUID `Idempotency-Key` and the corresponding `{"confirmation":"APPROVE"}` or `{"confirmation":"DECLINE"}`. A five-minute proposal binds exact target versions. An edited target invalidates approval. A chat reply cannot execute a proposal. |
| `GET /api/bookings` | Inspect pending calendar proposals. Check the title, start, duration, time zone and associated study task before deciding. |
| `POST /api/bookings/{booking_id}/approve` or `/decline` | Use a fresh UUID `Idempotency-Key` with `{"confirmation":"BOOK_EVENT"}` or `{"confirmation":"DECLINE"}`. A successful booking has a positive event ID. A decline leaves the ID empty. |

Competing decisions serialize. Revoked members, viewers, peers and other
tenants cannot act on a pending proposal. A changed target can invalidate
approval even after the change is undone. [The action checks](../setup/migrations/0017_action_approvals.sql)
bind target row versions. [Booking checks](../setup/migrations/0029_calendar_bookings.sql)
also consider the calendar revision, study task, goal, deadline, timezone and
work hours. Never reuse an earlier approval for a refreshed proposal.

### Reviews and study slots

| Endpoint | Request and effect |
|---|---|
| `POST /api/reviews` | Send `{"goal_id":"<uuid>"}` with a UUID `Idempotency-Key`. Read the result at `GET /api/reviews/{review_id}`. |
| `POST /api/reviews/{review_id}/advance` or `/cancel` | Send an empty body. Advance requests task and calendar observations under a 30-second lease. Three attempts are available. Inspect state after a timeout. Start a fresh review if the result is stale. |
| `POST /api/context/search` | Send `{"query":"revision","limit":5}` for lexical results from owned notes. The limit is 1–10. Request `"semantic":true` only with operator-approved `ENABLE_CONTEXT_EMBEDDINGS=true`. Treat excerpts as untrusted evidence. Snippets included in ADK chat can remain in session history until expiry or deletion. |
| `POST /api/learning/plan` | Send `{"goal_id":"<uuid>","minutes_per_task":45,"daily_limit":3}`. For an active goal, preview up to 30 local calendar days within the deadline, using confirmed preferences or UTC and 09:00–18:00 by default. Check missing and unscheduled IDs. No events are booked. |

[The planner](../pacetrellis/learning_api.py) accepts 15–180
minutes per task and 1–8 slots per local day. It checks up to 500 busy events,
splits at UTC offset changes and reports blockers for missing tasks, overdue
work, insufficient capacity or an exhausted check budget. A preview consumes
no check and writes no calendar event.

To propose one slot, send the plan request fields plus the displayed
`version`, `task_id`, `title`, `start` and `timezone` to
`POST /api/bookings/study`. [The booking API](../pacetrellis/booking_api.py)
recomputes the plan. HTTP 409 requires a fresh preview. A successful proposal
still needs a separate booking decision. On a lost proposal response, inspect
pending bookings before proposing again.

### Missing time zones

An unresolved local event that could overlap the requested window blocks
planning with HTTP 409. The chat path rejects skipped or ambiguous wall times.
[The legacy review flow](../setup/migrations/0037_calendar_review.sql)
preserves the original wall time and checks the event's current version.

| Endpoint | Request and effect |
|---|---|
| `GET /api/bookings/legacy` | Open **Settings → Calendar time zones** (linked from Approvals as **Fix missing event time zones**) to load your unzoned events. Older pages use `before_id`. Opening the workspace does not request this list. |
| `POST /api/bookings/legacy/{event_id}/resolve` | Enter the original IANA zone and explicit UTC offset. Review the event version, wall time, offset and UTC instant. For repeated hours, the offset selects the occurrence. Leave an unknown zone or nonexistent time unresolved. The console sends the displayed `version`, `timezone`, `start` and `confirmation` set to `CONFIRM_TIMEZONE`. If the version changed, reopen the event and review the new details. Preview schedules again after resolving an event. |

## Memory and watches

| Control | Behavior |
|---|---|
| `GET /api/memories` | Export unexpired values and provenance. ADK `load_memory` retrieves only relevant confirmed values. |
| `PUT /api/memories/{topic}` | For `timezone`, send `{"value":"Asia/Kolkata","version":0,"confirmation":"SAVE_MEMORY","ttl_days":30}`. Use the returned version for corrections. Other keys are `language`, `time_format` and `work_hours`. TTL is 1–90 days. |
| Observation | `RECORD_OBSERVATION` records typed evidence. Three matching UTC days can become an inference during a scan. It stays outside model retrieval pending explicit confirmation. |
| `DELETE /api/memories/{topic}` | Send the current version and `"confirmation":"FORGET_MEMORY"`. This removes the preference and derived evidence. Prior replies may remain in chat history until session deletion or expiry. |
| `PUT /api/watches/{source}` | Use `task` or `calendar`. Send `{"confirmation":"SUBSCRIBE","timezone":"Asia/Kolkata","quiet_start":"22:00","quiet_end":"07:00","muted":false}`. Quiet hours are an optional pair and defer delivery. Mute discards pending and future events while muted. |
| `GET /api/watches` and `GET /api/watches/inbox` | Read subscriptions and up to 50 delivered notices. Non-synthetic task completions, calendar additions and deletions qualify. Event IDs deduplicate watches. Goal notices have a separate scope and use goal versions. |
| `DELETE /api/watches/{source}` | Drop the subscription and inbox records. Revocation also clears watches. |

For watches, `activity_event_id` identifies the activity record and
`entity_id` identifies the watched task or calendar entry. The legacy
`event_id` is an alias for `activity_event_id`. On a booking, `event_id`
is the `calendar_event_id` of the calendar entry. Match calendar notices
to bookings using `entity_id` and the calendar source.

[ADK memory](../pacetrellis/memory_store.py) retrieves relevant,
confirmed records from the current subject. [Memory settings](../pacetrellis/memory_api.py) require the
current version for changes. [Watch settings](../pacetrellis/watch_api.py)
require explicit subscription and either two distinct quiet-hour boundaries
or neither. Scheduled consolidation and delivery depend on the optional
scanner, which remains disabled while GCP is suspended.
