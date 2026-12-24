"""Versioned task templates. The supervisor may propose but never execute them."""

from typing import Literal
from uuid import UUID

from productivity_intelligence.api_types import ApiModel

Skill = Literal["learning-sequence/v1", "parallel-review/v1"]
TEMPLATES = {
    "learning-sequence/v1": "Follow each task in its original order.",
    "parallel-review/v1": "Check independent tasks in pairs, then review the final task.",
}


class Launch(ApiModel):
    skill: Skill
    goal_id: UUID


def propose_task_plan(independent_steps: bool) -> dict:
    """Suggest a task workflow. Only the signed-in user can start a workflow."""
    name = "parallel-review/v1" if independent_steps else "learning-sequence/v1"
    return {"skill": name, "description": TEMPLATES[name], "started": False}
