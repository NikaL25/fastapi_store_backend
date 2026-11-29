from __future__ import annotations

from celery import Celery
from celery.schedules import crontab

from ..config import settings

broker_url = settings.redis_url or "memory://"
result_backend = settings.redis_url or "cache+memory://"

celery_app = Celery(
    "fastapi_shop",
    broker=broker_url,
    backend=result_backend,
    include=["app.tasks.email_tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "cleanup-expired-auth-tokens-every-6h": {
            "task": "app.tasks.email_tasks.cleanup_expired_tokens_task",
            "schedule": crontab(minute=0, hour="*/6"),
        },
    },
)
