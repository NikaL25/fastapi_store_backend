from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from fastapi import BackgroundTasks

from ..config import settings

logger = logging.getLogger(__name__)


def dispatch_async_task(
    background_tasks: Optional[BackgroundTasks],
    celery_task: Any,
    *args: Any,
) -> None:
    """
    Dispatch background work to Celery when CELERY_ENABLED=true and REDIS_URL is configured;
    otherwise execute non-blockingly via FastAPI BackgroundTasks.
    """
    if settings.celery_enabled and settings.redis_url:
        try:
            celery_task.delay(*args)
            return
        except Exception as exc:
            logger.warning(
                "Celery dispatch failed (%s); falling back to FastAPI BackgroundTasks.",
                exc,
            )

    fn: Callable[..., Any] = getattr(celery_task, "run", celery_task)
    if background_tasks is not None:
        background_tasks.add_task(fn, *args)
    else:
        try:
            fn(*args)
        except Exception as exc:
            logger.warning("Inline task execution warning: %s", exc)
