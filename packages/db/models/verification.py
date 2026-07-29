"""Verification Cases: попытки прохождения верификации Google (ТЗ §13).

Каждая попытка — отдельный кейс (§13.1). Это не бюрократия: аккаунт, который
верифицировался с третьего раза, и аккаунт, прошедший с первого, — разные
факты для §21.1, а перезапись одной строки «текущее состояние верификации»
стёрла бы разницу между ними.

Snapshot (§13.3) фиксирует данные на момент отправки и после этого не
меняется. Без него ответ на вопрос «что именно мы отправили в Google» через
месяц звучал бы как «то, что сейчас в карточке» — то есть никак.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from packages.db.models.base import Base, JSONType, TimestampMixin


class VerificationType(str, enum.Enum):
    """Что именно проверяет Google (§13.2 «тип проверки»)."""

    identity = "identity"
    business = "business"
    address = "address"
    payments_profile = "payments_profile"
    phone = "phone"
    duns = "duns"
    combined = "combined"
    other = "other"


class VerificationStatus(str, enum.Enum):
    """Состояние самой попытки."""

    draft = "draft"
    """Кейс создан, checklist ещё не выполнялся."""
    checks_failed = "checks_failed"
    """Checklist выполнен и заблокировал отправку."""
    ready = "ready"
    """Checklist пройден, snapshot можно фиксировать."""
    submitted = "submitted"
    """Данные отправлены в Google, snapshot заморожен."""
    responded = "responded"
    """Ответ получен и записан."""
    cancelled = "cancelled"


class VerificationOutcome(str, enum.Enum):
    """Итог попытки (§13.2)."""

    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    more_info_requested = "more_info_requested"
    no_response = "no_response"
    """Ответа не было дольше разумного срока (§7.2: 14 дней). Это тоже
    результат, и в статистике он не должен выглядеть как «ещё ждём»."""
    cancelled = "cancelled"


class RejectionReason(str, enum.Enum):
    """Справочник причин отказа (§13.5).

    Классификация обязательна: свободный текст ответа Google нельзя
    сгруппировать, а §21.1 требует статистику по причинам отказов. Пункт
    `unknown_other` существует, чтобы не заставлять оператора подгонять
    непонятный ответ под ближайшую знакомую причину — подгонка испортила бы
    статистику сильнее, чем честное «непонятно».
    """

    identity_data_mismatch = "identity_data_mismatch"
    company_data_mismatch = "company_data_mismatch"
    address_mismatch = "address_mismatch"
    invalid_or_expired_document = "invalid_or_expired_document"
    unreadable_document = "unreadable_document"
    incomplete_document = "incomplete_document"
    representative_authority_not_confirmed = "representative_authority_not_confirmed"
    payments_profile_mismatch = "payments_profile_mismatch"
    duns_mismatch = "duns_mismatch"
    duplicate_or_inconsistent_information = "duplicate_or_inconsistent_information"
    policy_or_high_risk_review = "policy_or_high_risk_review"
    unknown_other = "unknown_other"


class VerificationCase(Base, TimestampMixin):
    """§13.2."""

    __tablename__ = "verification_case"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("developer_account.id", ondelete="CASCADE"), index=True, nullable=False
    )

    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    """Номер попытки внутри аккаунта, начиная с единицы (§13.1)."""

    verification_type: Mapped[VerificationType] = mapped_column(
        Enum(VerificationType), nullable=False
    )
    request_reason: Mapped[str | None] = mapped_column(Text)

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Участники на момент создания кейса. Дублируют связи аккаунта намеренно:
    # представителя могут сменить между попытками, и вопрос «кто подавал
    # вторую попытку» должен иметь ответ, не зависящий от текущей карточки
    person_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"))
    company_id: Mapped[int | None] = mapped_column(ForeignKey("company.id", ondelete="SET NULL"))
    phone_id: Mapped[int | None] = mapped_column(ForeignKey("phone.id", ondelete="SET NULL"))
    payment_method_id: Mapped[int | None] = mapped_column(
        ForeignKey("payment_method.id", ondelete="SET NULL")
    )

    status: Mapped[VerificationStatus] = mapped_column(
        Enum(VerificationStatus), default=VerificationStatus.draft, nullable=False, index=True
    )
    outcome: Mapped[VerificationOutcome] = mapped_column(
        Enum(VerificationOutcome), default=VerificationOutcome.pending, nullable=False, index=True
    )

    google_response_text: Mapped[str | None] = mapped_column(Text)
    rejection_reason: Mapped[RejectionReason | None] = mapped_column(
        Enum(RejectionReason), index=True
    )
    internal_analysis: Mapped[str | None] = mapped_column(Text)
    recommended_next_action: Mapped[str | None] = mapped_column(Text)

    responsible_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL")
    )
    manual_confirmations: Mapped[list] = mapped_column(JSONType, default=list)
    """Коды проверок §13.4, подтверждённых человеком: полнота и читаемость
    документов автоматически не проверяются."""

    checks: Mapped[list[VerificationCheck]] = relationship(
        back_populates="case", cascade="all, delete-orphan", order_by="VerificationCheck.id"
    )
    snapshot: Mapped[VerificationSnapshot | None] = relationship(
        back_populates="case", uselist=False, cascade="all, delete-orphan"
    )
    events: Mapped[list[VerificationEvent]] = relationship(
        back_populates="case", cascade="all, delete-orphan", order_by="VerificationEvent.id"
    )

    __table_args__ = (
        UniqueConstraint("account_id", "attempt_number", name="uq_verification_attempt"),
        Index("ix_verification_account_status", "account_id", "status"),
        Index("ix_verification_outcome_reason", "outcome", "rejection_reason"),
    )


class VerificationCheck(Base):
    """Результат одной проверки checklist на момент запуска (§13.4).

    Хранится, а не пересчитывается: отчёт, пересчитанный сегодня, покажет
    сегодняшние данные, а вопрос стоит «что показывал checklist в момент
    отправки». Это же требование §4.3 к snapshot, только про проверки.
    """

    __tablename__ = "verification_check"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("verification_case.id", ondelete="CASCADE"), index=True, nullable=False
    )
    case: Mapped[VerificationCase] = relationship(back_populates="checks")

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    verdict: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    field: Mapped[str | None] = mapped_column(String(64))
    ran_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class VerificationSnapshot(Base):
    """Неизменяемый снимок данных на момент отправки (§13.3, §4.3).

    Хранится целиком в JSON, а не ссылками на карточки: ссылка приведёт к
    сегодняшнему значению, а смысл снимка ровно в том, чтобы последующее
    изменение карточки не меняло историю старой попытки.

    Модель намеренно без `updated_at` и без методов изменения: менять здесь
    нечего.
    """

    __tablename__ = "verification_snapshot"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("verification_case.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    case: Mapped[VerificationCase] = relationship(back_populates="snapshot")

    payload: Mapped[dict] = mapped_column(JSONType, nullable=False)
    """Юридическое название, регистрационный номер, адрес, D-U-N-S, данные
    представителя, тип аккаунта, платёжный профиль, список документов с
    хешами и результаты checklist — всё, что перечислено в §13.3."""

    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    """Хеш снимка. Позволяет доказать, что запись не подменили: пересчитать
    его по содержимому может кто угодно, а совпадение с сохранённым значит,
    что содержимое то же."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL")
    )


class VerificationEvent(Base):
    """Событие по кейсу для ленты §18."""

    __tablename__ = "verification_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("verification_case.id", ondelete="CASCADE"), index=True, nullable=False
    )
    case: Mapped[VerificationCase] = relationship(back_populates="events")

    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    correlation_id: Mapped[str | None] = mapped_column(String(36))
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class IdempotencyKey(Base):
    """Ключ идемпотентности критических операций (§25.1, §30.2).

    Повторная отправка формы, ретрай очереди и двойной клик — обычное дело.
    Без этой таблицы второй запрос создал бы вторую попытку верификации или
    второй платёж; с ней он получает тот же ответ, что и первый.

    Ответ хранится целиком: вернуть «уже сделано» без тела означало бы, что
    клиент после ретрая не знает результат своей же операции.
    """

    __tablename__ = "idempotency_key"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(200), nullable=False)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))

    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    """Хеш тела запроса. Тот же ключ с другим телом — это ошибка клиента, а
    не повтор, и отвечать на него сохранённым результатом нельзя."""

    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict] = mapped_column(JSONType, nullable=False)
    completed: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    __table_args__ = (UniqueConstraint("key", "endpoint", name="uq_idempotency_key_endpoint"),)
