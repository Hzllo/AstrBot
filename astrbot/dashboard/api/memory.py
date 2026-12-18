"""Authenticated management of the signed-in account's remote long-term memory."""

from fastapi import APIRouter, Depends, Path, Query, Request

from astrbot.dashboard.responses import ok
from astrbot.dashboard.schemas import (
    MemoryFileWriteRequest,
    MemoryRetrievalRequest,
    MemorySearchRequest,
)
from astrbot.dashboard.services.memory_service import MemoryService

from .auth import _decode_dashboard_session, require_dashboard_user

router = APIRouter(
    prefix="/memory",
    tags=["Long-term Memory"],
    dependencies=[Depends(require_dashboard_user)],
)


def get_service(request: Request) -> MemoryService:
    return request.app.state.services.memory


async def memory_session(
    request: Request, service: MemoryService = Depends(get_service)
) -> None:
    """Personal memory belongs to the TMS account of this session only."""
    service.require_session(_decode_dashboard_session(request).get("tms_user_id"))


PERSONAL = [Depends(memory_session)]


@router.get("/status")
async def status(service: MemoryService = Depends(get_service)):
    return ok(await service.status())


@router.post("/retrieval", dependencies=PERSONAL)
async def retrieve(
    payload: MemoryRetrievalRequest, service: MemoryService = Depends(get_service)
):
    return ok(await service.retrieve(payload.model_dump()))


@router.get("/files", dependencies=PERSONAL)
async def files(
    uri: str = Query(default="viking://~", max_length=2048),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    service: MemoryService = Depends(get_service),
):
    return ok(await service.files(uri, offset=offset, limit=limit))


@router.get("/file", dependencies=PERSONAL)
async def file(
    uri: str = Query(max_length=2048), service: MemoryService = Depends(get_service)
):
    return ok(await service.file(uri))


@router.put("/file", dependencies=PERSONAL)
async def write_file(
    payload: MemoryFileWriteRequest, service: MemoryService = Depends(get_service)
):
    return ok(await service.write(**payload.model_dump()))


@router.delete("/file", dependencies=PERSONAL)
async def delete_file(
    uri: str = Query(max_length=2048), service: MemoryService = Depends(get_service)
):
    return ok(await service.delete(uri))


@router.post("/search", dependencies=PERSONAL)
async def search(
    payload: MemorySearchRequest, service: MemoryService = Depends(get_service)
):
    return ok(await service.search(payload.query))


@router.get("/experiences", dependencies=PERSONAL)
async def experiences(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    service: MemoryService = Depends(get_service),
):
    return ok(await service.experiences(offset=offset, limit=limit))


@router.get("/experience", dependencies=PERSONAL)
async def experience(
    uri: str = Query(max_length=2048), service: MemoryService = Depends(get_service)
):
    return ok(await service.experience(uri))


@router.get("/team/entries")
async def team_entries(
    request: Request,
    category: str | None = Query(default=None, pattern=r"^[a-z-]{1,40}$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    service: MemoryService = Depends(get_service),
):
    # The data call uses the TMS Bearer of the account this session belongs to.
    tms_user_id = _decode_dashboard_session(request).get("tms_user_id")
    return ok(
        await service.team_entries(
            tms_user_id, category=category, offset=offset, limit=limit
        )
    )


@router.delete("/team/entries/{entry_id}")
async def withdraw_team_entry(
    request: Request,
    entry_id: str = Path(pattern=r"^[0-9A-Fa-f-]{36}$"),
    revision: int = Query(ge=0),
    service: MemoryService = Depends(get_service),
):
    # data checks ai-config:manage with the session account's own TMS Bearer.
    tms_user_id = _decode_dashboard_session(request).get("tms_user_id")
    return ok(await service.withdraw_team_entry(tms_user_id, entry_id, revision))
