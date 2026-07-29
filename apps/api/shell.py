"""Данные, нужные каркасу любой страницы.

Отдельным модулем, потому что страниц стало несколько роутеров, а забыть
что-нибудь из этого набора легко: пропущенный queue_backend превращает
подсказку про режим очереди в прочерк, пропущенная тема — в моргание белым
при загрузке. Ошибка тихая, поэтому и собрано в одном месте.
"""

from __future__ import annotations

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api import app_settings, services
from packages.db.models import Project


async def page_shell(request: Request, session: AsyncSession, nav: str) -> dict:
    user = request.state.user
    return {
        "nav": nav,
        "user": user,
        "queue_backend": getattr(request.app.state, "queue_backend", None),
        "project_count": await session.scalar(
            select(func.count(Project.id)).where(*services.owned_by(user))
        )
        or 0,
        # Тема применяется скриптом в <head> до первой отрисовки, иначе
        # тёмная тема моргнёт белым
        "theme": (await app_settings.get_settings(session)).theme,
    }
