"""Authenticated HTTP endpoints for subscriptions and delivered notices."""

from fastapi import APIRouter, HTTPException

from productivity_intelligence.config import settings
from productivity_intelligence.identity import require_identity
from productivity_intelligence.runtime_store import StorageUnavailable, execute
from productivity_intelligence.watch import NotificationInbox, SettingsResult, Source, Subscription

router = APIRouter(prefix="/api/watches", tags=["watches"])


async def _run(operation: str, args: dict):
    if settings.auth_mode != "identity_platform" or settings.app_mode != "full":
        raise HTTPException(403, "Authenticated full mode required.")
    try:
        identity = require_identity()
    except RuntimeError:
        raise HTTPException(403, "Authentication required.") from None
    if identity.role not in {"owner", "admin", "member"}:
        raise HTTPException(403, "Membership cannot manage watches.")
    try:
        result = await execute(operation, args)
    except PermissionError:
        raise HTTPException(403, "Watch access denied.") from None
    except StorageUnavailable:
        raise HTTPException(
            503, "Watch storage unavailable.", headers={"Retry-After": "5"}
        ) from None
    if result.get("error") == "invalid":
        raise HTTPException(422, "Invalid watch settings.")
    if "error" in result:
        raise HTTPException(503, "Watch storage unavailable.")
    return result


@router.get("", response_model=SettingsResult)
async def subscriptions():
    return await _run("watch_list", {})


@router.put("/{source}", response_model=SettingsResult)
async def configure(source: Source, settings: Subscription):
    return await _run("watch_put", {"source": source, **settings.model_dump()})


@router.delete("/{source}", response_model=SettingsResult)
async def unsubscribe(source: Source):
    return await _run("watch_delete", {"source": source})


@router.get("/inbox", response_model=NotificationInbox)
async def inbox():
    return await _run("watch_inbox", {})
