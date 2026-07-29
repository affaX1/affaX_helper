"""Постановка задач в очередь с двумя бэкендами.

`redis`  — ARQ поверх Redis. Задачи переживают рестарт, параллелизм ограничен.
           Это единственный допустимый режим в проде.
`inline` — выполнение в том же процессе фоновой корутиной. Нужно только для
           локальной отладки, когда поднимать Docker ради одной сборки лишнее.

Режим `auto` пробует Redis и молча падает в inline, если его нет, — но
громко пишет об этом в лог, чтобы разница не осталась незамеченной.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from packages.core.settings import get_settings

logger = logging.getLogger(__name__)

_inline_tasks: set[asyncio.Task[Any]] = set()


class QueueBackendUnavailable(RuntimeError):
    pass


async def _redis_pool():
    from arq import create_pool
    from arq.connections import RedisSettings

    settings = get_settings()
    return await create_pool(RedisSettings.from_dsn(settings.redis_url))


async def resolve_backend() -> str:
    """Определить рабочий бэкенд. Вызывается один раз при старте приложения."""
    settings = get_settings()

    if settings.queue_backend == "inline":
        return "inline"

    try:
        pool = await _redis_pool()
        await pool.ping()
        await pool.aclose()
        return "redis"
    except Exception as exc:
        if settings.queue_backend == "redis":
            raise QueueBackendUnavailable(
                f"Redis недоступен по {settings.redis_url}, а queue_backend=redis: {exc}"
            ) from exc
        logger.warning(
            "Redis недоступен (%s) — задачи будут выполняться в процессе API. "
            "Это режим отладки: при перезапуске незавершённые задачи пропадут.",
            exc,
        )
        return "inline"


async def enqueue(function_name: str, *args: Any, backend: str = "inline") -> str:
    """Поставить задачу. Возвращает идентификатор для отслеживания."""
    if backend == "redis":
        pool = await _redis_pool()
        try:
            job = await pool.enqueue_job(function_name, *args)
            return job.job_id if job else ""
        finally:
            await pool.aclose()

    return _enqueue_inline(function_name, *args)


def _enqueue_inline(function_name: str, *args: Any) -> str:
    from apps.worker.tasks import build

    functions = {"run_build": build.run_build}
    handler = functions.get(function_name)
    if handler is None:
        raise QueueBackendUnavailable(f"Неизвестная задача: {function_name}")

    task = asyncio.create_task(handler({}, *args))
    # Держим ссылку: без неё сборщик мусора может прибить задачу на середине
    _inline_tasks.add(task)
    task.add_done_callback(_inline_tasks.discard)
    task.add_done_callback(_log_inline_failure)
    return f"inline:{id(task)}"


def _log_inline_failure(task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("Задача завершилась с ошибкой: %s", exc, exc_info=exc)
