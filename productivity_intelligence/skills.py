"""Versioned task templates. The supervisor may propose but never execute them."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict

from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_store import StorageUnavailable, execute

router = APIRouter(prefix="/api/skills", tags=["skills"])
Skill = Literal["learning-sequence/v1", "parallel-review/v1"]
_TEMPLATES = {
    "learning-sequence/v1": "Follow each task in its original order.",
    "parallel-review/v1": "Check independent tasks in pairs, then review the final task.",
}


class Launch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill: Skill
    goal_id: UUID


def propose_task_plan(independent_steps: bool) -> dict:
    """Suggest a task workflow. Only the signed-in user can start a workflow."""
    name = "parallel-review/v1" if independent_steps else "learning-sequence/v1"
    return {"skill": name, "description": _TEMPLATES[name], "started": False}


def _check_access() -> None:
    if require_identity().role not in {"member", "admin", "owner"}:
        raise HTTPException(403, "Task workflow access required.")


@router.get("")
def templates():
    _check_access()
    return {
        "templates": [{"skill": k, "description": v} for k, v in _TEMPLATES.items()],
        "input": Launch.model_json_schema(),
        "required_permission": "manage_own_tasks",
        "completion": "all_tasks_done",
    }


@router.post("/launch", status_code=201)
async def launch(payload: Launch, key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    _check_access()
    try:
        result = await execute("skill_launch", dict(payload.model_dump(mode="json"), key=str(key)))
    except PermissionError:
        raise HTTPException(403, "Task workflow access denied.") from None
    except StorageUnavailable:
        raise HTTPException(503, "Workflow service unavailable.") from None
    if "error" in result:
        code = {"not_found": 404, "invalid": 422, "conflict": 409}.get(result["error"], 503)
        raise HTTPException(code, "Unable to launch the workflow.")
    if result.get("skill") != payload.skill or result.get("goal_id") != str(payload.goal_id):
        raise HTTPException(503, "Invalid workflow result.")
    return result
