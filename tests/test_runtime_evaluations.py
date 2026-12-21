"""Score deterministic retrieval and proposal behavior on synthetic labels."""

import json
from pathlib import Path

import pytest

from productivity_intelligence.memory_api import relevant_topics, validate_records
from productivity_intelligence.runtime_store import StorageUnavailable
from productivity_intelligence.skills import propose_task_plan

CASES = json.loads(Path(__file__).with_name("runtime_eval_cases.json").read_text(encoding="utf-8"))


def test_topic_precision_and_recall():
    matched = retrieved = labelled = 0
    for case in CASES["retrieval"]:
        actual = set(relevant_topics(case["query"]))
        expected = set(case["expected"])
        matched += len(actual & expected)
        retrieved += len(actual)
        labelled += len(expected)
    print(json.dumps({
        "queries": len(CASES["retrieval"]), "precision": matched / retrieved,
        "recall": matched / labelled,
    }))
    assert matched == retrieved == labelled > 0


@pytest.mark.parametrize("case", CASES["proposals"])
def test_supervisor_can_only_propose_pinned_templates(case):
    result = propose_task_plan(case["independent_steps"])
    assert result["skill"] == case["expected"]
    assert result["started"] is False


@pytest.mark.parametrize("case", CASES["untrusted_values"])
def test_injected_records_never_reach_model_context(case):
    record = dict(
        case, version=1, kind="preference", source="user_confirmed", evidence_days=[],
        updated_at="2026-01-01T00:00:00Z", expires_at="2100-01-01T00:00:00Z",
    )
    with pytest.raises(StorageUnavailable):
        validate_records({"memories": [record]})
