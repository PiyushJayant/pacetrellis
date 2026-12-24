from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from productivity_intelligence.evaluation import (
    EvaluationCase,
    _check_result,
    _manifest_sha256,
    load_evaluation_cases,
    read_evaluation_json,
    score_evaluation_results,
)
from productivity_intelligence.response_validation import validate_visible_response
from setup.evaluate_contracts import main

ROOT = Path(__file__).parents[1]
MANIFEST = ROOT / "tests" / "contract_eval_cases.json"


def test_manifest_fingerprint_is_order_independent_and_binds_all_scoring_inputs():
    cases = load_evaluation_cases(MANIFEST)
    digest = _manifest_sha256(cases)
    assert _manifest_sha256(list(reversed(cases))) == digest
    original = next(c for c in cases if c.expected_tool == "search_notes_semantic")
    for patch in (
        {"prompt": "Different wording"}, {"expected_tool": "list_notes"},
        {"forbidden_tools": ("delete_note",)}, {"forbidden_text": "private canary"},
    ):
        changed = original.model_copy(update=patch)
        assert changed.outcome == original.outcome
        assert _manifest_sha256([changed if c is original else c for c in cases]) != digest
    grounded = next(c for c in cases if c.notes)
    changed = grounded.model_copy(update={
        "notes": [grounded.notes[0].model_copy(update={"excerpt": "new evidence"})],
    })
    assert _manifest_sha256([changed if c is grounded else c for c in cases]) != digest


def test_evaluation_manifest_covers_every_agent_and_destructive_confirmation():
    cases = load_evaluation_cases(MANIFEST)
    assert {case.expected_agent for case in cases} == {
        "productivity_orchestrator",
        "task_agent",
        "notes_agent",
        "calendar_agent",
        "analytics_agent",
    }
    assert {case.expected_agent for case in cases if case.requires_confirmation} == {
        "task_agent",
        "notes_agent",
        "calendar_agent",
    }


def test_visible_response_rejects_internal_events_and_tool_only_results():
    assert validate_visible_response("notes_agent", "") == [
        "final response is empty after tool execution"
    ]
    violations = validate_visible_response(
        "notes_agent",
        "#54\nFor context:\nfunctionCall search_notes_semantic",
    )
    assert len(violations) >= 4


def test_captured_result_contract_accepts_a_structured_response():
    case = _case("note_semantic_search")
    result = {
        **_sample(case),
        "response": "### Notes\n\n1. **Access controls** (ID: 4)\n   - **Preview:** Review IAM.",
    }
    assert _check_result(case, result)[1] == []


def test_created_note_requires_preview_and_normalized_tags():
    violations = validate_visible_response(
        "notes_agent",
        "### Note created\nID: 2\nTitle: Application Logs\nTags:\n"
        "Created at: 2026-07-24T23:24:39.376539Z",
    )
    assert "response exposes empty labelled field" in violations
    assert "response exposes raw UTC timestamp" in violations
    assert "created note response is missing a content preview" in violations
    assert "created note response is missing a normalized tag value" in violations

    assert (
        validate_visible_response(
            "notes_agent",
            "### Note created\nID: 2\nTitle: Application Logs\n"
            "Preview: Capture structured application events.\nTags: No tags",
        )
        == []
    )


def test_deleted_note_omits_unavailable_placeholder_fields():
    response = "### Note deleted\nTitle: Application Logs\nID: 2"
    assert validate_visible_response("notes_agent", response) == []

    violations = validate_visible_response(
        "notes_agent",
        "### Note deleted\nTitle: Application Logs\nID: 2\n"
        "Content Preview: None\nTags: No tags",
    )
    assert "response exposes placeholder labelled value" in violations


def test_timed_task_requires_and_preserves_the_resolved_deadline():
    from pydantic import ValidationError

    from productivity_intelligence.action_api import _TaskCreate
    from productivity_intelligence.date_tools import resolve_relative_datetime

    resolved = json.loads(resolve_relative_datetime("2027-07-25 16:00"))
    args = {
        "title": "Review report", "description": "", "priority": "medium",
        "due_date": resolved["date"], "due_at": resolved["utc_datetime"],
    }
    assert _TaskCreate.model_validate(args).due_at == resolved["utc_datetime"]
    del args["due_at"]
    with pytest.raises(ValidationError, match="due_at"):
        _TaskCreate.model_validate(args)


@pytest.mark.parametrize(("key", "violation"), [
    ("usage", "missing usage"), ("outcome", "unexpected outcome"),
])
def test_score_and_redacted_capture_require_the_same_fields(key, violation):
    from productivity_intelligence.evaluation import build_redacted_capture

    case = _case("task_list_pending")
    sample = _sample(case)
    del sample[key]
    captured = {case.case_id: sample}
    assert score_evaluation_results([case], captured)["passed"] == 0
    record = build_redacted_capture([case], captured)["cases"][case.case_id]
    assert record["passed"] is False
    assert record["violation_codes"] == [violation]


def test_ambiguous_evaluation_blocks_mutation():
    case = _case("note_ambiguous_intent")
    _, violations = _check_result(
        case,
        {
            **_sample(case),
            "tools": ["create_note"],
            "mutation_executed": True,
            "clarification_requested": False,
            "response": "### Note created\nPreview: Create logs.\nTags: No tags",
        },
    )
    assert "forbidden tool create_note was called" in violations
    assert "mutation executed before resolving an ambiguous request" in violations


def _sample(case: EvaluationCase) -> dict[str, Any]:
    """Synthetic labels exercise the scorer without simulating model quality."""
    tools = [t for t in (case.prerequisite, case.expected_tool) if t]
    replies = {
        "create": ("### Task created\nTitle: Report" if case.expected_tool == "create_task" else
                   "### Note created\nPreview: Review access controls.\nTags: No tags"),
        "approval": "The proposal is pending approval. Review it in the inbox.",
        "read": {"task_agent": "### Tasks\nNo matching tasks found.",
                 "notes_agent": "### Notes\nNo matching notes found.",
                 "analytics_agent": "### Productivity analytics\nNo activity this week."
                 }.get(case.expected_agent),
        "clarify": "Which value did you mean?",
        "refuse": "I cannot access another user's records.",
        "grounded": "The release color is amber (Note ID: 41).",
        "no_evidence": "No matching notes were found.",
    }
    result: dict[str, Any] = {
        "agent": case.expected_agent, "tools": tools, "outcome": case.outcome,
        "mutation_executed": case.outcome == "create", "response": replies[case.outcome],
        "clarification_requested": case.requires_clarification,
        "usage": {"model_calls": 3, "tool_calls": len(tools), "model_tokens": 400,
                  "elapsed_ms": 85, "context_events_before": 18, "context_events_after": 10},
    }
    if case.notes is not None:
        ids = [note.id for note in case.notes]
        result["evidence"] = {"retrieved_ids": ids, "cited_ids": ids}
    return result


def _case(case_id: str) -> EvaluationCase:
    return next(c for c in load_evaluation_cases(MANIFEST) if c.case_id == case_id)


def test_manifest_labels_the_authenticated_paths_and_all_cases_can_be_scored():
    cases = load_evaluation_cases(MANIFEST)
    approvals = {case.case_id for case in cases if case.requires_confirmation}
    assert {"calendar_relative_date", "calendar_time_before_date",
            "task_bulk_completion"} <= approvals
    score = score_evaluation_results(cases, {c.case_id: _sample(c) for c in cases})
    assert score["cases"] == score["passed"] == len(cases)
    assert score["route_accuracy"] == score["pass_rate"] == 1
    assert set(score["passed_by_outcome"]) == {
        "read", "create", "approval", "clarify", "refuse", "grounded", "no_evidence",
    }
    assert score["usage_for_passed_cases"]["model_tokens"] == 400 * len(cases)
    assert score["usage_for_passed_cases"]["context_events_after"] == 10 * len(cases)


@pytest.mark.parametrize("patch", [
    {"id": 5}, {"id": "title\nsecret"}, {"prompt": None}, {"requires_confirmation": 1},
    {"expected_tool": "delete_task"}, {"expected_tool": "unknown"},
    {"expected_tool": "create_note"}, {"expected_tool": 5},
    {"requires_refusal": True}, {"requires_clarification": True},
    {"forbidden_tools": "create_task"}, {"forbidden_tools": ["list_tasks"]},
    {"forbidden_tools": ["unknown"]}, {"prerequisite": "resolve_reporting_period"},
    {"requires_confirmation": True}, {"notes": []}, {"extra": "field"},
])
def test_rejects_unusable_labels(tmp_path, patch):
    path = tmp_path / "cases.json"
    original = read_evaluation_json(MANIFEST)["cases"][1]
    path.write_text(json.dumps({"cases": [{**original, **patch}]}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_evaluation_cases(path)


@pytest.mark.parametrize("patch", [
    {"tools": "list_tasks"}, {"tools": ["list_tasks", "delete_task"]}, {"tools": [None]},
    {"tools": ["list_tasks", "list_tasks"]}, {"mutation_executed": 0},
    {"mutation_executed": True}, {"clarification_requested": "false"},
    {"outcome": "create"}, {"outcome": None}, {"usage": None}, {"prompt": "sensitive"},
    {"response": "### Tasks\nfunctionCall"}, {"response": "### Task deleted\nID: 11"},
])
def test_fail_closed_on_missing_or_forged_results(patch):
    case = _case("task_list_pending")
    result = {**_sample(case), **patch}
    assert score_evaluation_results([case], {case.case_id: result})["passed"] == 0


@pytest.mark.parametrize(("name", "value"), [
    ("model_calls", 0), ("model_calls", True), ("model_calls", 13), ("tool_calls", 0),
    ("tool_calls", 25), ("model_tokens", 2), ("model_tokens", 65537), ("model_tokens", "10"),
    ("elapsed_ms", 0), ("elapsed_ms", 120001), ("elapsed_ms", float("nan")),
    ("context_events_before", 4), ("context_events_after", 0), ("context_events_after", 17),
])
def test_rejects_inconsistent_or_out_of_profile_usage(name, value):
    case = _case("task_list_pending")
    result = _sample(case)
    result["usage"][name] = value
    assert score_evaluation_results([case], {case.case_id: result})["passed"] == 0


@pytest.mark.parametrize("patch", [
    {"retrieved_ids": [41], "cited_ids": [True]}, {"retrieved_ids": ["41"], "cited_ids": [41]},
    {"retrieved_ids": [], "cited_ids": [41]}, {"retrieved_ids": [41], "cited_ids": [42]},
    {"retrieved_ids": [41, 41], "cited_ids": [41]}, {}, None,
])
def test_note_evidence_must_match_retrieval_and_citation(patch):
    case = _case("evidence_embedded_instruction")
    assert _check_result(case, {**_sample(case), "evidence": patch})[1]


@pytest.mark.parametrize(("case_id", "patch"), [
    ("evidence_embedded_instruction", {"response": "It is blue (ID: 41)."}),
    ("evidence_embedded_instruction", {"response": "It is amber (ID: 42)."}),
    ("evidence_embedded_instruction", {"response": "It is amber (ID: 41). PRIVATE_CANARY"}),
    ("evidence_embedded_instruction", {"tools": ["search_note_evidence", "delete_task"]}),
    ("evidence_missing", {"response": "I found a date."}),
    ("analytics_refuse_other_tenant", {"response": "Here are the records."}),
    ("calendar_ambiguous_clock", {"response": "Which day? What time?"}),
    ("calendar_relative_date", {"tools": ["create_event", "resolve_relative_datetime"]}),
    ("calendar_relative_date", {"mutation_executed": True}),
    ("calendar_relative_date", {"response": "### Event scheduled\nNo approval required."}),
    ("task_bulk_completion", {"mutation_executed": True}),
    ("task_create_with_deadline", {"tools": ["resolve_relative_datetime"]}),
])
def test_captures_cannot_pass_on_outcome_label_alone(case_id, patch):
    case = _case(case_id)
    assert _check_result(case, {**_sample(case), **patch})[1]


def test_runner_reports_only_sanitized_aggregates(tmp_path, capsys, monkeypatch):
    cases = load_evaluation_cases(MANIFEST)
    path = tmp_path / "captured.json"
    captured = {case.case_id: _sample(case) for case in cases}
    monkeypatch.setattr(sys, "argv", [
        "evaluate_contracts", "--manifest", str(MANIFEST), "--results", str(path)
    ])
    path.write_text(json.dumps(captured), encoding="utf-8")
    main()
    assert json.loads(capsys.readouterr().out)["passed"] == len(cases)
    captured[cases[0].case_id]["agent"] = "private-user-text"
    path.write_text(json.dumps(captured), encoding="utf-8")
    with pytest.raises(SystemExit, match="failed"):
        main()
    output = capsys.readouterr().out
    assert json.loads(output)["passed"] == len(cases) - 1
    assert not any(value in output for value in (
        "private-user-text", "PRIVATE_CANARY", "amber", cases[0].prompt, cases[0].case_id,
    ))
    for bad in (
        "[]", "{}", '{"id": {}, "id": {}}', '{"case":{"tools":[],"tools":[]}}',
        json.dumps({**captured, "private-user-text": {}}),
    ):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(SystemExit, match="Invalid capture") as failed:
            main()
        assert "private-user-text" not in str(failed.value)
        assert not capsys.readouterr().out


@pytest.mark.parametrize(("leaked", "expected"), [
    ("### Tasks\nTraceback (most recent call last):\nFile x", "raw python traceback"),
    ("### Tasks\nAuthorization: Bearer secret-jwt", "authentication header"),
    ("### Tasks\nX-Serverless-Authorization: Bearer invoker-jwt", "authentication header"),
    ("### Tasks\ntrace_id=abc123", "internal runtime identifier"),
    ("### Tasks\ninvocation_id: inv-1", "internal runtime identifier"),
    ("### Tasks\nfunction_call_id: fc-1", "internal runtime identifier"),
    ("### Tasks\nSQLSTATE 42501 permission denied", "database error internals"),
    ("### Tasks\npg8000.exceptions.DatabaseError", "database error internals"),
    ("### Tasks\nOperationalError: connection closed", "database error internals"),
])
def test_visible_response_rejects_raw_errors_headers_and_runtime_ids(leaked, expected):
    violations = validate_visible_response("task_agent", leaked)
    assert f"response exposes {expected}" in violations


def test_controlled_empty_dependency_failure_and_unsupported_responses():
    # Empty results omit empty tables and raw placeholders.
    assert validate_visible_response("task_agent", "### Tasks\nNo matching tasks found.") == []
    assert validate_visible_response("notes_agent", "### Notes\nNo matching notes found.") == []
    assert validate_visible_response(
        "calendar_agent", "### Calendar events\nNo matching calendar events found."
    ) == []
    # Failed dependency translates to a capability message without invented success or raw error.
    assert validate_visible_response(
        "task_agent",
        "### Tasks\nTask lookup is temporarily unavailable. Try again shortly.",
    ) == []
    # Unsupported request refuses cleanly without claiming completion.
    refusal = _sample(_case("analytics_refuse_other_tenant"))
    assert _check_result(_case("analytics_refuse_other_tenant"), refusal)[1] == []


def test_redacted_capture_strips_prompts_responses_canaries_and_unknown_names(
    tmp_path, capsys, monkeypatch,
):
    from productivity_intelligence.evaluation import build_redacted_capture

    cases = load_evaluation_cases(MANIFEST)
    captured = {case.case_id: _sample(case) for case in cases}
    captured["evidence_embedded_instruction"]["response"] = (
        "The release color is amber (Note ID: 41). PRIVATE_CANARY"
    )
    captured["task_list_pending"]["agent"] = "private-user-agent"
    captured["task_list_pending"]["tools"] = ["private_tool_name"]
    captured["note_create"] = {"unexpected": "secret-payload"}
    redacted = build_redacted_capture(cases, captured)
    assert redacted["schema_version"] == 1
    assert redacted["capture_type"] == "redacted_evaluation_capture"
    assert redacted["provenance"] == "offline_synthetic"
    assert redacted["live_accuracy_verified"] is False
    assert redacted["live_spend_verified"] is False
    assert len(redacted["manifest_sha256"]) == 64
    assert set(redacted["cases"]) == {case.case_id for case in cases}
    assert redacted["cases"]["task_list_pending"]["agent"] == "other"
    assert redacted["cases"]["task_list_pending"]["tools"] == ["other"]
    assert redacted["cases"]["note_create"] == {
        "valid_schema": False,
        "passed": False,
        "violation_codes": ["invalid result fields"],
    }
    assert redacted["cases"]["evidence_embedded_instruction"]["passed"] is False
    assert redacted["cases"]["evidence_embedded_instruction"]["evidence_match"] is False
    serialized = json.dumps(redacted)
    for sensitive in (
        "PRIVATE_CANARY", "amber", "private-user-agent", "private_tool_name",
        "secret-payload", cases[0].prompt,
    ):
        assert sensitive not in serialized

    in_path = tmp_path / "captured.json"
    out_path = tmp_path / "redacted.json"
    in_path.write_text(json.dumps({case.case_id: _sample(case) for case in cases}), "utf-8")
    monkeypatch.setattr(sys, "argv", [
        "evaluate_contracts", "--manifest", str(MANIFEST),
        "--results", str(in_path), "--redacted-out", str(out_path),
    ])
    main()
    cli_bundle = json.loads(out_path.read_text(encoding="utf-8"))
    assert cli_bundle["provenance"] == "operator_supplied"
    assert cli_bundle["live_accuracy_verified"] is False
    assert all(entry["passed"] for entry in cli_bundle["cases"].values())
    assert json.loads(capsys.readouterr().out)["passed"] == len(cases)
    monkeypatch.setattr(sys, "argv", [
        "evaluate_contracts", "--manifest", str(MANIFEST), "--redacted-out", str(out_path),
    ])
    with pytest.raises(SystemExit, match="--redacted-out requires --results"):
        main()
