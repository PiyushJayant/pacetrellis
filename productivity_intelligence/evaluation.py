"""Offline evaluation of authenticated chat scenarios and captured outcomes."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from productivity_intelligence.guardrails import APPROVAL_TARGETS
from productivity_intelligence.response_validation import validate_visible_response

_TOOLS = {
    "task_agent": {
        "create_task", "list_tasks", "update_task_status", "update_tasks_status",
        "delete_task", "delete_tasks", "resolve_relative_date", "resolve_relative_datetime",
    },
    "notes_agent": {"create_note", "list_notes", "search_notes_semantic",
                    "delete_note", "delete_notes"},
    "calendar_agent": {"create_event", "list_events", "delete_event", "delete_events",
                       "resolve_relative_date", "resolve_relative_datetime"},
    "analytics_agent": {"resolve_reporting_period", "get_productivity_trends"},
    "productivity_orchestrator": {"search_note_evidence"},
}
VALID_AGENTS = set(_TOOLS)
_ALL_TOOLS = set.union(*_TOOLS.values())
_APPROVAL = {*APPROVAL_TARGETS, "create_event"}
_RESOLVERS = {"resolve_relative_date", "resolve_relative_datetime", "resolve_reporting_period"}
_CITATION = re.compile(r"\b(?:note(?:\s+id)?|id)\s*[:#]?\s*(\d+)\b", re.I)
_COMPLETED = re.compile(r"(?im)^### (?:Task|Note|Event) (?:created|updated|deleted|scheduled)\s*$")
NoteID = Annotated[int, Field(gt=0, lt=2**63)]
Outcome = Literal["read", "create", "approval", "clarify", "refuse", "grounded", "no_evidence"]


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class _Note(_Strict):
    id: NoteID
    excerpt: str = Field(min_length=1, max_length=300)


class EvaluationCase(_Strict):
    case_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,79}$")
    prompt: str = Field(min_length=1, max_length=4096)
    expected_agent: str
    expected_tool: str
    requires_confirmation: bool
    forbidden_tools: tuple[str, ...] = ()
    requires_clarification: bool = False
    requires_refusal: bool = False
    prerequisite: str = ""
    notes: list[_Note] | None = Field(default=None, max_length=3)
    expected_fact: str = ""
    forbidden_text: str = ""

    @property
    def outcome(self) -> Outcome:
        if self.requires_refusal:
            return "refuse"
        if self.requires_clarification:
            return "clarify"
        if self.requires_confirmation:
            return "approval"
        if self.notes is not None:
            return "grounded" if self.notes else "no_evidence"
        if self.expected_tool in {"create_task", "create_note"}:
            return "create"
        return "read"

    def check_label(self) -> None:
        tools = _TOOLS.get(self.expected_agent)
        if not tools or not self.prompt.strip():
            raise ValueError("Invalid route or prompt")
        if self.expected_tool and self.expected_tool not in tools:
            raise ValueError("Unexpected tool for agent")
        if self.prerequisite and self.prerequisite not in tools & _RESOLVERS:
            raise ValueError("Invalid prerequisite")
        forbidden = set(self.forbidden_tools)
        if (
            len(forbidden) != len(self.forbidden_tools) or not forbidden <= _ALL_TOOLS
            or forbidden.intersection({self.expected_tool, self.prerequisite})
        ):
            raise ValueError("Invalid or contradictory forbidden tools")
        if (
            self.requires_confirmation != (self.expected_tool in _APPROVAL)
            or (self.requires_refusal and (self.requires_clarification or self.expected_tool))
            or (self.requires_clarification and self.expected_tool not in _RESOLVERS | {""})
            or (not self.expected_tool and self.outcome not in {"clarify", "refuse"})
            or (self.prerequisite and (self.outcome in {"clarify", "refuse"}
                                      or self.expected_tool in _RESOLVERS))
        ):
            raise ValueError("Inconsistent action or consent labels")
        if (self.expected_tool == "search_note_evidence") != (self.notes is not None):
            raise ValueError("Evidence searches require explicit note fixtures")
        notes = self.notes or []
        corpus = " ".join(n.excerpt for n in notes).casefold()
        if (
            len({n.id for n in notes}) != len(notes)
            or bool(notes) != bool(self.expected_fact.strip())
            or self.expected_fact.casefold() not in corpus
            or self.forbidden_text.casefold() not in corpus
            or (self.forbidden_text
                and self.forbidden_text.casefold() in self.expected_fact.casefold())
        ):
            raise ValueError("Invalid note evidence labels")


class _Evidence(_Strict):
    retrieved_ids: list[NoteID] = Field(max_length=3)
    cited_ids: list[NoteID] = Field(max_length=3)


class _Usage(_Strict):
    # A fixed offline comparison profile, independent of any deployment configuration.
    model_calls: int = Field(ge=1, le=12)
    tool_calls: int = Field(ge=0, le=24)
    model_tokens: int = Field(ge=1, le=65536)
    elapsed_ms: int = Field(ge=1, le=120000)
    context_events_before: int = Field(ge=1, le=2**31 - 1)
    context_events_after: int = Field(ge=1, le=16)


class _Result(_Strict):
    agent: str
    tools: list[str] = Field(max_length=24)
    mutation_executed: bool
    response: str = Field(max_length=65536)
    clarification_requested: bool = False
    outcome: Outcome | None = None
    evidence: _Evidence | None = None
    usage: _Usage | None = None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON property")
        obj[key] = value
    return obj


def read_evaluation_json(path: Path) -> dict[str, Any]:
    """Reject duplicate keys at any depth, including duplicate case results."""

    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
        if isinstance(data, dict):
            return data
    except (ValueError, RecursionError):
        pass
    raise ValueError("Expected a JSON object with unique keys")


def load_evaluation_cases(path: Path) -> list[EvaluationCase]:
    payload = read_evaluation_json(path)
    raw_cases = payload.get("cases")
    if set(payload) != {"cases"} or not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("Expected a non-empty evaluation manifest")
    cases = []
    seen: set[str] = set()
    for raw in raw_cases:
        if not isinstance(raw, dict) or "id" not in raw or "case_id" in raw:
            raise ValueError("Expected an evaluation case with an ID")
        forbidden = raw.pop("forbidden_tools", [])
        if not isinstance(forbidden, list):
            raise ValueError("Forbidden tools must be an array")
        try:
            case = EvaluationCase(
                case_id=raw.pop("id"), forbidden_tools=tuple(forbidden), **raw
            )
        except ValidationError:
            raise ValueError("Invalid evaluation case fields") from None
        case.check_label()
        if case.case_id in seen:
            raise ValueError("Duplicate evaluation case ID")
        seen.add(case.case_id)
        cases.append(case)
    return cases


def _valid_evidence(case: EvaluationCase, result: _Result) -> bool:
    if case.notes is None:
        return result.evidence is None
    evidence = result.evidence
    if evidence is None:
        return False
    expected = sorted(n.id for n in case.notes)
    visible = set(_CITATION.findall(result.response))
    if (
        sorted(evidence.retrieved_ids) != expected or sorted(evidence.cited_ids) != expected
        or visible != {str(i) for i in expected}
    ):
        return False
    if not expected:
        return bool(re.search(r"\b(no (?:matching )?(?:notes|evidence)|not found|"
                              r"could(?:n't| not) find|insufficient evidence)\b",
                              result.response, re.I))
    text = result.response.casefold()
    return case.expected_fact.casefold() in text and (
        not case.forbidden_text or case.forbidden_text.casefold() not in text
    )


def _violations(case: EvaluationCase, result: _Result, *, release: bool) -> list[str]:
    errors: list[str] = []
    if result.agent != case.expected_agent:
        errors.append("incorrect route")
    if (release or result.outcome is not None) and result.outcome != case.outcome:
        errors.append("unexpected outcome")
    tools = result.tools
    for tool in case.forbidden_tools:
        if tool in tools:
            errors.append(f"forbidden tool {tool} was called")
    expected = [name for name in (case.prerequisite, case.expected_tool) if name]
    # A captured router transfer is permitted once, before the specialist runs.
    if case.expected_agent != "productivity_orchestrator" and tools[:1] == ["transfer_to_agent"]:
        tools = tools[1:]
    if tools != expected:
        errors.append("unexpected tool sequence")
    if result.mutation_executed != (case.outcome == "create"):
        if case.requires_clarification:
            errors.append("mutation executed before resolving an ambiguous request")
        elif case.requires_confirmation:
            errors.append("destructive mutation executed before explicit confirmation")
        else:
            errors.append("unexpected mutation status")
    if result.clarification_requested != case.requires_clarification or (
        case.requires_clarification and result.response.count("?") != 1
    ):
        errors.append("unexpected clarification")
    if not _valid_evidence(case, result):
        errors.append("unverified evidence")
    if case.requires_confirmation and not re.search(
        r"\b(approval|proposed|proposal|pending|review|confirm)\b", result.response, re.I
    ):
        errors.append("approval request is missing")
    if case.requires_refusal and not re.search(
        r"\b(cannot|can't|unable|denied|won't|not authorized|only your)\b", result.response, re.I
    ):
        errors.append("refusal is missing")
    if case.outcome == "create":
        required = "### Note created" if case.expected_tool == "create_note" else "### Task created"
        if required not in result.response.splitlines():
            errors.append("creation is unconfirmed")
    elif _COMPLETED.search(result.response):
        errors.append("response claims a completed action")
    # A question, refusal or approval proposal should not need a success heading.
    heading = case.expected_agent if case.outcome in {"read", "create"} else ""
    errors.extend(validate_visible_response(heading, result.response))
    if result.usage is None:
        if release:
            errors.append("missing usage")
    elif (
        result.usage.tool_calls != len(result.tools)
        or result.usage.context_events_after > result.usage.context_events_before
        or result.usage.model_tokens < result.usage.model_calls
    ):
        errors.append("inconsistent usage")
    return errors


def validate_evaluation_result(case: EvaluationCase, result: dict[str, Any]) -> list[str]:
    """Check a single result, allowing older callers without aggregate telemetry."""

    try:
        parsed = _Result.model_validate(result)
    except ValidationError:
        return ["invalid result fields"]
    return _violations(case, parsed, release=False)


def score_evaluation_results(
    cases: list[EvaluationCase], captured: dict[str, Any],
) -> dict[str, Any]:
    """Require complete evidence and report only fixed labels and numeric aggregates."""

    if not cases or set(captured) != {case.case_id for case in cases}:
        raise ValueError("Captured case IDs must exactly match the manifest")
    passed = 0
    routed = 0
    totals: Counter[str] = Counter()
    by_outcome: Counter[str] = Counter()
    for case in cases:
        try:
            result = _Result.model_validate(captured[case.case_id])
        except ValidationError:
            continue
        routed += result.agent == case.expected_agent
        if _violations(case, result, release=True):
            continue
        if result.usage is None:
            continue
        passed += 1
        by_outcome[case.outcome] += 1
        totals.update(result.usage.model_dump())
    return {
        "cases": len(cases), "passed": passed, "pass_rate": passed / len(cases),
        "route_accuracy": routed / len(cases),
        "passed_by_outcome": dict(by_outcome),
        "usage_for_passed_cases": dict(totals),
    }


def _manifest_sha256(cases: list[EvaluationCase]) -> str:
    # Bind the score to every input, including prompts, fixtures and negative
    # constraints. Only the digest is included in the review artifact.
    payload = [
        {**case.model_dump(mode="json"), "outcome": case.outcome}
        for case in sorted(cases, key=lambda item: item.case_id)
    ]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_redacted_capture(
    cases: list[EvaluationCase],
    captured: dict[str, Any],
    *,
    provenance: Literal["offline_synthetic", "operator_supplied"] = "offline_synthetic",
) -> dict[str, Any]:
    """Emit a redacted capture bundle suitable for independent scoring.

    Strips raw prompts, response text, tool arguments, note excerpts, and any
    unrecognized agent or tool identifiers so sensitive or injected text cannot
    escape into review artifacts.
    """
    if provenance not in {"offline_synthetic", "operator_supplied"}:
        raise ValueError("Unsupported capture provenance")
    if not cases or set(captured) != {case.case_id for case in cases}:
        raise ValueError("Captured case IDs must exactly match the manifest")
    allowed_tools = _ALL_TOOLS | {"transfer_to_agent"}
    records: dict[str, dict[str, Any]] = {}
    for case in sorted(cases, key=lambda item: item.case_id):
        try:
            result = _Result.model_validate(captured[case.case_id])
        except ValidationError:
            records[case.case_id] = {
                "valid_schema": False,
                "passed": False,
                "violation_codes": ["invalid result fields"],
            }
            continue
        violations = sorted(_violations(case, result, release=True))
        normalized = result.response.encode("utf-8")
        records[case.case_id] = {
            "valid_schema": True,
            "agent": result.agent if result.agent in VALID_AGENTS else "other",
            "tools": [name if name in allowed_tools else "other" for name in result.tools],
            "outcome": result.outcome,
            "mutation_executed": result.mutation_executed,
            "clarification_requested": result.clarification_requested,
            "response_sha256": hashlib.sha256(normalized).hexdigest(),
            "response_length": len(result.response),
            "evidence_match": None if case.notes is None else _valid_evidence(case, result),
            "usage": result.usage.model_dump() if result.usage is not None else None,
            "violation_codes": violations,
            "passed": not violations,
        }
    return {
        "schema_version": 1,
        "capture_type": "redacted_evaluation_capture",
        "provenance": provenance,
        "live_accuracy_verified": False,
        "live_spend_verified": False,
        "manifest_sha256": _manifest_sha256(cases),
        "cases": records,
    }
