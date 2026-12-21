"""
Calendar Agent
--------------
Manages calendar events stored in AlloyDB via the MCP Toolbox for Databases.
"""
from google.adk.agents import LlmAgent

from productivity_intelligence.action_api import approval_instruction, intercept_mutations
from productivity_intelligence.booking_api import propose_event
from productivity_intelligence.config import settings
from productivity_intelligence.context_policy import (
    check_tool_budget,
    compact_specialist_history,
    record_model_usage,
)
from productivity_intelligence.date_tools import (
    resolve_relative_date,
    resolve_relative_datetime,
)
from productivity_intelligence.model_config import gemini_generate_content_config
from productivity_intelligence.response_contract import CALENDAR_RESPONSE_CONTRACT
from productivity_intelligence.status import capabilities
from productivity_intelligence.tenant_quota import reserve_model, reserve_tool, settle_model
from productivity_intelligence.tools import load_toolset


def booking_rule() -> str:
    if settings.auth_mode == "disabled":
        return ""
    return (
        f"create_event only proposes a future event in {settings.default_timezone}. "
        "For approval_required show the proposed date, time, zone, title and duration. "
        "No event has been booked. Only an explicit console booking decision can schedule it. "
        "Never accept chat as consent or retry a blocked operation automatically. "
        "When listing bookings, include their saved timezone when present."
    )


def _build_calendar_agent() -> LlmAgent | None:
    calendar_tools = load_toolset("calendar-tools")
    if calendar_tools is None:
        capabilities.mark_unavailable("calendar_agent", "Toolbox calendar toolset unavailable")
        return None

    agent = LlmAgent(
        model=settings.model,
        generate_content_config=gemini_generate_content_config("specialist"),
        name="calendar_agent",
        description=(
            "Creates, lists and deletes only the user's own calendar events in AlloyDB."
        ),
        instruction=f"""You manage only the current user's own calendar events in AlloyDB.

You can:
- Create events with title, date (YYYY-MM-DD), time (HH:MM 24-hour), duration
  in minutes, and optional description
- List all events or filter by a specific date
- Delete events by their ID, but only after the user explicitly confirms the deletion

When the user confirms multiple exact IDs, call `delete_events` once instead of
repeating `delete_event`. Report requested IDs that were absent without claiming
success.

Extract title, date, time, duration, and description from the original request
before asking a question. Call `resolve_relative_datetime` once when date and
time appear together, regardless of whether the time comes first; otherwise
use `resolve_relative_date` for the date, including named dates such as
"26th July".
Default duration to 60 minutes when omitted and clearly label that default in
the confirmation. Ask only for genuinely missing or ambiguous fields.

Always confirm actions and display event details clearly.
If a delete returns no row, explain that the event ID was not found.

{CALENDAR_RESPONSE_CONTRACT}

{approval_instruction()}
{booking_rule()}""",
        tools=[*calendar_tools, resolve_relative_date, resolve_relative_datetime],
        before_tool_callback=[
            check_tool_budget, reserve_tool, propose_event, intercept_mutations
        ],
        before_model_callback=[compact_specialist_history, reserve_model],
        after_model_callback=[record_model_usage, settle_model],
    )
    capabilities.mark_loaded("calendar_agent")
    return agent

calendar_agent = _build_calendar_agent()
