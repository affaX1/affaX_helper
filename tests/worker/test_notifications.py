"""Доставка уведомлений §23.

Главное свойство: недоступный Telegram не должен ломать бизнес-операцию.
Уведомление уже лежит в базе, и его доставка — отдельная задача, которая
может падать и повторяться.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.worker.tasks import notifications as task
from packages.db.models import (
    Base,
    Notification,
    NotificationChannel,
    NotificationKind,
    NotificationStatus,
    User,
    UserRole,
)


@pytest_asyncio.fixture
async def factory(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/notify.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    from packages.db import session as db_session

    monkeypatch.setattr(db_session, "get_session_factory", lambda: maker)
    yield maker
    await engine.dispose()


async def add(factory, **overrides) -> int:
    """Добавить уведомление, переиспользуя получателя, если он уже заведён."""
    async with factory() as session:
        user = await session.scalar(select(User).where(User.telegram_id == 555))
        if user is None:
            user = User(telegram_id=555, username="boss", role=UserRole.super_admin)
            session.add(user)
            await session.flush()

        values = {
            "kind": NotificationKind.verification_result,
            "channel": NotificationChannel.telegram,
            "recipient_user_id": user.id,
            "title": "Верификация #1",
            "body": "Одобрено",
        }
        values.update(overrides)
        notification = Notification(**values)
        session.add(notification)
        await session.commit()
        return notification.id


async def load(factory, notification_id: int) -> Notification:
    async with factory() as session:
        return await session.get(Notification, notification_id)


async def test_in_app_notification_is_delivered_by_existing(factory):
    """Внутреннее уведомление доставлено самим фактом записи в базу."""
    notification_id = await add(factory, channel=NotificationChannel.in_app)

    result = await task.deliver_pending({})

    assert result["sent"] == 1
    assert (await load(factory, notification_id)).status is NotificationStatus.sent


async def test_missing_bot_token_marks_skipped_not_failed(factory, monkeypatch):
    """«Некуда отправлять» и «отправка сломалась» требуют разных действий."""
    from packages.core import settings as core_settings

    core_settings.get_settings.cache_clear()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    notification_id = await add(factory)

    result = await task.deliver_pending({})
    row = await load(factory, notification_id)

    assert result["skipped"] == 1
    assert row.status is NotificationStatus.skipped
    assert "токен" in row.last_error
    core_settings.get_settings.cache_clear()


async def test_recipient_without_telegram_is_skipped(factory, monkeypatch):
    from packages.core import settings as core_settings

    core_settings.get_settings.cache_clear()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    notification_id = await add(factory, recipient_user_id=None)

    await task.deliver_pending({})
    row = await load(factory, notification_id)

    assert row.status is NotificationStatus.skipped
    core_settings.get_settings.cache_clear()


async def test_network_failure_is_retried_then_given_up(factory, monkeypatch):
    """Пять неудач — и уведомление перестаёт мешать очереди. Событие при
    этом никуда не девается: оно есть в Audit Log."""
    from packages.core import settings as core_settings

    core_settings.get_settings.cache_clear()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")

    async def boom(*args, **kwargs):
        raise RuntimeError("сеть недоступна")

    monkeypatch.setattr(task, "_send_telegram", boom)
    notification_id = await add(factory)

    for _ in range(task.MAX_ATTEMPTS):
        await task.deliver_pending({})

    row = await load(factory, notification_id)
    assert row.status is NotificationStatus.failed
    assert row.attempts == task.MAX_ATTEMPTS
    assert "сеть недоступна" in row.last_error
    core_settings.get_settings.cache_clear()


async def test_successful_send_marks_sent(factory, monkeypatch):
    from packages.core import settings as core_settings

    core_settings.get_settings.cache_clear()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")

    sent: list[tuple] = []

    async def capture(token, chat_id, notification):
        sent.append((token, chat_id, notification.title))

    monkeypatch.setattr(task, "_send_telegram", capture)
    notification_id = await add(factory)

    await task.deliver_pending({})
    row = await load(factory, notification_id)

    assert sent == [("123:abc", 555, "Верификация #1")]
    assert row.status is NotificationStatus.sent
    assert row.sent_at is not None
    core_settings.get_settings.cache_clear()


async def test_delivered_notification_is_not_sent_twice(factory, monkeypatch):
    from packages.core import settings as core_settings

    core_settings.get_settings.cache_clear()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")

    calls = []
    monkeypatch.setattr(task, "_send_telegram", lambda *a: calls.append(a) or _noop())
    await add(factory)

    await task.deliver_pending({})
    second = await task.deliver_pending({})

    assert second == {"sent": 0, "failed": 0, "skipped": 0}
    core_settings.get_settings.cache_clear()


async def _noop():
    return None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("<b>", "&lt;b&gt;"), ("A & B", "A &amp; B"), ("обычный текст", "обычный текст")],
)
def test_html_is_escaped(raw, expected):
    """Ответ Google и названия компаний содержат угловые скобки — без
    экранирования сообщение не отправится вовсе."""
    assert task._escape(raw) == expected


async def test_queue_is_processed_in_order(factory, monkeypatch):
    from packages.core import settings as core_settings

    core_settings.get_settings.cache_clear()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")

    order: list[str] = []

    async def capture(token, chat_id, notification):
        order.append(notification.title)

    monkeypatch.setattr(task, "_send_telegram", capture)
    await add(factory, title="Первое")
    await add(factory, title="Второе")

    await task.deliver_pending({})

    assert order == ["Первое", "Второе"]
    core_settings.get_settings.cache_clear()


async def test_pending_notifications_are_picked_up(factory):
    """Уведомление, созданное бизнес-логикой, обязано быть найдено
    доставщиком — иначе очередь копится молча."""
    await add(factory, channel=NotificationChannel.in_app)

    async with factory() as session:
        pending = await session.scalars(
            select(Notification).where(Notification.status == NotificationStatus.pending)
        )
        assert len(list(pending)) == 1

    await task.deliver_pending({})

    async with factory() as session:
        pending = await session.scalars(
            select(Notification).where(Notification.status == NotificationStatus.pending)
        )
        assert list(pending) == []
