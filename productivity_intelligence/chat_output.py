"""Check complete ADK responses before exposing model text to HTTP clients."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator

from fastapi import Request

from productivity_intelligence.response_validation import REPLY_FAILURE, validate_visible_response

_MAX_BYTES = 1024 * 1024  # Same bounded turn as the console.
_SSE_END = re.compile(rb"\r?\n\r?\n")
_FAILURE = {
    "errorCode": "REPLY_UNAVAILABLE",
    "errorMessage": REPLY_FAILURE,
}


def _checked_event(event: dict) -> dict:
    if not isinstance(event, dict) or any(
        event.get(key) for key in ("error", "errorCode", "errorMessage", "error_message")
    ):
        raise ValueError
    if event.get("partial"):
        # ADK follows deltas with a complete answer. Individual fragments
        # cannot be checked independently (e.g. a header split over tokens).
        return {"partial": True}
    content = event.get("content") or {}
    parts = content.get("parts") or []
    if not isinstance(parts, list) or any(not isinstance(p, dict) for p in parts):
        raise ValueError
    visible = [p for p in parts if not p.get("thought")]
    if len(visible) != len(parts):
        content["parts"] = visible
    # The console concatenates adjacent text parts without a separator.
    text = "".join(p.get("text", "") for p in visible)
    if text and validate_visible_response("", text):
        raise ValueError
    return event


def _encode(value: object, stream: bool) -> bytes:
    body = json.dumps(value, separators=(",", ":"), allow_nan=False).encode()
    return b"data: " + body + b"\n\n" if stream else body


async def _checked_body(chunks: AsyncIterator[bytes], stream: bool) -> AsyncIterator[bytes]:
    pending = bytearray()
    size = 0
    try:
        async for chunk in chunks:
            size += len(chunk)
            if size > _MAX_BYTES:
                raise ValueError
            pending.extend(chunk)
            if not stream:
                continue
            # Network chunk boundaries need not align with SSE or UTF-8.
            while end := _SSE_END.search(pending):
                frame = pending[:end.start()]
                del pending[:end.end()]
                data = b"\n".join(
                    line[5:] for line in frame.splitlines() if line.startswith(b"data:")
                )
                if data:
                    yield _encode(_checked_event(json.loads(data)), True)
        if stream:
            if pending.strip() or not size:
                raise ValueError
        else:
            events = json.loads(pending)
            if not isinstance(events, list) or not events:
                raise ValueError
            yield _encode([_checked_event(event) for event in events], False)
    except (ValueError, TypeError, AttributeError, RecursionError):
        # Never echo the provider payload, parser exception or failed prefix.
        yield _encode(_FAILURE if stream else [_FAILURE], stream)


async def chat_output_middleware(request: Request, call_next):
    response = await call_next(request)
    path = request.scope["path"]
    if request.method == "POST" and path in {"/run", "/run_sse"} and response.status_code == 200:
        # call_next returns a streaming response for both ADK transports.
        if "content-length" in response.headers:
            del response.headers["content-length"]
        response.body_iterator = _checked_body(response.body_iterator, path == "/run_sse")
    return response
