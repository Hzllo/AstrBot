"""Personal dashboard endpoints. An API key cannot act for the owner."""

from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request, Response

from astrbot.core.attention import ActionDenied
from astrbot.core.db.attention import ItemConflict
from astrbot.dashboard.responses import ApiError, ok
from astrbot.dashboard.schemas import (
    InboxDecisionRequest,
    InboxResponse,
    SessionPermissionRequest,
    SessionPermissionResponse,
    TodayRemindersResponse,
)
from astrbot.dashboard.services.attention_service import AttentionService

from .auth import (
    _decode_dashboard_session,
    _extract_raw_api_key,
    require_dashboard_user,
)

router = APIRouter(tags=["Attention"])


async def get_service(
    request: Request,
    response: Response,
    username: str = Depends(require_dashboard_user),
) -> AsyncIterator[AttentionService]:
    services = request.app.state.services
    if _extract_raw_api_key(request):
        raise ApiError("A dashboard login is required.", 403)
    login = await services.auth.feishu_turn(_decode_dashboard_session(request))
    if not login or not login.owner:
        raise ApiError("A current dashboard login is required.", 403)
    response.headers["Cache-Control"] = "no-store"
    try:
        yield AttentionService(services.chat, username, login)
    except ItemConflict as exc:
        raise ApiError(
            "This item has changed or expired. Refresh and try again.", 409
        ) from exc
    except ActionDenied as exc:
        raise ApiError("This operation is no longer available.", 403) from exc


@router.get(
    "/today-reminders",
    operation_id="listTodayReminders",
    response_model=TodayRemindersResponse,
)
async def today_reminders(service: AttentionService = Depends(get_service)):
    return ok(await service.reminders())


@router.post(
    "/today-reminders/{reminder_id}/acknowledge", operation_id="acknowledgeReminder"
)
async def acknowledge_reminder(
    reminder_id: str, service: AttentionService = Depends(get_service)
):
    await service.store.acknowledge(service.owner, reminder_id)
    return ok()


@router.get("/inbox", operation_id="listInbox", response_model=InboxResponse)
async def inbox(
    pending_for: str | None = None, service: AttentionService = Depends(get_service)
) -> dict[str, Any]:
    return ok(await service.inbox(pending_for))


@router.post("/inbox/{item_id}/decision", operation_id="decideInboxItem")
async def decide_inbox_item(
    item_id: str,
    payload: InboxDecisionRequest,
    service: AttentionService = Depends(get_service),
):
    await service.decide(item_id, payload)
    return ok()


@router.get(
    "/session-permissions/{session_id}",
    operation_id="getSessionPermission",
    response_model=SessionPermissionResponse,
)
async def get_permission(
    session_id: str, service: AttentionService = Depends(get_service)
):
    return ok(await service.permission(session_id))


@router.put(
    "/session-permissions/{session_id}",
    operation_id="setSessionPermission",
    response_model=SessionPermissionResponse,
)
async def set_permission(
    session_id: str,
    payload: SessionPermissionRequest,
    service: AttentionService = Depends(get_service),
):
    return ok(await service.permission(session_id, payload))
