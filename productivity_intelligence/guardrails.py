"""Deterministic tool-execution guardrails independent of model compliance."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

# JavaScript cannot distinguish consecutive numeric IDs at or above this value.
BROWSER_ID_LIMIT = 2**53

# Only side-effect free operations share the identical-read limit. Every call,
# including agent transfers, writes and approval proposals, uses the total limit.
READ_TOOLS = frozenset({
    "list_tasks", "list_notes", "list_events", "search_notes_semantic",
    "resolve_relative_date", "resolve_relative_datetime", "resolve_reporting_period",
    "get_productivity_trends", "load_memory", "search_note_evidence",
    "read_goal_review", "propose_task_plan",
})


def read_fingerprint(name: str, args: dict[str, Any]) -> bytes | None:
    """Group exact JSON reads without retaining raw tool arguments."""
    if name not in READ_TOOLS:
        return None
    encoded = json.dumps((name, args), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("ascii")).digest()


DESTRUCTIVE_TOOL_ID_ARGUMENT = {
    "delete_task": "task_id",
    "delete_tasks": "task_ids",
    "delete_note": "note_id",
    "delete_notes": "note_ids",
    "delete_event": "event_id",
    "delete_events": "event_ids",
}
APPROVAL_TARGETS = {
    **DESTRUCTIVE_TOOL_ID_ARGUMENT,
    "update_task_status": "task_id",
    "update_tasks_status": "task_ids",
}
TASK_STATES = ("pending", "in_progress", "done")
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


def approval_arguments(operation: str, args: dict[str, Any]) -> dict[str, Any]:
    """Translate a specialist call into an exact, bounded proposal without identity fields."""
    field = APPROVAL_TARGETS[operation]
    update = operation not in DESTRUCTIVE_TOOL_ID_ARGUMENT
    if set(args) != ({field, "status"} if update else {field}):
        raise ValueError("Unexpected action fields")
    value = args[field]
    if field.endswith("_ids"):
        if not isinstance(value, str) or len(value) > 1024 or not re.fullmatch(
            r"[1-9][0-9]{0,18}(?:, *[1-9][0-9]{0,18}){0,31}", value
        ):
            raise ValueError("Malformed selection")
        ids = [int(item) for item in value.split(",")]
    else:
        ids = [value]
    if any(type(i) is not int or not 0 < i < BROWSER_ID_LIMIT for i in ids) or (
        len(set(ids)) != len(ids)
    ):
        raise ValueError("Invalid target IDs")
    payload: dict[str, Any] = {"operation": operation, "ids": ids}
    if update:
        if args["status"] not in TASK_STATES:
            raise ValueError("Unsupported task status")
        payload["status"] = args["status"]
    return payload
