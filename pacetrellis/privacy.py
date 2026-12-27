"""Private privacy-request operations backed by fixed Toolbox SQL tools."""

from __future__ import annotations

import atexit
import uuid
from typing import Any

from pacetrellis.toolbox_store import ToolboxStore, decode_rows


class PrivacyConflictError(RuntimeError):
    """A privacy request violates an authorization or lifecycle invariant."""


class PrivacyUnavailableError(RuntimeError):
    """The private persistence capability is temporarily unavailable."""


class ToolboxPrivacyStore(ToolboxStore):
    """Invoke non-model-visible privacy tools with server-derived identities."""

    def _invoke(self, name: str, **parameters: object) -> list[dict[str, Any]]:
        try:
            return decode_rows(self._tool(name)(**parameters))
        except Exception as error:
            message = str(error).lower()
            if any(
                marker in message
                for marker in (
                    "42501",
                    "23514",
                    "22023",
                    "not authorized",
                    "last tenant owner",
                )
            ):
                raise PrivacyConflictError("privacy request violates tenant policy") from error
            raise PrivacyUnavailableError(
                "privacy request persistence is temporarily unavailable"
            ) from error

    def request_erasure(
        self,
        *,
        tenant_id: uuid.UUID,
        actor_subject_id: uuid.UUID,
        target_subject_id: uuid.UUID,
    ) -> dict[str, Any]:
        rows = self._invoke(
            "request_subject_erasure",
            tenant_id=str(tenant_id),
            actor_subject_id=str(actor_subject_id),
            target_subject_id=str(target_subject_id),
        )
        if len(rows) != 1:
            raise PrivacyConflictError("privacy request was not created")
        return rows[0]

    def list_erasure_requests(
        self, *, tenant_id: uuid.UUID, actor_subject_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        return self._invoke(
            "list_subject_erasure_requests",
            tenant_id=str(tenant_id),
            actor_subject_id=str(actor_subject_id),
        )


privacy_store = ToolboxPrivacyStore()
atexit.register(privacy_store.close)
