"""Drive the rollout evidence gate against an in-memory revision and traffic inventory."""

import argparse
import json
import sys
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from test_rollout import REVISION, SHA, bundle, image  # noqa: F401
from test_runtime_release import reports  # noqa: F401

from setup import candidate_probe, rollout_stage_gate


@pytest.mark.parametrize("percent", [5, 25, 100])
@pytest.mark.parametrize("scenario", [
    "ok", "missing_load", "wrong_build", "old_digest", "new_digest", "traffic",
    "candidate", "third_revision", "old_tag", "not_ready", "stale_generation", "invalid_type",
    "post", "extra_alias", "wrong_rollback", "no_rollback", "public", "disabled_iam",
])
def test_bind_approval_to_current_split_and_two_pinned_images(
    bundle, tmp_path, monkeypatch, percent, scenario,  # noqa: F811
):
    change = bundle(percent=percent)
    args = argparse.Namespace(
        action="stage", component="assistant", bundle=tmp_path, commit=SHA,
        run_id=23 if scenario == "wrong_build" else 22, revision=REVISION,
        percent=percent, post=scenario == "post",
    )
    if scenario == "missing_load":
        (tmp_path / "load.json").write_text("{}")
    old = "assistant-00000"
    prior = percent if args.post else change["traffic"][REVISION]
    traffic = [
        {"revisionName": old, "percent": 100 - prior, "tag": "rollback"},
        {"revisionName": REVISION, "percent": prior, "tag": "candidate"},
    ]
    if scenario == "traffic":
        traffic[0]["percent"] -= 1
    if scenario == "invalid_type":
        traffic[1]["percent"] = float(prior)
    if scenario == "candidate":
        traffic[1]["tag"] = "unverified"
    if scenario == "third_revision":
        traffic.append({"revisionName": "unapproved", "percent": 1})

    if scenario == "old_tag":
        traffic.append({"revisionName": "assistant-00002", "tag": "unexpected"})

    if scenario == "extra_alias":
        traffic.append({"revisionName": REVISION, "tag": "other"})
    if scenario in {"wrong_rollback", "no_rollback"}:
        del traffic[0]["tag"]
        if scenario == "wrong_rollback":
            traffic.append({"revisionName": REVISION, "tag": "rollback"})

    def command(*args):
        assert "--project=test" in args and "--region=us-central1" in args
        if args[2] == "revisions":
            number = 9 if args[4] == old else 1
            if scenario == ("old_digest" if number == 9 else "new_digest"):
                number += 1
            return image("assistant", number)
        if args[2:5] == ("services", "get-iam-policy", "assistant"):
            grants = [{"role": "roles/run.invoker", "members": ["allAuthenticatedUsers"]}]
            return json.dumps({"bindings": grants if scenario == "public" else []})
        assert args[2:5] == ("services", "describe", "assistant")
        return json.dumps({
            "metadata": {
                "name": "assistant", "generation": 2,
                "annotations": {"run.googleapis.com/invoker-iam-disabled":
                                "true" if scenario == "disabled_iam" else "false"},
            },
            "status": {
                "traffic": traffic,
                "observedGeneration": 1 if scenario == "stale_generation" else 2,
                "conditions": [
                    {"type": "Ready", "status": "False" if scenario == "not_ready" else "True"}
                ],
            },
        })

    provider = Mock(side_effect=command)
    monkeypatch.setattr(candidate_probe, "_command", provider)
    if scenario in ("ok", "post") or (scenario == "no_rollback" and percent == 5):
        assert rollout_stage_gate.verify_stage(args, datetime.now(UTC)) == old
    else:
        with pytest.raises((ValueError, RuntimeError)):
            rollout_stage_gate.verify_stage(args, datetime.now(UTC))
    if scenario in ("wrong_build", "missing_load"):
        provider.assert_not_called()


def test_stage_approval_required_before_provider_or_evidence(monkeypatch):
    monkeypatch.setattr(sys, "argv", [
        "gate", "--commit", SHA, "--bundle", ".", "--run-id", "22",
        "--revision", REVISION, "--percent", "5",
    ])
    monkeypatch.delenv("CLOUD_APPROVED_ACTION", raising=False)
    contact = Mock(side_effect=AssertionError)
    monkeypatch.setattr(rollout_stage_gate, "verify_stage", contact)
    with pytest.raises(RuntimeError, match="Cloud operation"):
        rollout_stage_gate.main()
    contact.assert_not_called()
