"""Автоматический ключ проекта.

Ключ становится именем файла подписи (`var/keystores/<ключ>.jks`) и каталога
сборок, поэтому он обязан быть латинским, коротким и уникальным. Раньше его
вводили руками; теперь он собирается из названия, и вся тяжесть переехала
сюда.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.api import services
from packages.db.models import Base, Project


@pytest_asyncio.fixture
async def session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/keys.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        yield db
    await engine.dispose()


async def _add(session, key: str) -> None:
    session.add(Project(key=key, name=key, package_name="com.x.y"))
    await session.flush()


# --- из названия -------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Baby Care", "baby_care"),
        ("Water Reminder", "water_reminder"),
        ("100% Focus", "100_focus"),
        ("  Пробелы   по   краям  ", "probely_po_krayam"),
    ],
)
async def test_key_from_name(session, name, expected):
    assert await services.suggest_key(session, name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Детские сказки", "detskie_skazki"),
        ("Мой Кошелёк", "moy_koshelek"),
        ("Намоз вақтлари", "namoz_vaqtlari"),
    ],
)
async def test_cyrillic_is_transliterated(session, name, expected):
    """Без транслитерации кириллическое название дало бы пустоту и ключ вида
    app-2, по которому потом не понять, что это за проект."""
    assert await services.suggest_key(session, name) == expected


async def test_falls_back_to_package_name(session):
    """Название из одних эмодзи — не повод падать: ключ служебный, человек
    его в форме уже не видит."""
    assert await services.suggest_key(session, "🎮🎲", "com.company.puzzle") == "puzzle"


async def test_falls_back_to_app(session):
    assert await services.suggest_key(session, "🎮", "") == "app"


async def test_key_fits_the_limit(session):
    """Длиннее 63 символов ключ не пройдёт проверку формата, а он ещё и
    становится именем файла."""
    key = await services.suggest_key(session, "Очень " * 40)

    assert len(key) <= 63
    assert services.PROJECT_KEY_RE.match(key)


# --- уникальность -------------------------------------------------------------- #


async def test_collision_gets_suffix(session):
    await _add(session, "baby_care")
    assert await services.suggest_key(session, "Baby Care") == "baby_care-2"


async def test_several_collisions_keep_counting(session):
    for key in ("baby_care", "baby_care-2", "baby_care-3"):
        await _add(session, key)

    assert await services.suggest_key(session, "Baby Care") == "baby_care-4"


# --- поведение create_project --------------------------------------------------- #


async def test_project_created_without_key(session):
    project = await services.create_project(
        session,
        services.NewProject(name="Baby Care", package_name="com.baby.care", generate_keystore=False),
    )
    assert project.key == "baby_care"


async def test_explicit_key_wins(session):
    """Задать вручную по-прежнему можно — этим пользуются, когда ключ обязан
    совпасть с именем уже существующего .jks."""
    project = await services.create_project(
        session,
        services.NewProject(
            key="app_291", name="Baby Care", package_name="com.baby.care", generate_keystore=False
        ),
    )
    assert project.key == "app_291"


async def test_explicit_duplicate_key_is_an_error(session):
    """Заданный вручную занятый ключ — ошибка, а не молчаливое переименование:
    его задают именно ради совпадения с конкретным файлом."""
    await _add(session, "app_291")

    with pytest.raises(services.ServiceError, match="уже существует"):
        await services.create_project(
            session,
            services.NewProject(
                key="app_291", name="X", package_name="com.x.y", generate_keystore=False
            ),
        )


async def test_two_projects_with_same_name_both_created(session):
    """А вот автоматический ключ обязан разойтись сам: человек его не вводил
    и повлиять на конфликт не может."""
    first = await services.create_project(
        session, services.NewProject(name="Baby Care", package_name="com.a.b", generate_keystore=False)
    )
    second = await services.create_project(
        session, services.NewProject(name="Baby Care", package_name="com.c.d", generate_keystore=False)
    )

    assert first.key != second.key
