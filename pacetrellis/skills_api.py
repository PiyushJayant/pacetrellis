"""Authenticated template catalog and explicit workflow launches."""

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from pacetrellis.api_types import OperationKey
from pacetrellis.config import settings
from pacetrellis.identity import require_identity
from pacetrellis.runtime_store import StorageUnavailable, execute
from pacetrellis.skills import TEMPLATES, Launch
from pacetrellis.workflows import WorkflowIds

router = APIRouter(prefix="/api/skills", tags=["skills"])


def _check_access() -> None:
    try:
        if (
            settings.auth_mode != "identity_platform"
            or settings.app_mode != "full"
            or require_identity().role not in {"member", "admin", "owner"}
        ):
            raise PermissionError
    except (PermissionError, RuntimeError):
        raise HTTPException(403, "Task workflow access required.") from None


@router.get("")
def templates():
    _check_access()
    return {
        "templates": [{"skill": k, "description": v} for k, v in TEMPLATES.items()],
        "input": Launch.model_json_schema(),
        "required_permission": "manage_own_tasks",
        "completion": "all_tasks_done",
    }


@router.post("/launch", status_code=201)
async def launch(payload: Launch, key: OperationKey):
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
    try:
        WorkflowIds.model_validate(result)
    except ValidationError:
        raise HTTPException(503, "Invalid workflow result.") from None
    return result
