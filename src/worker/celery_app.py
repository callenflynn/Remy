from celery import Celery

from src.api.config import get_settings

settings = get_settings()
celery_app = Celery("remy", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_track_started=True,
    timezone="UTC",
    beat_schedule={
        "remy-cron-tick": {
            "task": "remy.cron_tick",
            "schedule": float(settings.cron_poll_interval_seconds),
        }
    },
)


@celery_app.task(name="remy.health_check")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@celery_app.task(name="remy.cron_tick")
def cron_tick() -> list[dict[str, object]]:
    from src.worker.cron_service import run_due_jobs_sync

    return run_due_jobs_sync()
