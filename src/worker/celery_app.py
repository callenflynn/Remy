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
)


@celery_app.task(name="remy.health_check")
def health_check() -> dict[str, str]:
    return {"status": "ok"}
