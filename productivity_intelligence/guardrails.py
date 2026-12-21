"""Deterministic tool-execution guardrails independent of model compliance."""

from __future__ import annotations

import re
from typing import Any

DESTRUCTIVE_TOOL_ID_ARGUMENT = {
    "delete_task": "task_id",
    "delete_tasks": "task_ids",
    "delete_note": "note_id",
    "delete_notes": "note_ids",
    "delete_event": "event_id",
    "delete_events": "event_ids",
}
_RESOURCE = {
    "task": r"(?:tasks?|to-?dos?)",
    "note": r"notes?",
    "event": r"(?:(?:calendar )?events?|meetings?|appointments?)",
}
_DELETE = r"(?:delete|remove|cancel|erase|purge|deletion of)"
_CONFIRM = r"(?:yes,? )?(?:i )?(?:confirm(?:ed)?|proceed(?: with)?|do it)"
_NUMBER = r"#?[1-9][0-9]{0,18}"
_SELECTION = rf"(?:ids?:? )?{_NUMBER}(?:(?:, ?(?:and )?| and | & ){_NUMBER})*"
AFFIRMATIVE_CONFIRMATION = re.compile(
    r"^\s*(?:yes(?:,\s*(?:confirm|confirmed|proceed|do it))?|"
    r"confirm(?:ed)?|proceed|do it)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def _content_text(content: Any) -> str:
    """Only a plain user turn can authorize a deletion."""
    parts = getattr(content, "parts", None) or []
    if getattr(content, "role", "user") != "user" or len(parts) != 1:
        return ""
    part = parts[0]
    if getattr(part, "thought", False) or any(
        getattr(part, field, None) is not None
        for field in ("function_call", "function_response", "inline_data", "file_data")
    ):
        return ""
    text = getattr(part, "text", None)
    if not isinstance(text, str):
        return ""
    return " ".join(text.lower().split()).removesuffix(".").removesuffix("!")


def _ids(value: str) -> set[int]:
    """Parse a whole selection, rejecting duplicate, partial and out-of-range IDs."""
    if not re.fullmatch(_SELECTION, value):
        return set()
    numbers = [int(item) for item in re.findall(r"[0-9]+", value)]
    if len(set(numbers)) != len(numbers) or max(numbers) > 2**63 - 1:
        return set()
    return set(numbers)


def _confirmed(tool_context: Any, resource: str, requested: set[int]) -> bool:
    current = _content_text(getattr(tool_context, "user_content", None))
    if not current or not requested:
        return False
    # Match entire commands. Quoted instructions, negation, and incidental dates
    # or numbers must never be interpreted as consent.
    command = rf"(?:please )?{_DELETE} (?:the |my )?{resource}"
    direct = re.fullmatch(
        rf"(?:(?P<prefix>{_CONFIRM})[:,]? )?{command} (?P<ids>{_SELECTION})"
        rf"(?:[,.]? (?P<suffix>{_CONFIRM}))?",
        current,
    )
    if direct:
        return bool(direct["prefix"] or direct["suffix"]) and _ids(direct["ids"]) == requested

    session = getattr(tool_context, "session", None)
    messages = [
        _content_text(getattr(event, "content", None))
        for event in (getattr(session, "events", None) or [])[-30:]
        if getattr(event, "author", None) == "user"
    ]
    # ADK appends the user event before executing the tool callback.
    if len(messages) < 2 or messages[-1] != current:
        return False
    previous = messages[-2]
    exact = re.fullmatch(rf"{command} ({_SELECTION})", previous)
    if AFFIRMATIVE_CONFIRMATION.fullmatch(current):
        return bool(exact and _ids(exact[1]) == requested)

    selection = re.fullmatch(rf"(?:{_CONFIRM} )?(?:{resource} )?({_SELECTION})", current)
    if not selection or _ids(selection[1]) != requested:
        return False
    if exact:
        return _ids(exact[1]) == requested
    # Preserve the interactive "delete all notes / show notes / 2 and 5"
    # flow. A different action or resource breaks that pending selection.
    if len(messages) >= 3 and re.fullmatch(rf"(?:show|list) (?:all )?{resource}", previous):
        previous = messages[-3]
    return bool(re.fullmatch(rf"(?:please )?{_DELETE} (?:all )?(?:my )?{resource}", previous))


def enforce_destructive_confirmation(
    tool: Any,
    args: dict[str, Any],
    tool_context: Any,
) -> dict[str, Any] | None:
    """Block destructive tools unless exact IDs are grounded in user confirmation."""

    tool_name = getattr(tool, "name", "")
    id_argument = DESTRUCTIVE_TOOL_ID_ARGUMENT.get(tool_name)
    if id_argument is None:
        return None

    resource = id_argument.split("_")[0]
    value = args.get(id_argument)
    requested_ids: set[int] = set()
    if id_argument.endswith("_ids"):
        if isinstance(value, str) and re.fullmatch(r"[0-9]+(?:, *[0-9]+)*", value):
            requested_ids = _ids(value)
    elif isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**63:
        requested_ids = {value}
    if _confirmed(tool_context, _RESOURCE[resource], requested_ids):
        return None

    targets = ", ".join(str(item) for item in sorted(requested_ids))
    return {
        "status": "confirmation_required",
        "message": (
            f"Deletion was not executed. Ask the user to confirm the exact {resource} "
            f"IDs by saying 'Confirm delete {resource} {targets or '<IDs>'}'."
        ),
    }
