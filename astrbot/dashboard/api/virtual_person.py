"""Initialize the owner's virtual person from their authorized work materials."""

from fastapi import APIRouter, Depends, Path, Request

from astrbot.dashboard.responses import ok
from astrbot.dashboard.schemas import (
    VirtualPersonApplyRequest,
    VirtualPersonStartRequest,
    VirtualPersonStatusResponse,
    VirtualPersonTaskResponse,
    VirtualPersonUseCollectedRequest,
)
from astrbot.dashboard.services.virtual_person_service import VirtualPersonService

from .auth import require_dashboard_user

router = APIRouter(
    prefix="/virtual-person",
    tags=["Virtual Person"],
    dependencies=[Depends(require_dashboard_user)],
)


def get_service(request: Request) -> VirtualPersonService:
    return request.app.state.services.virtual_person


@router.get(
    "/status",
    operation_id="getVirtualPersonStatus",
    response_model=VirtualPersonStatusResponse,
)
async def status(service: VirtualPersonService = Depends(get_service)):
    return ok(await service.status())


@router.post(
    "/tasks",
    operation_id="startVirtualPersonTask",
    response_model=VirtualPersonTaskResponse,
)
async def start(
    payload: VirtualPersonStartRequest,
    service: VirtualPersonService = Depends(get_service),
):
    return ok(await service.start(**payload.model_dump()))


@router.get(
    "/tasks/{task_id}",
    operation_id="getVirtualPersonTask",
    response_model=VirtualPersonTaskResponse,
)
async def task(
    task_id: str = Path(pattern=r"^[a-f0-9]{32}$"),
    service: VirtualPersonService = Depends(get_service),
):
    return ok(await service.task(task_id))


@router.post(
    "/tasks/{task_id}/cancel",
    operation_id="cancelVirtualPersonTask",
    response_model=VirtualPersonTaskResponse,
)
async def cancel(
    task_id: str = Path(pattern=r"^[a-f0-9]{32}$"),
    service: VirtualPersonService = Depends(get_service),
):
    return ok(await service.cancel(task_id))


@router.post(
    "/tasks/{task_id}/retry",
    operation_id="retryVirtualPersonTask",
    response_model=VirtualPersonTaskResponse,
)
async def retry(
    task_id: str = Path(pattern=r"^[a-f0-9]{32}$"),
    service: VirtualPersonService = Depends(get_service),
):
    return ok(await service.retry(task_id))


@router.post(
    "/tasks/{task_id}/use-collected",
    operation_id="useCollectedVirtualPersonTask",
    response_model=VirtualPersonTaskResponse,
)
async def use_collected(
    payload: VirtualPersonUseCollectedRequest,
    task_id: str = Path(pattern=r"^[a-f0-9]{32}$"),
    service: VirtualPersonService = Depends(get_service),
):
    return ok(await service.use_collected(task_id, **payload.model_dump()))


@router.post(
    "/tasks/{task_id}/apply",
    operation_id="applyVirtualPersonTask",
    response_model=VirtualPersonTaskResponse,
)
async def apply(
    payload: VirtualPersonApplyRequest,
    task_id: str = Path(pattern=r"^[a-f0-9]{32}$"),
    service: VirtualPersonService = Depends(get_service),
):
    return ok(await service.apply(task_id, **payload.model_dump()))
