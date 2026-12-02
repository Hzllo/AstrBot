"""Authenticated management of the desktop owner's long-term memory."""

from fastapi import APIRouter, Depends, Query, Request

from astrbot.dashboard.responses import ok
from astrbot.dashboard.schemas import (
    MemoryFileWriteRequest,
    MemoryMountRequest,
    MemoryRetrievalRequest,
    MemorySearchRequest,
    MemorySettingsRequest,
    MemorySourceRequest,
)
from astrbot.dashboard.services.memory_service import MemoryService

from .auth import require_dashboard_user
from .multipart import single_upload

router = APIRouter(
    prefix="/memory",
    tags=["Long-term Memory"],
    dependencies=[Depends(require_dashboard_user)],
)


def get_service(request: Request) -> MemoryService:
    return request.app.state.services.memory


@router.get("/status")
async def status(service: MemoryService = Depends(get_service)):
    return ok(await service.status())


@router.get("/stats")
async def stats(service: MemoryService = Depends(get_service)):
    return ok(await service.stats())


@router.post("/retrieval")
async def retrieve(
    payload: MemoryRetrievalRequest, service: MemoryService = Depends(get_service)
):
    return ok(await service.retrieve(payload.model_dump()))


@router.put("/settings")
async def settings(
    payload: MemorySettingsRequest, service: MemoryService = Depends(get_service)
):
    return ok(await service.settings(**payload.model_dump()))


@router.get("/files")
async def files(
    uri: str = Query(default="viking://~", max_length=2048),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    service: MemoryService = Depends(get_service),
):
    return ok(await service.files(uri, offset=offset, limit=limit))


@router.get("/file")
async def file(
    uri: str = Query(max_length=2048), service: MemoryService = Depends(get_service)
):
    return ok(await service.file(uri))


@router.put("/file")
async def write_file(
    payload: MemoryFileWriteRequest, service: MemoryService = Depends(get_service)
):
    return ok(await service.write(**payload.model_dump()))


@router.delete("/file")
async def delete_file(
    uri: str = Query(max_length=2048), service: MemoryService = Depends(get_service)
):
    return ok(await service.delete(uri))


@router.post("/import")
async def import_file(request: Request, service: MemoryService = Depends(get_service)):
    return ok(await service.import_file(await single_upload(request)))


@router.post("/search")
async def search(
    payload: MemorySearchRequest, service: MemoryService = Depends(get_service)
):
    return ok(await service.search(payload.query))


@router.get("/sources")
async def sources(service: MemoryService = Depends(get_service)):
    return ok(await service.sources())


@router.post("/sources/validate")
async def validate_source(
    payload: MemorySourceRequest, service: MemoryService = Depends(get_service)
):
    return ok(await service.validate_source(payload.model_dump()))


@router.post("/sources")
async def save_source(
    payload: MemorySourceRequest, service: MemoryService = Depends(get_service)
):
    return ok(await service.save_source(payload.model_dump()))


@router.delete("/sources/{name}")
async def delete_source(name: str, service: MemoryService = Depends(get_service)):
    return ok(await service.manager.call("sources.delete", {"name": name}))


@router.post("/sources/{name}/sync")
async def sync_source(name: str, service: MemoryService = Depends(get_service)):
    await service.manager.call("sources.sync", {"name": name})
    return ok({"name": name})


@router.get("/mounts")
async def mounts(service: MemoryService = Depends(get_service)):
    return ok(await service.mounts())


@router.post("/mounts")
async def mount(
    payload: MemoryMountRequest, service: MemoryService = Depends(get_service)
):
    return ok(await service.mount(payload.model_dump()))


@router.delete("/mounts")
async def unmount(
    uri: str = Query(max_length=2048), service: MemoryService = Depends(get_service)
):
    return ok(
        await service.manager.call("mounts.unmount", {"node_uri": service._uri(uri)})
    )


@router.get("/experiences")
async def experiences(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    service: MemoryService = Depends(get_service),
):
    return ok(await service.experiences(offset=offset, limit=limit))


@router.get("/experience")
async def experience(
    uri: str = Query(max_length=2048), service: MemoryService = Depends(get_service)
):
    return ok(await service.experience(uri))
