"""Authenticated management of the signed-in account's remote long-term memory."""

from fastapi import APIRouter, Depends, Query, Request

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
