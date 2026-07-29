"""Конфигурация ARQ-воркера.

Заменяет `BackgroundTasks` из v1, где задачи жили внутри процесса uvicorn:
рестарт или деплой означал потерю всей очереди, а ограничения параллелизма
не было вовсе — пять одновременных сборок Gradle съедали память сервера.

Здесь очередь в Redis, задачи переживают рестарт, параллелизм ограничен.
"""

from __future__ import annotations

from arq.connections import RedisSettings

from apps.worker.tasks import build, cleanup, monitoring, notifications
from packages.core.settings import get_settings

_settings = get_settings()


async def startup(ctx: dict) -> None:
    _settings.ensure_dirs()
    ctx["settings"] = _settings


async def shutdown(ctx: dict) -> None:
    pass


class WorkerSettings:
    """Точка входа: `arq apps.worker.settings.WorkerSettings`."""

    redis_settings = RedisSettings.from_dsn(_settings.redis_url)

    functions = [
        build.run_build,
        cleanup.collect_garbage,
        notifications.deliver_pending,
        monitoring.check_thresholds,
        monitoring.cleanup_idempotency_keys,
    ]

    on_startup = startup
    on_shutdown = shutdown

    # Каждая сборка Gradle держит 2-3 ГБ. Больше двух на 8 ГБ сервере —
    # это OOM-killer, а не ускорение.
    max_jobs = _settings.max_concurrent_builds

    # Сборка идёт минутами; ARQ по умолчанию считает задачу зависшей через 300 с
    job_timeout = _settings.build_timeout_seconds
    keep_result = 3600
    max_tries = 2

    # Сборщик мусора: чистит var/work и var/output от того, что уже уехало в Drive.
    # В v1 такого не было и накопилось 2.3 ГБ.
    cron_jobs = [
        cleanup.nightly_cleanup,
        # Доставка уведомлений §23: раз в минуту разбирает очередь, которую
        # наполняет бизнес-логика в своих транзакциях
        notifications.periodic_delivery,
        # Пороги §7.2 проверяются фоном, а не только при открытии дашборда:
        # документ истекает независимо от того, зашёл ли кто-то на страницу
        monitoring.hourly_thresholds,
        monitoring.nightly_idempotency_cleanup,
    ]
