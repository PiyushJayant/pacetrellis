"""Only owner-approved, relevant memories enter ADK context."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from google.adk.memory.base_memory_service import BaseMemoryService, SearchMemoryResponse
from google.adk.memory.memory_entry import MemoryEntry
from google.adk.sessions import Session
from google.genai import types

from productivity_intelligence.memory_api import relevant_topics, validate_records
from productivity_intelligence.runtime_store import authorize_scope, execute


class ScopedMemoryService(BaseMemoryService):
    """ADK cannot convert untrusted messages or tool output into approved facts."""

    async def add_session_to_memory(self, session: Session) -> None:
        authorize_scope(session.app_name, session.user_id)
        raise PermissionError("Conversation history cannot authorize memory writes.")

    async def add_events_to_memory(
        self,
        *,
        app_name: str,
        user_id: str,
        events,
        session_id=None,
        custom_metadata=None,
    ) -> None:
        authorize_scope(app_name, user_id)
        raise PermissionError("Events cannot authorize memory writes.")

    async def add_memory(
        self,
        *,
        app_name: str,
        user_id: str,
        memories,
        custom_metadata=None,
    ) -> None:
        authorize_scope(app_name, user_id)
        raise PermissionError("Memory writes require a separate approval.")

    async def search_memory(
        self,
        *,
        app_name: str,
        user_id: str,
        query: str,
    ) -> SearchMemoryResponse:
        authorize_scope(app_name, user_id)
        topics = relevant_topics(query)
        if not topics:
            return SearchMemoryResponse(memories=[])
        rows = validate_records(await execute("memory_search", {"topics": topics}))
        entries = [
            MemoryEntry(
                author="user_confirmed",
                content=types.Content(
                    role="user", parts=[types.Part(text=json.dumps({row.topic: row.value}))]
                ),
                timestamp=row.updated_at.isoformat(),
                custom_metadata={"kind": row.kind, "version": row.version},
            )
            for row in rows
            if row.topic in topics
            and row.kind in {"fact", "preference"}
            and row.source == "user_confirmed"
            and row.expires_at > datetime.now(UTC)
        ]
        return SearchMemoryResponse(memories=entries)
