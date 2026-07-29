"""Тесты поиска по проектам. Работают на настоящей SQLite-базе, потому что
поведение ilike зависит от диалекта."""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.api import services
from packages.db.models import Base, Project


@pytest_asyncio.fixture
async def session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        db.add_all(
            [
                Project(key="affax_apps67", name="Baby Care", package_name="baby.care.app"),
                Project(key="app_291", name="Hexa Bloom", package_name="com.hexa.bloom"),
                Project(key="water_app", name="Water Reminder", package_name="io.water.remind"),
                Project(key="pct_100", name="100% Focus", package_name="com.focus.hundred"),
                # Без подчёркивания и процента — на нём видно, что спецсимволы
                # LIKE ищутся как текст, а не как «любой символ»
                Project(key="plain", name="Plain App", package_name="com.plain.one"),
            ]
        )
        await db.commit()
        yield db

    await engine.dispose()


# all_users=True: этот файл про сам поиск, а не про разделение доступа —
# оно проверяется в test_ownership.py. Без явного флага list_projects
# вернул бы пусто, потому что по умолчанию отдаёт только свои проекты.
async def _keys(session, query):
    projects = await services.list_projects(session, query, all_users=True)
    return {p.key for p in projects}


async def test_empty_query_returns_everything(session):
    assert len(await services.list_projects(session, "", all_users=True)) == 5
    assert len(await services.list_projects(session, None, all_users=True)) == 5
    assert len(await services.list_projects(session, "   ", all_users=True)) == 5


async def test_search_by_name(session):
    assert await _keys(session, "Baby") == {"affax_apps67"}
    assert await _keys(session, "Reminder") == {"water_app"}


async def test_search_is_case_insensitive(session):
    assert await _keys(session, "baby") == {"affax_apps67"}
    assert await _keys(session, "BABY") == {"affax_apps67"}
    assert await _keys(session, "bAbY cArE") == {"affax_apps67"}


async def test_search_by_package_name(session):
    assert await _keys(session, "com.hexa") == {"app_291"}
    assert await _keys(session, "io.water.remind") == {"water_app"}


async def test_search_by_project_key(session):
    assert await _keys(session, "app_291") == {"app_291"}
    assert await _keys(session, "affax") == {"affax_apps67"}


async def test_search_matches_substring_anywhere(session):
    assert await _keys(session, "care") == {"affax_apps67"}
    assert await _keys(session, "loom") == {"app_291"}


async def test_search_can_match_several(session):
    # «app» встречается и в ключах, и в названиях, и в package
    assert await _keys(session, "app") == {"affax_apps67", "app_291", "water_app", "plain"}


async def test_no_matches_returns_empty(session):
    assert await _keys(session, "несуществующее") == set()


@pytest.mark.parametrize("wildcard", ["%", "_", "%%", "%_%"])
async def test_like_wildcards_are_treated_as_text(session, wildcard):
    """Без экранирования «%» означал бы «любая строка» и возвращал всё подряд.

    Проект «plain» не содержит ни процента, ни подчёркивания — если он попал
    в выдачу, спецсимвол сработал как шаблон.
    """
    keys = await _keys(session, wildcard)
    assert "plain" not in keys, f"«{wildcard}» сработал как шаблон, а не как текст"


async def test_percent_is_searchable_as_literal(session):
    assert await _keys(session, "100%") == {"pct_100"}


async def test_underscore_is_searchable_as_literal(session):
    """«_» в LIKE — это «любой один символ»; без экранирования запрос
    «app_291» нашёл бы и «app-291», и «appX291»."""
    assert await _keys(session, "_291") == {"app_291"}
