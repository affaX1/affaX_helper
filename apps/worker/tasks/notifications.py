"""Доставка уведомлений (ТЗ §23).

Бизнес-логика кладёт уведомление в базу в той же транзакции, что и событие,
а отправкой занимается этот воркер. Разделение не ради красоты: недоступный
Telegram не должен превращать успешную отправку верификации в ошибку, а
повторная попытка доставки не должна повторять само событие.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import httpx
from arq import cron
from sqlalchemy import select

from packages.core.settings import get_settings
from packages.db.models import (
    Notification,
    NotificationChannel,
    NotificationStatus,
    User,
)
from packages.db.session import session_scope

logger = logging.getLogger("affax.worker.notifications")

MAX_ATTEMPTS = 5
"""После пяти неудач уведомление помечается failed и перестаёт мешать
очереди. Событие при этом никуда не девается — оно есть в Audit Log."""

BATCH = 50


async def deliver_pending(ctx: dict) -> dict[str, int]:
    """Отправить накопившиеся уведомления.

    Батчем, а не по одному на задачу: уведомлений много и они мелкие, а
    задача на каждое означала бы очередь из тысяч записей ради одного
    HTTP-запроса каждая.
    """
    settings = get_settings()
    sent = failed = skipped = 0

    async with session_scope() as session:
        rows = list(
            await session.scalars(
                select(Notification)
                .where(
                    Notification.status == NotificationStatus.pending,
                    Notification.attempts < MAX_ATTEMPTS,
                )
                .order_by(Notification.created_at)
                .limit(BATCH)
            )
        )

        for notification in rows:
            notification.attempts += 1

            if notification.channel is NotificationChannel.in_app:
                # Внутренние уведомления никуда не отправляются: они уже
                # доставлены самим фактом записи в базу
                notification.status = NotificationStatus.sent
                notification.sent_at = datetime.now(UTC)
                sent += 1
                continue

            if notification.channel is not NotificationChannel.telegram:
                notification.status = NotificationStatus.skipped
                notification.last_error = "Канал не поддерживается"
                skipped += 1
                continue

            chat_id = await _chat_id(session, notification.recipient_user_id)
            if not settings.telegram_bot_token or chat_id is None:
                # «Некуда отправлять» и «отправка сломалась» требуют разных
                # действий, поэтому и статусы разные
                notification.status = NotificationStatus.skipped
                notification.last_error = (
                    "Не задан токен бота" if not settings.telegram_bot_token
                    else "У получателя нет Telegram ID"
                )
                skipped += 1
                continue

            try:
                await _send_telegram(settings.telegram_bot_token, chat_id, notification)
            except Exception as exc:  # noqa: BLE001 — любая ошибка сети это ретрай
                notification.last_error = str(exc)[:300]
                if notification.attempts >= MAX_ATTEMPTS:
                    notification.status = NotificationStatus.failed
                logger.warning(
                    "Уведомление %s не доставлено (попытка %s): %s",
                    notification.id,
                    notification.attempts,
                    exc,
                )
                failed += 1
                continue

            notification.status = NotificationStatus.sent
            notification.sent_at = datetime.now(UTC)
            notification.last_error = None
            sent += 1

    if sent or failed or skipped:
        logger.info("Уведомления: отправлено %s, ошибок %s, пропущено %s", sent, failed, skipped)
    return {"sent": sent, "failed": failed, "skipped": skipped}


async def _chat_id(session, user_id: int | None) -> int | None:
    if user_id is None:
        return None
    user = await session.get(User, user_id)
    return user.telegram_id if user else None


async def _send_telegram(token: str, chat_id: int, notification: Notification) -> None:
    text = f"<b>{_escape(notification.title)}</b>\n\n{_escape(notification.body)}"
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text[:4096], "parse_mode": "HTML"},
        )
        response.raise_for_status()


def _escape(value: str) -> str:
    """Экранирование для HTML-разметки Telegram.

    Текст уведомления содержит ответы Google и названия компаний — угловая
    скобка в них разломала бы разметку и сообщение не отправилось бы вовсе.
    """
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# Раз в минуту: §23 не требует мгновенной доставки, а частый опрос пустой
# таблицы — лишняя нагрузка на базу
periodic_delivery = cron(deliver_pending, minute=set(range(0, 60)), run_at_startup=True)
