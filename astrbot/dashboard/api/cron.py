from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response

from astrbot.dashboard.responses import ApiError, ok
from astrbot.dashboard.schemas import CronJobRequest, CronRunsResponse
from astrbot.dashboard.services.cron_service import CronService, CronServiceError

from .auth import (
    AuthContext,
    _decode_dashboard_session,
    _extract_raw_api_key,
    require_dashboard_user,
    require_scope,
)

router = APIRouter(tags=["Cron"])
legacy_router = APIRouter(
    prefix="/api/cron",
    tags=["Dashboard Cron"],
    include_in_schema=False,
)


async def require_system_scope(request: Request) -> AuthContext:
    return await require_scope(request, "system")


async def get_owner(request: Request) -> str:
    if _extract_raw_api_key(request):
        return ""
    turn = await request.app.state.services.auth.feishu_turn(
        _decode_dashboard_session(request)
    )
    return turn.owner if turn else ""


async def get_service(request: Request) -> CronService:
    return request.app.state.services.cron


def _payload_dict(payload: CronJobRequest) -> dict:
    return payload.model_dump(exclude_none=True)


def _raise_cron_error(exc: CronServiceError) -> None:
    raise ApiError(str(exc)) from exc


async def _list_jobs(job_type: str | None, service: CronService, owner: str):
    try:
        return ok(await service.list_jobs(job_type, owner=owner))
    except CronServiceError as exc:
        _raise_cron_error(exc)


async def _create_job(payload: CronJobRequest, service: CronService, owner: str):
    try:
        return ok(await service.create_job(_payload_dict(payload), owner=owner))
    except CronServiceError as exc:
        _raise_cron_error(exc)


async def _update_job(
    job_id: str, payload: CronJobRequest, service: CronService, owner: str
):
    try:
        return ok(await service.update_job(job_id, _payload_dict(payload), owner=owner))
    except CronServiceError as exc:
        _raise_cron_error(exc)


async def _delete_job(job_id: str, service: CronService, owner: str):
    try:
        await service.delete_job(job_id, owner=owner)
        return ok(message="deleted")
    except CronServiceError as exc:
        _raise_cron_error(exc)


async def _run_job(job_id: str, service: CronService, owner: str):
    try:
        await service.run_job_now(job_id, owner=owner)
        return ok(message="started")
    except CronServiceError as exc:
        _raise_cron_error(exc)


@router.get("/cron/runs", operation_id="listCronRuns", response_model=CronRunsResponse)
async def list_cron_runs(
    response: Response,
    before: int | None = Query(default=None, gt=0),
    limit: int = Query(default=50, ge=1, le=100),
    _auth: AuthContext = Depends(require_system_scope),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return ok(await service.list_runs(owner=owner, before=before, limit=limit))
    except CronServiceError as exc:
        _raise_cron_error(exc)


@router.get("/cron/jobs")
async def list_cron_jobs(
    job_type: str | None = Query(default=None, alias="type"),
    _auth: AuthContext = Depends(require_system_scope),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    return await _list_jobs(job_type, service, owner)


@router.post("/cron/jobs")
async def create_cron_job(
    payload: CronJobRequest,
    _auth: AuthContext = Depends(require_system_scope),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    return await _create_job(payload, service, owner)


@router.patch("/cron/jobs/{job_id}")
async def update_cron_job(
    job_id: str,
    payload: CronJobRequest,
    _auth: AuthContext = Depends(require_system_scope),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    return await _update_job(job_id, payload, service, owner)


@router.delete("/cron/jobs/{job_id}")
async def delete_cron_job(
    job_id: str,
    _auth: AuthContext = Depends(require_system_scope),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    return await _delete_job(job_id, service, owner)


@router.post("/cron/jobs/{job_id}/run")
async def run_cron_job(
    job_id: str,
    _auth: AuthContext = Depends(require_system_scope),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    return await _run_job(job_id, service, owner)


@legacy_router.get("/jobs")
async def list_dashboard_cron_jobs(
    job_type: str | None = Query(default=None, alias="type"),
    _username: str = Depends(require_dashboard_user),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    return await _list_jobs(job_type, service, owner)


@legacy_router.post("/jobs")
async def create_dashboard_cron_job(
    payload: CronJobRequest,
    _username: str = Depends(require_dashboard_user),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    return await _create_job(payload, service, owner)


@legacy_router.patch("/jobs/{job_id}")
async def update_dashboard_cron_job(
    job_id: str,
    payload: CronJobRequest,
    _username: str = Depends(require_dashboard_user),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    return await _update_job(job_id, payload, service, owner)


@legacy_router.delete("/jobs/{job_id}")
async def delete_dashboard_cron_job(
    job_id: str,
    _username: str = Depends(require_dashboard_user),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    return await _delete_job(job_id, service, owner)


@legacy_router.post("/jobs/{job_id}/run")
async def run_dashboard_cron_job(
    job_id: str,
    _username: str = Depends(require_dashboard_user),
    service: CronService = Depends(get_service),
    owner: str = Depends(get_owner),
):
    return await _run_job(job_id, service, owner)
