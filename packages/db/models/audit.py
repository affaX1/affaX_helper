"""Неизменяемый журнал действий (ТЗ §18, §28)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from packages.db.models.base import Base, JSONType


class AuditEvent(Base):
    """Неизменяемый журнал действий (ТЗ §18.1, §28).

    Кто что запустил и, главное, кто когда смотрел пароли подписи и документы
    личности. Прежняя таблица `audit_log` хранила только факт действия; здесь
    добавлены старое и новое значения, основание изменения и correlation_id —
    без них журнал отвечает на вопрос «что произошло», но не на вопрос
    «что именно изменилось и почему», ради которого он и ведётся.

    Записи не обновляются и не удаляются: §28.2 запрещает это даже
    администратору. Модель намеренно не имеет `updated_at` — менять здесь
    нечего.
    """

    __tablename__ = "audit_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    """Всегда UTC. Локальное время показывает интерфейс (§28.2)."""

    event_type: Mapped[str] = mapped_column(String(64), index=True)
    entity_type: Mapped[str | None] = mapped_column(String(64), index=True)
    entity_id: Mapped[int | None] = mapped_column(Integer)

    actor_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    """SET NULL, а не CASCADE: удаление пользователя не должно стирать след
    его действий — иначе журнал чистится через удаление учётки."""

    old_values: Mapped[dict] = mapped_column(JSONType, default=dict)
    new_values: Mapped[dict] = mapped_column(JSONType, default=dict)
    reason: Mapped[str | None] = mapped_column(Text)

    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(256))
    device_fingerprint: Mapped[str | None] = mapped_column(String(64))

    correlation_id: Mapped[str | None] = mapped_column(String(36), index=True)
    """Связывает событие с ответом API и с соседними событиями одного
    запроса (§25.1, §25.3)."""

    links: Mapped[dict] = mapped_column(JSONType, default=dict)
    """Ссылки на связанные сущности: {"company_id": 4, "case_id": 12}."""

    meta: Mapped[dict] = mapped_column(JSONType, default=dict)

    __table_args__ = (Index("ix_audit_entity", "entity_type", "entity_id"),)


