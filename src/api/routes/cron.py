from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.schemas import (
    CronJobCreate,
    CronJobOut,
    CronJobUpdate,
    CronRunResultOut,
)
from src.api.security import Principal, authenticated_principal
from src.worker import cron_service

router = APIRouter(prefix="/v1/cron", tags=["cron"])


@router.post("/jobs", response_model=CronJobOut, status_code=201)
async def create_job(
    payload: CronJobCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> CronJobOut:
    job = await cron_service.create_job(
        session,
        principal,
        name=payload.name,
        prompt=payload.prompt,
        schedule=payload.schedule,
    )
    return CronJobOut.model_validate(job)


@router.get("/jobs", response_model=list[CronJobOut])
async def list_jobs(
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[CronJobOut]:
    jobs = await cron_service.list_jobs(session, principal)
    return [CronJobOut.model_validate(job) for job in jobs]


@router.patch("/jobs/{job_id}", response_model=CronJobOut)
async def update_job(
    job_id: str,
    payload: CronJobUpdate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> CronJobOut:
    job = await cron_service.update_job(
        session,
        principal,
        job_id=job_id,
        name=payload.name,
        prompt=payload.prompt,
        schedule=payload.schedule,
        enabled=payload.enabled,
    )
    return CronJobOut.model_validate(job)


@router.delete("/jobs/{job_id}", status_code=204)
async def delete_job(
    job_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    await cron_service.delete_job(session, principal, job_id=job_id)
    return Response(status_code=204)


@router.post("/jobs/{job_id}/run", response_model=CronRunResultOut)
async def run_job(
    job_id: str,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> CronRunResultOut:
    result = await cron_service.run_job_now(
        session, principal, job_id=job_id, settings=settings
    )
    return CronRunResultOut(
        job_id=result.job_id,
        status=result.status,
        output=result.output,
        next_run_at=result.next_run_at,
    )
