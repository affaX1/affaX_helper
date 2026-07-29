"""Асинхронная сессия SQLAlchemy — одна на весь проект (API, бот, воркеры).

Движок создаётся лениво, при первом обращении. Иначе любой импорт модуля,
который лишь упоминает БД, требовал бы установленного драйвера и живого
DATABASE_URL — из-за чего, например, тест маскирования логов падал бы на
отсутствии asyncpg.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from packages.core.settings import get_settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        options: dict = {"echo": settings.debug}

        # Параметры пула существуют только у серверных БД: SQLite работает
        # через NullPool и на них ругается TypeError'ом.
        if not settings.database_url.startswith("sqlite"):
            options |= {"pool_pre_ping": True, "pool_size": 10, "max_overflow": 20}

        _engine = create_async_engine(settings.database_url, **options)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(get_engine(), expire_on_commit=False, class_=AsyncSession)
    return _session_factory


async def dispose_engine() -> None:
    """Закрыть пул. Вызывается при остановке воркера или API."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Транзакция с автокоммитом на успехе и откатом на исключении."""
    async with get_session_factory()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_session() -> AsyncIterator[AsyncSession]:
    """Зависимость FastAPI."""
    async with session_scope() as session:
        yield session
