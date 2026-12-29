"""Authenticated, versioned ADK artifacts."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from google.adk.artifacts.base_artifact_service import (
    ArtifactVersion,
    BaseArtifactService,
    ensure_part,
)
from google.adk.errors.input_validation_error import InputValidationError
from google.genai import types

from pacetrellis.identity import require_identity
from pacetrellis.runtime_store import authorize_scope, execute


def _scope(app_name: str, user_id: str, session_id: str | None, filename: str) -> dict[str, str]:
    authorize_scope(app_name, user_id)
    # ADK reserves user: for artifacts shared across this user's sessions.
    name = filename.removeprefix("user:")
    if (
        not name.strip()
        or len(filename) > 255
        or name in {".", ".."}
        or re.search(r"[/\\:\x00-\x1f\x7f]", name)
    ):
        raise InputValidationError("Invalid artifact filename.")
    if filename.startswith("user:"):
        session_id = ""
    elif not session_id:
        raise InputValidationError("Session-scoped artifacts require a session ID.")
    return {"filename": filename, "session_id": session_id}


def _contains_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_contains_nul(k) or _contains_nul(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_contains_nul(item) for item in value)
    return False


def _bounded(value: dict, limit: int) -> None:
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise InputValidationError("Invalid artifact encoding.") from exc
    if len(encoded) > limit or _contains_nul(value):
        raise InputValidationError("Artifact exceeds limits or contains a null character.")


def _data(artifact: types.Part | dict[str, Any]) -> types.Part:
    # Persist data only. In particular, never follow an artifact reference
    # carrying an app, subject or session selected by the sender.
    try:
        part = ensure_part(artifact)
        fields = set(part.model_dump(exclude_none=True))
    except (ValueError, AttributeError, TypeError) as exc:
        raise InputValidationError("Invalid artifact data.") from exc
    if fields == {"text"}:
        return part
    blob = part.inline_data
    if (
        fields == {"inline_data"}
        and blob is not None
        and blob.data is not None
        and blob.mime_type
        and re.fullmatch(r"[\w.+-]+/[\w.+-]+", blob.mime_type)
    ):
        return part
    raise InputValidationError("Provide text or inline data with a MIME type.")


def _version(value: int) -> int:
    if type(value) is not int or not 0 <= value <= 2**31 - 1:
        raise InputValidationError("Invalid artifact version.")
    return value


class TenantArtifactService(BaseArtifactService):
    """Version allocation, authorization and expiration are enforced by the database."""

    async def save_artifact(
        self,
        *,
        app_name: str,
        user_id: str,
        filename: str,
        artifact: types.Part | dict[str, Any],
        session_id: str | None = None,
        custom_metadata: dict[str, Any] | None = None,
    ) -> int:
        scope = _scope(app_name, user_id, session_id, filename)
        part = _data(artifact).model_dump(mode="json", exclude_none=True)
        metadata = custom_metadata if custom_metadata is not None else {}
        if not isinstance(metadata, dict):
            raise InputValidationError("Invalid artifact metadata.")
        _bounded(metadata, 4096)
        _bounded(part, 512 * 1024)
        result = await execute("artifact_save", dict(scope, part=part, metadata=metadata))
        return _version(result["version"])

    async def load_artifact(
        self,
        *,
        app_name: str,
        user_id: str,
        filename: str,
        session_id: str | None = None,
        version: int | None = None,
    ) -> types.Part | None:
        scope = _scope(app_name, user_id, session_id, filename)
        if version is not None:
            _version(version)
        result = await execute("artifact_load", dict(scope, version=version))
        if not result:
            return None
        if version is not None and _version(result["version"]) != version:
            raise RuntimeError("Artifact version mismatch.")
        return _data(result["part"])

    async def delete_artifact(
        self,
        *,
        app_name: str,
        user_id: str,
        filename: str,
        session_id: str | None = None,
    ) -> None:
        await execute("artifact_delete", _scope(app_name, user_id, session_id, filename))

    async def list_artifact_keys(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str | None = None,
    ) -> list[str]:
        authorize_scope(app_name, user_id)
        result = await execute("artifact_keys", {"session_id": session_id or ""})
        return sorted(result["keys"])

    async def list_artifact_versions(
        self,
        *,
        app_name: str,
        user_id: str,
        filename: str,
        session_id: str | None = None,
    ) -> list[ArtifactVersion]:
        scope = _scope(app_name, user_id, session_id, filename)
        result = await execute("artifact_versions", scope)
        # Keep canonical URIs distinct across tenants without exposing subject IDs.
        key = uuid.uuid5(require_identity().tenant_id, json.dumps([user_id, scope]))
        return [
            ArtifactVersion(
                version=_version(row["version"]),
                canonical_uri=f"alloydb://artifacts/{key}/versions/{row['version']}",
                create_time=float(row["created_at"]),
                custom_metadata=row["metadata"],
                mime_type=row.get("mime_type"),
            )
            for row in sorted(result["versions"], key=lambda item: item["version"])
        ]

    async def list_versions(
        self,
        *,
        app_name: str,
        user_id: str,
        filename: str,
        session_id: str | None = None,
    ) -> list[int]:
        versions = await self.list_artifact_versions(
            app_name=app_name,
            user_id=user_id,
            filename=filename,
            session_id=session_id,
        )
        return [item.version for item in versions]

    async def get_artifact_version(
        self,
        *,
        app_name: str,
        user_id: str,
        filename: str,
        session_id: str | None = None,
        version: int | None = None,
    ) -> ArtifactVersion | None:
        if version is not None:
            _version(version)
        versions = await self.list_artifact_versions(
            app_name=app_name,
            user_id=user_id,
            filename=filename,
            session_id=session_id,
        )
        return next(
            (v for v in reversed(versions) if version is None or v.version == version), None
        )
