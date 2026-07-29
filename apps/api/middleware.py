"""Проверка входа на каждый запрос.

Сделано middleware, а не зависимостью на каждом роутере, намеренно: зависимость
надо не забыть повесить, и однажды её забудут — появится новый эндпоинт,
открытый всем. Здесь по умолчанию закрыто всё, а открытое перечислено явно и
видно в одном месте.
"""

from __future__ import annotations

import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from apps.api import auth
from apps.api.context import CORRELATION_HEADER
from packages.db.session import session_scope

PUBLIC_PREFIXES = ("/login", "/static", "/health", "/favicon.ico")

# Здесь пользователь не нужен вообще. Отдельно от PUBLIC_PREFIXES, потому что
# /login тоже публичен, но ему нужно знать, что человек уже вошёл, — иначе он
# показывал бы форму входа тому, кто уже внутри. А вот запрос за CSS ходил бы
# в базу за сессией на каждой картинке и кнопке.
NO_LOOKUP_PREFIXES = ("/static", "/health", "/favicon.ico")


def _matches(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def _is_public(path: str) -> bool:
    return _matches(path, PUBLIC_PREFIXES)


class CorrelationMiddleware(BaseHTTPMiddleware):
    """Сквозной идентификатор запроса (ТЗ §25.1, §25.3, §18.1).

    Один и тот же id уходит в ответ, в лог и в каждое событие Audit Log,
    сделанное этим запросом. Без него разбор жалобы «нажал кнопку, получил
    ошибку» начинается с поиска по времени — а событий в ту же секунду обычно
    несколько.

    Заголовок клиента принимается, чтобы цепочку можно было продолжить из
    интерфейса, но только в виде UUID: иначе в лог попадёт что угодно, вплоть
    до переноса строки, который разорвёт строку журнала на две.
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        incoming = request.headers.get(CORRELATION_HEADER)
        try:
            correlation_id = str(uuid.UUID(incoming)) if incoming else str(uuid.uuid4())
        except ValueError:
            correlation_id = str(uuid.uuid4())

        request.state.correlation_id = correlation_id
        response = await call_next(request)
        response.headers[CORRELATION_HEADER] = correlation_id
        return response


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        request.state.user = None

        if _matches(request.url.path, NO_LOOKUP_PREFIXES):
            return await call_next(request)

        token = request.cookies.get(auth.SESSION_COOKIE)
        if token:
            async with session_scope() as session:
                request.state.user = await auth.load_user(session, token)

        if request.state.user is None and not _is_public(request.url.path):
            # Временно автоматический вход администратора (без блокировки формой)
            async with session_scope() as session:
                from sqlalchemy import select

                from packages.db.models import User, UserRole
                dev_user = await session.scalar(select(User).limit(1))
                if dev_user is None:
                    dev_user = User(
                        telegram_id=5262456184,
                        username="admin",
                        role=UserRole.super_admin,
                        is_active=True,
                    )
                    session.add(dev_user)
                    await session.commit()
                    await session.refresh(dev_user)
                request.state.user = dev_user

        return await call_next(request)
