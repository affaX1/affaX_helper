"""Общая обвязка тестов реестра: приложение с настоящей базой и входом.

TestClient крутит приложение в собственном цикле событий, поэтому асинхронный
движок между тестом и приложением не разделяется — иначе SQLAlchemy падает с
MissingGreenlet. Вместо этого база создаётся синхронным движком (это просто
файл), а приложение поднимает свой движок само, как в проде.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from packages.db.models import Base, User, UserRole

MASTER_KEY = "3Zx0lB4tGm9pQr7sVw2yA1cD8eF6hJ5kLn0oPq3RtUw="


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """Пустая база и настройки, указывающие на неё."""
    from packages.core import crypto
    from packages.core import settings as core_settings
    from packages.db import session as db_session

    path = tmp_path / "registry.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()

    monkeypatch.setenv("SECRET_KEY_MASTER", MASTER_KEY)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    # Ограничение частоты выключено: тест сценария делает за секунду больше
    # запросов, чем человек за минуту, и упирался бы в лимит вместо проверки
    # предмета. Сам лимит проверяется отдельно в tests/api/test_perimeter.py
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    core_settings.get_settings.cache_clear()
    crypto._fernet.cache_clear()

    settings = core_settings.get_settings()
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")

    # Движок приложения создаётся лениво: обнуляем, чтобы он поднялся заново
    # уже в цикле событий TestClient и с новым URL
    db_session._engine = None
    db_session._session_factory = None

    yield path

    db_session._engine = None
    db_session._session_factory = None
    core_settings.get_settings.cache_clear()
    crypto._fernet.cache_clear()


@pytest.fixture
def db(db_path):
    """Синхронная сессия для подготовки данных и проверок в тестах."""
    engine = create_engine(f"sqlite:///{db_path}")
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as session:
        yield session
    engine.dispose()


_AUTH_STATE: dict = {"user_id": None}
"""Кто «вошёл» в текущем тесте.

Уровень модуля, а не фикстуры, намеренно: стек middleware строится один раз
на приложение, поэтому подменённый dispatch первого теста используется до
конца сессии. Замыкание на локальное состояние фикстуры сработало бы ровно
один раз, а дальше все запросы уходили бы за пользователем прошлого теста —
то есть получали 401 на несуществующей уже базе.
"""

_patched = False


@pytest.fixture
def client(db_path, monkeypatch):
    """Клиент с уже выполненным входом.

    Роль по умолчанию — super_admin: тесты прав §5.4a подменяют её явно
    через `client.become`, остальным нужен доступ ко всему.
    """
    global _patched
    from apps.api import middleware
    from apps.api.main import app

    def add_user(role: UserRole, telegram_id: int) -> int:
        engine = create_engine(f"sqlite:///{db_path}")
        factory = sessionmaker(engine, expire_on_commit=False)
        with factory() as session:
            user = User(telegram_id=telegram_id, username=role.value, role=role)
            session.add(user)
            session.commit()
            session.refresh(user)
            user_id = user.id
        engine.dispose()
        return user_id

    _AUTH_STATE["user_id"] = add_user(UserRole.super_admin, 1)

    if not _patched:

        async def fake_dispatch(self, request, call_next):
            """Подменяет вход, но не права: `requires` работает по-настоящему."""
            from packages.db.session import session_scope

            async with session_scope() as db_session_:
                request.state.user = await db_session_.get(User, _AUTH_STATE["user_id"])
            return await call_next(request)

        monkeypatch.setattr(middleware.AuthMiddleware, "dispatch", fake_dispatch, raising=False)
        _patched = True

    with TestClient(app, raise_server_exceptions=False) as test_client:
        # Настоящий интерфейс читает CSRF-токен из cookie и кладёт в заголовок.
        # Тестовый клиент делает то же: иначе тесты проверяли бы поведение
        # без защиты, которая в проде включена
        from apps.api.perimeter import CSRF_COOKIE, CSRF_HEADER

        csrf = "test-csrf-token"
        test_client.cookies.set(CSRF_COOKIE, csrf)
        test_client.headers[CSRF_HEADER] = csrf

        counter = [1]

        def become(role: UserRole) -> None:
            """Выполнять следующие запросы от лица другой роли."""
            counter[0] += 1
            _AUTH_STATE["user_id"] = add_user(role, 1000 + counter[0])

        test_client.become = become
        yield test_client


@pytest.fixture
def reauthenticated(client, db_path):
    """Сессия со свежим повторным подтверждением личности (§5.3).

    Нужна там, где проверяется само чувствительное действие, а не механизм
    re-auth: без неё каждый такой тест получал бы 401 REAUTH_REQUIRED.
    """
    from apps.api.v1 import deps

    async def allow() -> None:
        return None

    client.app.dependency_overrides[deps.require_recent_reauth] = allow
    yield client
    client.app.dependency_overrides.pop(deps.require_recent_reauth, None)
