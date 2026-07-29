"""Фоновые проверки порогов и уборка (ТЗ §7.2, §23, §25.1).

Блок «Требуют внимания» на дашборде показывает проблему тому, кто открыл
дашборд. Этого мало: документ истекает независимо от того, зашёл кто-нибудь
на страницу или нет. Поэтому те же пороги проверяются фоном, и по каждому
создаётся уведомление — один раз, а не при каждом проходе.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from arq import cron
from sqlalchemy import delete, select

from apps.api import analytics
from packages.db.models import (
    IdempotencyKey,
    Notification,
    NotificationChannel,
    NotificationKind,
    User,
    UserRole,
)
from packages.db.session import session_scope

logger = logging.getLogger("affax.worker.monitoring")

IDEMPOTENCY_TTL = timedelta(days=7)
"""Сколько живут ключи идемпотентности. Неделя с запасом покрывает любой
разумный ретрай; дольше — это уже не повтор, а новая операция, и отвечать
на неё сохранённым результатом неправильно."""

KIND_BY_ALERT = {
    "document_expiring": NotificationKind.document_expiring,
    "document_expired": NotificationKind.document_expiring,
    "verification_no_response": NotificationKind.verification_waiting_too_long,
    "verification_unfinished": NotificationKind.verification_waiting_too_long,
    "publishing_rejected": NotificationKind.publishing_rejected,
    "application_incomplete": NotificationKind.critical_mismatch,
    "account_stuck": NotificationKind.critical_mismatch,
}


async def check_thresholds(ctx: dict) -> dict[str, int]:
    """Проверить пороги §7.2 и создать недостающие уведомления."""
    created = 0
    async with session_scope() as session:
        alerts = await analytics.attention_items(session)
        if not alerts:
            return {"alerts": 0, "created": 0}

        recipients = list(
            await session.scalars(
                select(User).where(
                    User.is_active.is_(True),
                    User.role.in_([UserRole.super_admin, UserRole.admin]),
                )
            )
        )
        if not recipients:
            logger.warning("Некому отправлять предупреждения: нет активных администраторов")
            return {"alerts": len(alerts), "created": 0}

        for alert in alerts:
            kind = KIND_BY_ALERT.get(alert["kind"])
            if kind is None:
                continue

            for user in recipients:
                # Повтор гасится проверкой уже созданного уведомления по той
                # же сущности: без неё администратор получал бы одно и то же
                # сообщение о просроченном документе каждый час
                existing = await session.scalar(
                    select(Notification).where(
                        Notification.kind == kind,
                        Notification.entity_type == alert["entity_type"],
                        Notification.entity_id == alert["entity_id"],
                        Notification.recipient_user_id == user.id,
                    )
                )
                if existing is not None:
                    continue

                session.add(
                    Notification(
                        kind=kind,
                        channel=NotificationChannel.telegram,
                        recipient_user_id=user.id,
                        title=_title(alert),
                        body=alert["message"],
                        entity_type=alert["entity_type"],
                        entity_id=alert["entity_id"],
                        payload={"severity": alert["severity"], "alert": alert["kind"]},
                    )
                )
                created += 1

    if created:
        logger.info("Создано предупреждений: %s из %s событий", created, len(alerts))
    return {"alerts": len(alerts), "created": created}


def _title(alert: dict) -> str:
    prefix = "Критично" if alert["severity"] == "critical" else "Внимание"
    return f"{prefix}: {alert['kind']}"[:200]


async def cleanup_idempotency_keys(ctx: dict) -> dict[str, int]:
    """Удалить устаревшие ключи идемпотентности (§25.1).

    Таблица растёт по числу критических операций и без уборки живёт вечно.
    Сам ответ операции при этом не теряется — он есть в Audit Log и в самой
    карточке.
    """
    deadline = datetime.now(UTC) - IDEMPOTENCY_TTL
    async with session_scope() as session:
        result = await session.execute(
            delete(IdempotencyKey).where(IdempotencyKey.created_at < deadline)
        )
    removed = result.rowcount or 0
    if removed:
        logger.info("Удалено устаревших ключей идемпотентности: %s", removed)
    return {"removed": removed}


# Пороги проверяются раз в час: §7.2 оперирует днями, и более частый проход
# только нагружал бы базу
hourly_thresholds = cron(check_thresholds, minute={5}, run_at_startup=False)

# Уборка ключей — ночью, вместе с остальным сборщиком мусора
nightly_idempotency_cleanup = cron(cleanup_idempotency_keys, hour={4}, minute={30})
