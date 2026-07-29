"""Разделение проектов между пользователями.

Проверяется главным образом то, что оператор НЕ видит чужого: вместе с
проектом он получил бы доступ к паролю ключа подписи, а это возможность
выложить чужое обновление в Google Play.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.api import services
from packages.db.models import Base, Job, JobStatus, JobType, Project, User, UserRole


@pytest_asyncio.fixture
async def data(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/own.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        boss = User(telegram_id=1, username="boss", role=UserRole.super_admin)
        alice = User(telegram_id=2, username="alice", role=UserRole.operator)
        bob = User(telegram_id=3, username="bob", role=UserRole.operator)
        db.add_all([boss, alice, bob])
        await db.flush()

        db.add_all(
            [
                Project(key="a1", name="Alice One", package_name="a.one", owner_id=alice.id),
                Project(key="b1", name="Bob One", package_name="b.one", owner_id=bob.id),
                # Заведён до появления входа — владельца у него нет
                Project(key="old", name="Legacy", package_name="l.old", owner_id=None),
            ]
        )
        await db.flush()
        yield db, boss, alice, bob

    await engine.dispose()


async def _keys(session, user):
    return {p.key for p in await services.list_projects(session, user=user)}


# --- списки ------------------------------------------------------------------ #


async def test_operator_sees_only_own(data):
    session, _, alice, _ = data
    assert await _keys(session, alice) == {"a1"}


async def test_operators_do_not_see_each_other(data):
    session, _, alice, bob = data
    assert "b1" not in await _keys(session, alice)
    assert "a1" not in await _keys(session, bob)


async def test_owner_sees_everything(data):
    session, boss, _, _ = data
    assert await _keys(session, boss) == {"a1", "b1", "old"}


async def test_ownerless_project_hidden_from_operators(data):
    """Проект без владельца остался от времён до входа. Отдать его первому
    попавшемуся оператору нельзя — вместе с ним уйдёт пароль подписи."""
    session, _, alice, _ = data
    assert "old" not in await _keys(session, alice)


async def test_forgotten_user_gives_nothing(data):
    """Забытый user должен приводить к пустому списку, а не к чужим проектам:
    ошибка вызова обязана быть безопасной."""
    session, _, _, _ = data
    assert await services.list_projects(session) == []


async def test_all_users_is_explicit(data):
    """Обслуживающему вызову, которому правда нужно всё, приходится сказать
    это вслух."""
    session, _, _, _ = data
    assert len(await services.list_projects(session, all_users=True)) == 3


async def test_search_does_not_leak_across_users(data):
    """Поиск — тоже способ узнать о существовании чужого проекта."""
    session, _, alice, _ = data
    found = {p.key for p in await services.list_projects(session, "Bob", user=alice)}
    assert found == set()


# --- прямые ссылки ------------------------------------------------------------ #


async def test_direct_link_to_foreign_project_is_404(data):
    session, _, alice, bob = data
    bob_project = (await services.list_projects(session, user=bob))[0]

    assert await services.get_project(session, bob_project.id, user=alice) is None


async def test_owner_opens_any_project(data):
    session, boss, _, bob = data
    bob_project = (await services.list_projects(session, user=bob))[0]

    assert await services.get_project(session, bob_project.id, user=boss) is not None


# --- задачи ------------------------------------------------------------------- #


@pytest_asyncio.fixture
async def with_jobs(data):
    session, boss, alice, bob = data
    jobs = {}
    for user in (alice, bob):
        project = (await services.list_projects(session, user=user))[0]
        job = Job(project_id=project.id, type=JobType.build, status=JobStatus.success)
        session.add(job)
        await session.flush()
        jobs[user.username] = job
    return session, boss, alice, bob, jobs


async def test_job_of_foreign_project_is_404(with_jobs):
    """Через задачу видно лог сборки и артефакты — то есть подписанный APK."""
    session, _, alice, _, jobs = with_jobs
    assert await services.get_job(session, jobs["bob"].id, user=alice) is None


async def test_own_job_opens(with_jobs):
    session, _, alice, _, jobs = with_jobs
    assert await services.get_job(session, jobs["alice"].id, user=alice) is not None


async def test_recent_jobs_are_scoped(with_jobs):
    session, _, alice, _, jobs = with_jobs
    ids = {j.id for j in await services.recent_jobs(session, user=alice)}
    assert ids == {jobs["alice"].id}


async def test_owner_sees_all_jobs(with_jobs):
    session, boss, _, _, jobs = with_jobs
    ids = {j.id for j in await services.recent_jobs(session, user=boss)}
    assert ids == {jobs["alice"].id, jobs["bob"].id}


@pytest.mark.parametrize("call", ["list_projects", "recent_jobs"])
async def test_anonymous_gets_nothing(data, call):
    session, _, _, _ = data
    assert await getattr(services, call)(session, user=None) == []
