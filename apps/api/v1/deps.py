"""Зависимости эндпоинтов /api/v1: пользователь, права, повторный вход."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.v1.errors import Forbidden, ReauthRequired, Unauthorized
from packages.db.models import User, UserSession
from packages.db.session import get_session
from packages.security import Access, Permission, PermissionDenied, require


def current_user(request: Request) -> User:
    """Пользователь запроса.

    Middleware уже отдало бы 401 неавторизованному, но зависимость не
    полагается на это: маршрут могут вынести в публичный префикс, и тогда
    `request.state.user` окажется None прямо внутри защищённой логики.
    """
    user = getattr(request.state, "user", None)
    if user is None:
        raise Unauthorized()
    return user


def requires(permission: Permission) -> Callable[..., Access]:
    """Фабрика зависимости проверки права.

    Возвращает уровень доступа, а не None: эндпоинт обязан получить его и
    решить, ограничивать ли выборку владельцем. Право проверяется на сервере
    при каждом запросе (§5.4a) — скрытая в интерфейсе кнопка защитой не
    считается.

        @router.get("/companies")
        async def list_companies(access: Access = Depends(requires(Permission.registry_view))):
    """

    def dependency(user: User = Depends(current_user)) -> Access:
        try:
            return require(user.role, permission)
        except PermissionDenied as exc:
            raise Forbidden() from exc

    return dependency


async def require_recent_reauth(
    request: Request,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    """Повторное подтверждение личности перед чувствительным действием.

    По §5.3 обязательно перед скачиванием keystore, просмотром документов
    личности и массовым экспортом. Смысл — в угнанной вкладке: сессия живёт
    до двенадцати часов, и без этой проверки одного отошедшего от ноутбука
    администратора достаточно, чтобы вынести все ключи подписи.
    """
    from apps.api import auth
    from apps.api.app_settings import get_settings as load_app_settings

    token = request.cookies.get(auth.SESSION_COOKIE)
    if not token:
        raise ReauthRequired()

    row = await session.scalar(
        select(UserSession).where(UserSession.token_hash == auth.hash_token(token))
    )
    if row is None or row.last_reauth_at is None:
        raise ReauthRequired()

    settings = await load_app_settings(session)
    fresh_since = datetime.now(UTC) - timedelta(minutes=settings.reauth_valid_minutes)
    last = row.last_reauth_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    if last < fresh_since:
        raise ReauthRequired()
