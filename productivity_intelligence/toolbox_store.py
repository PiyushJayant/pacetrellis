"""Lazy private Toolbox clients for fixed, server-selected database operations."""

from __future__ import annotations

import json
import threading
from typing import Any

from toolbox_core import ToolboxSyncClient

from productivity_intelligence.config import settings
from productivity_intelligence.google_auth_headers import RefreshingGoogleAuthHeaders


def decode_rows(value: str) -> list[dict[str, Any]]:
    decoded = json.loads(value)
    if decoded is None:
        return []
    if isinstance(decoded, dict):
        for key in ("rows", "result", "data"):
            if isinstance(decoded.get(key), list):
                decoded = decoded[key]
                break
        else:
            return [decoded]
    if not isinstance(decoded, list) or not all(isinstance(row, dict) for row in decoded):
        raise ValueError("Invalid Toolbox response shape")
    return decoded


class ToolboxStore:
    """Keep the authenticated client, lock and tool cache private to each store."""

    def __init__(self) -> None:
        self._headers = RefreshingGoogleAuthHeaders(audience=settings.toolbox_audience)
        self._client: ToolboxSyncClient | None = None
        self._tools: dict[str, Any] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            client, self._client = self._client, None
            self._tools.clear()
        if client is not None:
            client.close()

    def _tool(self, name: str):
        with self._lock:
            if self._client is None:
                self._client = ToolboxSyncClient(
                    settings.toolbox_url,
                    client_headers={"Authorization": self._headers.authorization},
                )
            if name not in self._tools:
                self._tools[name] = self._client.load_tool(name)
            return self._tools[name]
