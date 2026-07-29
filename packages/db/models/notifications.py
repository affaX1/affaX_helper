"""Уведомления (ТЗ §23).

Хранятся в базе, а не отправляются сразу из бизнес-логики. Причина простая:
недоступный Telegram не должен превращать успешную отправку верификации в
ошибку. Логика создаёт запись в той же транзакции, что и само событие, а
доставкой занимается отдельный процесс — и его падение не откатывает работу.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from packages.db.models.base import Base, JSONType


class NotificationChannel(str, enum.Enum):
    """§23. Почта появится позже — поле есть с самого начала, чтобы её
    добавление не потребовало миграции данных."""

    telegram = "telegram"
    in_app = "in_app"
    email = "email"


class NotificationStatus(str, enum.Enum):
    pending = "pending"
    sent = "sent"
    failed = "failed"
    skipped = "skipped"
    """Канал не настроен. Отдельно от `failed`: «некуда отправлять» и
    «отправка сломалась» требуют разных действий."""


class NotificationKind(str, enum.Enum):
    """События из §23."""

    document_expiring = "document_expiring"
    verification_waiting_too_long = "verification_waiting_too_long"
    verification_result = "verification_result"
    build_finished = "build_finished"
    build_failed = "build_failed"
    publishing_submitted = "publishing_submitted"
    publishing_rejected = "publishing_rejected"
    critical_mismatch = "critical_mismatch"
    new_login = "new_login"
    sensitive_document_access = "sensitive_document_access"


class Notification(Base):
    __tablename__ = "notification"

    id: Mapped[int] = mapped_column(primary_key=True)

    kind: Mapped[NotificationKind] = mapped_column(Enum(NotificationKind), nullable=False)
    channel: Mapped[NotificationChannel] = mapped_column(
        Enum(NotificationChannel), nullable=False
    )
    status: Mapped[NotificationStatus] = mapped_column(
        Enum(NotificationStatus), default=NotificationStatus.pending, nullable=False, index=True
    )

    recipient_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE")
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    """Текст готовится при создании, а не при отправке: доставщик не должен
    ходить в базу за карточками, которые к тому моменту могли измениться."""

    entity_type: Mapped[str | None] = mapped_column(String(64))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)

    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_notification_status_created", "status", "created_at"),)
