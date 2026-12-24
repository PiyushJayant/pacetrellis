"""HTTP commands for task goals, approvals and manual checkpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body

from productivity_intelligence.api_types import ApiModel, OperationKey
from productivity_intelligence.task_goals import (
    ApproveTaskCompletion,
    CreateGoal,
    ProposeTaskCompletion,
    Transition,
    UpdateGoal,
    invoke,
)

router = APIRouter(prefix="/api/task-goals", tags=["task-goals"])

Command = Annotated[
    UpdateGoal | Transition | ProposeTaskCompletion | ApproveTaskCompletion,
    Body(discriminator="action"),
]


@router.post("", status_code=201)
def create_goal(payload: CreateGoal, key: OperationKey):
    return invoke("create", {"key": str(key), **payload.model_dump(mode="json")})


@router.get("/{goal_id}")
def get_goal(goal_id: UUID):
    return invoke("get", {"goal_id": str(goal_id)})


@router.post("/{goal_id}/commands")
def command_goal(goal_id: UUID, payload: Command, key: OperationKey):
    return invoke(
        payload.action,
        {
            "key": str(key),
            "goal_id": str(goal_id),
            **payload.model_dump(mode="json", exclude={"action"}),
        },
    )


@router.post("/check-due")
def check_due(payload: ApiModel | None = None):
    """One claim and at most one checkpoint. A crash leaves recovery to lease expiry."""
    claim = invoke("claim", {})
    if claim.get("idle"):
        return claim
    return invoke("checkpoint", claim)
