"""FastAPI-приложение: веб-интерфейс и API конвейера сборки."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from apps.api import v1
from apps.api.middleware import AuthMiddleware, CorrelationMiddleware
from apps.api.perimeter import (
    CsrfMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
)
from apps.api.routers import (
    batch_import,
    builds,
    login,
    pages,
    platform_forms,
    platform_pages,
    projects,
)
from apps.api.templating import templates
from apps.api.v1 import handlers
from apps.api.v1.errors import NotFound
from packages import security
from packages.core import queue
from packages.core.settings import get_settings
from packages.db.models import Base, Job, JobStatus
from packages.db.session import dispose_engine, get_engine

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(name)s: %(message)s")
logger = logging.getLogger("affax.api")

BASE_DIR = get_settings().data_dir.parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.ensure_dirs()

    # В дев-режиме схема создаётся сама, чтобы запуск был одной командой.
    # В проде схемой управляет Alembic и автосоздание выключено.
    if not settings.is_prod:
        async with get_engine().begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    # После падения API или остановки контейнера задача не должна навсегда
    # оставаться running. Активные сборки обычно обновляют прогресс чаще, чем
    # раз в 30 минут; старые записи безопасно считаем оборванными.
    async with get_engine().begin() as connection:
        result = await connection.execute(
            Job.__table__.update()
            .where(
                Job.status == JobStatus.running,
                Job.started_at < datetime.now(UTC) - timedelta(minutes=30),
            )
            .values(
                status=JobStatus.failed,
                finished_at=datetime.now(UTC),
                message="Сборка прервана: рабочий процесс или контейнер остановился.",
            )
        )
        if result.rowcount:
            logger.warning("Восстановлено оборванных задач: %s", result.rowcount)

    warning = security.warn_if_not_external()
    if warning:
        logger.warning(warning)

    app.state.queue_backend = await queue.resolve_backend()
    logger.info("Очередь: %s | БД: %s", app.state.queue_backend, settings.database_url)

    yield
    await dispose_engine()


# docs_url=None — встроенная страница FastAPI рисует свой собственный HTML
# без нашего каркаса, и боковая навигация на ней пропадает. Свой /docs
# отдаётся роутером pages и наследует общий шаблон.
app = FastAPI(title="affaX Publisher", version="2.0.0", lifespan=lifespan, docs_url=None)

app.mount("/static", StaticFiles(directory="apps/api/static"), name="static")

# Закрывает всё, кроме явно публичного. Стоит до роутеров, чтобы ни один
# новый эндпоинт не оказался открытым просто потому, что о нём забыли
app.add_middleware(AuthMiddleware)

# Порядок обратный порядку добавления: последний добавленный отрабатывает
# первым. Нужный порядок обработки запроса —
#   correlation → заголовки → CSRF → лимит частоты → аутентификация,
# поэтому добавляются они снизу вверх.
app.add_middleware(RateLimitMiddleware)
app.add_middleware(CsrfMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

# correlation_id должен существовать уже к моменту, когда любой из
# вышестоящих слоёв отвечает отказом, иначе у самых частых ошибок не будет
# идентификатора для разбора.
app.add_middleware(CorrelationMiddleware)

handlers.install(app)

app.include_router(v1.router)
app.include_router(login.router)
# До pages: там есть /projects/{project_id}, и /projects/import ушёл бы
# в него как project_id="import"
# Формы — до страниц: иначе /companies/new уехал бы в /companies/{company_id}
# и был бы разобран как идентификатор
app.include_router(platform_forms.router)
# До pages по той же причине: /companies и остальные разделы платформы
# не должны попасть в /projects/{project_id}
app.include_router(platform_pages.router)
app.include_router(batch_import.router)
app.include_router(pages.router)
app.include_router(projects.router)
app.include_router(builds.router)


@app.get("/health")
async def health() -> dict[str, str]:
    """Состояние сервиса.

    Провайдер хранилища секретов показан намеренно: администратор должен
    видеть, что в проде работает локальный файл вместо внешнего Vault, а не
    узнавать об этом при разборе инцидента.
    """
    return {
        "status": "ok",
        "queue": getattr(app.state, "queue_backend", "unknown"),
        "vault": security.get_vault().name,
        "vault_external": str(security.get_vault().is_external).lower(),
    }


@app.exception_handler(404)
async def not_found(request: Request, exc) -> HTMLResponse | JSONResponse:
    # Обработчик по статусу перекрывает обработчик по классу исключения,
    # поэтому конверт §25.3 для 404 собирается здесь, а не в handlers.install
    if request.url.path.startswith("/api/"):
        error = NotFound()
        return JSONResponse(
            error.envelope(getattr(request.state, "correlation_id", None)), status_code=404
        )
    return templates.TemplateResponse(
        request, "error.html", {"code": 404, "message": "Страница не найдена"}, status_code=404
    )
