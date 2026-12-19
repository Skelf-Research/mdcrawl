"""arq worker settings. Run with ``mdcrawl worker``."""

from __future__ import annotations

from arq.connections import RedisSettings
from arq.worker import Worker, func

from .config import get_settings
from .tasks import QUEUE_NAME, TASKS


def build_worker(**overrides) -> Worker:
    settings = get_settings()
    options = dict(
        functions=[func(spec.function, name=spec.name) for spec in TASKS.values()],
        redis_settings=RedisSettings.from_dsn(settings.redis_url),
        queue_name=QUEUE_NAME,
        max_jobs=settings.worker_concurrency,
        job_timeout=3600,
        keep_result=settings.task_result_ttl,
        allow_abort_jobs=True,
    )
    options.update(overrides)
    return Worker(**options)


def run() -> None:
    build_worker().run()
