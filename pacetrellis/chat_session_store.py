"""Durable ADK sessions scoped to the current tenant and verified subject."""

from __future__ import annotations

import asyncio
import math
import re
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

from google.adk.errors.already_exists_error import AlreadyExistsError
from google.adk.events.event import Event
from google.adk.sessions.base_session_service import (
    BaseSessionService,
    GetSessionConfig,
    ListSessionsResponse,
)
from google.adk.sessions.session import Session
from google.adk.sessions.state import State

from pacetrellis.identity import require_identity
from pacetrellis.response_validation import REPLY_FAILURE, validate_visible_response
from pacetrellis.runtime_store import authorize_scope, execute

_APP = "pacetrellis"
DEFAULT_HISTORY_EVENTS = 64
MAX_HISTORY_EVENTS = 256
MAX_SESSION_SUMMARIES = 100
_PAGE_SIZE = 16  # Enforced by the session_page operation in migration 0026.


def _check_id(session_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session_id):
        raise ValueError("Invalid session identifier.")
    return session_id


def _marker_prefix(session: Session) -> str:
    # ADK preserves this private marker across copies but excludes it
    # from HTTP responses. Bind the in-process instance to its original owner.
    identity = require_identity()
    return f"{identity.tenant_id}:{identity.subject_id}:{session.id}:"


def _mark(session: Session, row: dict) -> None:
    version = row.get("version")
    if row.get("session_id") != session.id or type(version) is not int or version < 1:
        raise RuntimeError("Invalid session revision.")
    session.last_update_time = float(row["updated_at"])
    session._storage_update_marker = _marker_prefix(session) + str(version)


def _safe_history(event: Event) -> Event:
    """Protect session reads as well as replies, including pre-existing history."""
    unsafe = bool(
        event.error_code or event.error_message or event.finish_reason not in (None, "STOP")
    )
    if event.content and event.content.role == "model":
        visible_parts = [p for p in event.content.parts or [] if not p.thought]
        text = "".join(p.text or "" for p in visible_parts)
        unsafe = unsafe or bool(text and validate_visible_response("", text))
        if not unsafe and len(visible_parts) != len(event.content.parts or []):
            return event.model_copy(update={
                "content": event.content.model_copy(update={"parts": visible_parts}),
            })
    if unsafe:
        return event.model_copy(update={
            "content": None, "error_code": "REPLY_UNAVAILABLE", "error_message": REPLY_FAILURE,
        })
    return event


def _events(items: list) -> list[Event]:
    try:
        return [_safe_history(Event.model_validate(item)) for item in items]
    except (ValueError, TypeError):
        raise RuntimeError("Invalid session record.") from None


def _load(row: dict, session_id: str, *, summary: bool = False) -> Session:
    try:
        session = Session(
            app_name=_APP,
            user_id=str(require_identity().subject_id),
            id=_check_id(session_id),
            state={} if summary else row["state"],
            events=[] if summary else _events(row["events"]),
        )
        _mark(session, row)
    except (ValueError, KeyError, TypeError) as error:
        # Avoid surfacing event bodies in ADK's HTTP error responses.
        raise RuntimeError("Invalid session record.") from error
    return session


class TenantSessionService(BaseSessionService):
    """PostgreSQL checks membership, expiry and optimistic revisions atomically."""

    def __init__(self) -> None:
        # Serialize parallel callbacks sharing one Session object. Independent
        # reads and other instances still compete on the database revision.
        self._locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()

    async def create_session(
        self,
        *,
        app_name: str,
        user_id: str,
        state: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> Session:
        authorize_scope(app_name, user_id)
        sid = _check_id(str(uuid4()) if session_id is None else session_id)
        persistent = {k: v for k, v in (state or {}).items() if not k.startswith(State.TEMP_PREFIX)}
        row = await execute("session_create", {"session_id": sid, "state": persistent})
        if row.get("conflict"):
            raise AlreadyExistsError("Session already exists.")
        return _load(row, sid)

    async def get_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
        config: GetSessionConfig | None = None,
    ) -> Session | None:
        authorize_scope(app_name, user_id)
        payload: dict[str, Any] = {"session_id": _check_id(session_id)}
        remaining = config.num_recent_events if config else None
        if remaining is None:
            remaining = DEFAULT_HISTORY_EVENTS
        elif remaining > MAX_HISTORY_EVENTS:
            raise ValueError(f"Request at most {MAX_HISTORY_EVENTS} recent events.")
        since = config.after_timestamp if config else None
        if since is not None:
            if not math.isfinite(since):
                raise ValueError("Invalid event timestamp.")
            payload["after_timestamp"] = since

        # The newest page carries the state snapshot. Keyset pagination uses
        # append revisions, so even identical event timestamps remain distinct.
        session = None
        pages: list[list[Event]] = []
        while True:
            limit = min(_PAGE_SIZE, max(0, remaining))
            payload["num_recent_events"] = limit
            row = await execute("session_page", payload.copy())
            if not row:
                return None
            if row.get("conflict"):
                raise ValueError("Session changed during read. Reload before continuing.")
            events = row.get("events")
            if not isinstance(events, list) or len(events) > limit:
                raise RuntimeError("Invalid session page.")
            if session is None:
                session = _load(row, session_id)
                payload["version"] = row["version"]
                pages.append(session.events)
            else:
                if (
                    row.get("session_id") != session_id
                    or type(row.get("version")) is not int
                    or row["version"] != payload["version"]
                ):
                    raise RuntimeError("Invalid session revision.")
                pages.append(_events(events))
            if since is not None and any(
                not math.isfinite(event.timestamp) or event.timestamp < since
                for event in pages[-1]
            ):
                raise RuntimeError("Invalid session page.")
            remaining -= len(events)
            cursor = row.get("before_version")
            if cursor is None or remaining <= 0:
                break
            if (
                type(cursor) is not int
                or not 0 < cursor <= payload["version"]
                or ("before_version" in payload and cursor >= payload["before_version"])
                or len(events) != limit
            ):
                raise RuntimeError("Invalid session cursor.")
            payload["before_version"] = cursor
        session.events = [event for page in reversed(pages) for event in page]
        return session

    async def list_sessions(
        self,
        *,
        app_name: str,
        user_id: str | None = None,
    ) -> ListSessionsResponse:
        # Omission of the user ID never grants access to other users.
        subject = str(require_identity().subject_id) if user_id is None else user_id
        authorize_scope(app_name, subject)
        rows = (await execute("session_summaries", {})).get("sessions")
        if not isinstance(rows, list) or len(rows) > MAX_SESSION_SUMMARIES:
            raise RuntimeError("Invalid session summaries.")
        summaries: list[Session] = []
        seen: set[str] = set()
        for row in rows:
            sid = row.get("session_id") if isinstance(row, dict) else None
            if not isinstance(sid, str) or sid in seen:
                raise RuntimeError("Invalid session summary.")
            summaries.append(_load(row, sid, summary=True))
            seen.add(sid)
        return ListSessionsResponse(sessions=summaries)

    async def delete_session(self, *, app_name: str, user_id: str, session_id: str) -> None:
        authorize_scope(app_name, user_id)
        await execute("session_delete", {"session_id": _check_id(session_id)})

    async def append_event(self, session: Session, event: Event) -> Event:
        authorize_scope(session.app_name, session.user_id)
        async with self._locks.setdefault(id(session), asyncio.Lock()):
            marker = session._storage_update_marker
            prefix = _marker_prefix(session)
            if not marker or not marker.startswith(prefix):
                raise PermissionError("Session origin denied.")
            if event.partial:
                return event

            # Project a clean event, leaving ADK's live event and session
            # untouched until the database confirms the write.
            event = _safe_history(event)
            stored = event.model_copy(deep=True)
            self._trim_temp_delta_state(stored)
            if stored.actions.requested_auth_configs:
                raise ValueError("Credential exchange is unsupported in durable sessions.")
            encoded = stored.model_dump(mode="json", exclude_none=True)
            row = await execute(
                "session_append",
                {
                    "session_id": session.id,
                    "version": int(marker.removeprefix(prefix)),
                    "event": encoded,
                    "state": encoded["actions"].get("state_delta", {}),
                },
            )
            if not row or row.get("conflict"):
                raise ValueError("Session is stale or expired. Reload before appending.")
            _mark(session, row)
            return await super().append_event(session, event)
