"""Owner-scoped cron jobs executed by the Remy worker through the Hermes agent."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from croniter import croniter
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.api.audit import add_audit_event
from src.api.config import Settings, get_settings
from src.api.errors import InvalidRequest, ResourceNotFound
from src.api.models import CronJob, Person, new_id, utc_now
from src.api.policy import PolicyUnavailable, authorize
from src.api.security import Capability, Principal, principal_for_person
from src.gateway.hermes_gateway import HermesGateway, HermesUnavailable
from src.gateway.openai_compatible import ProviderNotConfigured


@dataclass(frozen=True)
class CronRunResult:
    job_id: str
    status: str
    output: str | None = None
    next_run_at: datetime | None = None


Runner = Callable[[str, Principal, str], Awaitable[str]]


def clean_schedule(value: str) -> str:
    schedule = value.strip()
    if not schedule or len(schedule) > 128 or not croniter.is_valid(schedule):
        raise InvalidRequest("Schedule must be a valid five-field cron expression.")
    return schedule


def next_run_at(schedule: str, after: datetime | None = None) -> datetime:
    base = after or utc_now()
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    candidate = croniter(schedule, base).get_next(datetime)
    if candidate.tzinfo is None:
        candidate = candidate.replace(tzinfo=UTC)
    return candidate.astimezone(UTC)


def _clean_text(value: str, label: str, *, max_length: int) -> str:
    clean = value.strip()
    if not clean or len(clean) > max_length:
        raise InvalidRequest(f"{label} must be between 1 and {max_length} characters.")
    return clean


async def _authorize_cron(
    session: AsyncSession, principal: Principal, *, action: str, resource: str
) -> None:
    await authorize(
        session,
        principal,
        Capability.CRON,
        resource=resource,
        action=action,
    )


async def _find_job(session: AsyncSession, job_id: str) -> CronJob:
    try:
        result = await session.execute(select(CronJob).where(CronJob.id == job_id))
        job = result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Cron storage is unavailable.") from exc
    if job is None:
        raise ResourceNotFound("Cron job not found.")
    return job


async def create_job(
    session: AsyncSession,
    principal: Principal,
    *,
    name: str,
    prompt: str,
    schedule: str,
) -> CronJob:
    await _authorize_cron(
        session, principal, action="cron.create.authorize", resource="cron:jobs"
    )
    clean_name = _clean_text(name, "Name", max_length=128)
    clean_prompt = _clean_text(prompt, "Prompt", max_length=20_000)
    clean_expr = clean_schedule(schedule)
    now = utc_now()
    job = CronJob(
        id=new_id(),
        owner_person_id=principal.person_id,
        name=clean_name,
        prompt=clean_prompt,
        schedule=clean_expr,
        enabled=True,
        next_run_at=next_run_at(clean_expr, now),
        created_at=now,
        updated_at=now,
    )
    try:
        session.add(job)
        await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="cron.create",
            decision="allowed",
            resource=f"cron:{job.id}",
            reason="Owner created a scheduled job.",
            metadata={"schedule": clean_expr},
        )
        await session.commit()
        await session.refresh(job)
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Cron storage is unavailable.") from exc
    except Exception:
        await session.rollback()
        raise
    return job


async def list_jobs(session: AsyncSession, principal: Principal) -> list[CronJob]:
    await _authorize_cron(
        session, principal, action="cron.list.authorize", resource="cron:jobs"
    )
    try:
        result = await session.execute(
            select(CronJob)
            .where(CronJob.owner_person_id == principal.person_id)
            .order_by(CronJob.created_at, CronJob.id)
        )
        return list(result.scalars())
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Cron storage is unavailable.") from exc


async def update_job(
    session: AsyncSession,
    principal: Principal,
    *,
    job_id: str,
    name: str | None = None,
    prompt: str | None = None,
    schedule: str | None = None,
    enabled: bool | None = None,
) -> CronJob:
    await _authorize_cron(
        session, principal, action="cron.update.authorize", resource=f"cron:{job_id}"
    )
    job = await _find_job(session, job_id)
    if job.owner_person_id != principal.person_id:
        raise ResourceNotFound("Cron job not found.")
    changed: list[str] = []
    if name is not None:
        job.name = _clean_text(name, "Name", max_length=128)
        changed.append("name")
    if prompt is not None:
        job.prompt = _clean_text(prompt, "Prompt", max_length=20_000)
        changed.append("prompt")
    if schedule is not None:
        job.schedule = clean_schedule(schedule)
        job.next_run_at = next_run_at(job.schedule)
        changed.append("schedule")
    if enabled is not None:
        job.enabled = enabled
        if enabled:
            job.next_run_at = next_run_at(job.schedule)
        changed.append("enabled")
    job.updated_at = utc_now()
    try:
        await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="cron.update",
            decision="allowed",
            resource=f"cron:{job.id}",
            reason="Owner updated a scheduled job.",
            metadata={"changed": changed},
        )
        await session.commit()
        await session.refresh(job)
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Cron storage is unavailable.") from exc
    except Exception:
        await session.rollback()
        raise
    return job


async def delete_job(session: AsyncSession, principal: Principal, *, job_id: str) -> None:
    await _authorize_cron(
        session, principal, action="cron.delete.authorize", resource=f"cron:{job_id}"
    )
    job = await _find_job(session, job_id)
    if job.owner_person_id != principal.person_id:
        raise ResourceNotFound("Cron job not found.")
    try:
        await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="cron.delete",
            decision="allowed",
            resource=f"cron:{job.id}",
            reason="Owner deleted a scheduled job.",
        )
        await session.delete(job)
        await session.commit()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Cron storage is unavailable.") from exc
    except Exception:
        await session.rollback()
        raise


async def _execute_job(
    session: AsyncSession,
    job: CronJob,
    *,
    settings: Settings,
    runner: Runner | None,
    now: datetime,
) -> CronRunResult:
    person = await session.get(Person, job.owner_person_id)
    error_message: str | None = None
    output: str | None = None
    status_value = "failed"
    try:
        if (
            person is None
            or not person.is_active
            or person.revoked_at is not None
            or int(person.trust_rank) != 0
        ):
            raise PermissionError("Cron owner is not active.")
        principal = await principal_for_person(session, person, auth_source="cron")
        if runner is not None:
            output = await runner(job.prompt, principal, job.id)
        else:
            output = await HermesGateway(settings).run_once(
                job.prompt,
                principal=principal,
                conversation_id=f"cron:{job.id}",
            )
        status_value = "completed"
    except ProviderNotConfigured:
        status_value = "provider_not_configured"
        error_message = "Chat provider is not configured."
    except HermesUnavailable:
        status_value = "failed"
        error_message = "The Hermes agent runtime is unavailable."
    except PermissionError:
        status_value = "denied"
        error_message = "Cron owner is not active."
    except Exception:  # noqa: BLE001 - provider/agent errors are recorded without secrets
        status_value = "failed"
        error_message = "Scheduled run failed."

    job.last_run_at = now
    job.last_status = status_value
    job.last_error = error_message
    job.updated_at = utc_now()
    job.next_run_at = next_run_at(job.schedule, now)
    try:
        await add_audit_event(
            session,
            actor_id=job.owner_person_id,
            action="cron.run",
            decision="allowed" if status_value == "completed" else "denied",
            resource=f"cron:{job.id}",
            reason=f"Scheduled run finished with status {status_value}.",
            metadata={"job_id": job.id, "status": status_value},
        )
        await session.commit()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise PolicyUnavailable("Cron storage is unavailable.") from exc
    except Exception:
        await session.rollback()
        raise
    return CronRunResult(
        job_id=job.id,
        status=status_value,
        output=output if status_value == "completed" else None,
        next_run_at=job.next_run_at,
    )


async def run_job_now(
    session: AsyncSession,
    principal: Principal,
    *,
    job_id: str,
    settings: Settings,
    runner: Runner | None = None,
) -> CronRunResult:
    await _authorize_cron(
        session, principal, action="cron.run.authorize", resource=f"cron:{job_id}"
    )
    job = await _find_job(session, job_id)
    if job.owner_person_id != principal.person_id:
        raise ResourceNotFound("Cron job not found.")
    return await _execute_job(
        session, job, settings=settings, runner=runner, now=utc_now()
    )


async def run_due_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    runner: Runner | None = None,
    now: datetime | None = None,
    limit: int = 20,
) -> list[CronRunResult]:
    moment = now or utc_now()
    results: list[CronRunResult] = []
    async with session_factory() as session:
        try:
            due = await session.execute(
                select(CronJob)
                .where(CronJob.enabled.is_(True), CronJob.next_run_at <= moment)
                .order_by(CronJob.next_run_at, CronJob.id)
                .limit(limit)
            )
            jobs = list(due.scalars())
        except SQLAlchemyError as exc:
            await session.rollback()
            raise PolicyUnavailable("Cron storage is unavailable.") from exc
        for job in jobs:
            results.append(
                await _execute_job(
                    session, job, settings=settings, runner=runner, now=moment
                )
            )
    return results


def run_due_jobs_sync() -> list[dict[str, object]]:
    """Celery entry point: run due jobs on a fresh engine and event loop."""
    settings = get_settings()

    async def _run() -> list[CronRunResult]:
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            return await run_due_jobs(factory, settings)
        finally:
            await engine.dispose()

    results = asyncio.run(_run())
    return [
        {
            "job_id": result.job_id,
            "status": result.status,
            "next_run_at": result.next_run_at.isoformat() if result.next_run_at else None,
        }
        for result in results
    ]
