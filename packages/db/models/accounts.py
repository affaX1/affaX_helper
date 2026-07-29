"""Developer Accounts: учётные записи в Google Play Console (ТЗ §12).

Аккаунт — объект, а не процесс (§4.6). Попытки верификации, сборки и
публикации живут отдельными сущностями и ссылаются на него. Смешать их в одну
таблицу означало бы потерять статистику §21: «аккаунт отклонён» и «третья
попытка верификации отклонена» — разные факты.

Секретов здесь нет. Пароль, TOTP seed и recovery codes хранятся во внешнем
vault, а в базе лежит только ссылка на них (§12.2) — поля, куда их можно было
бы записать, в модели отсутствуют намеренно.
"""

from __future__ import annotations

import enum
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from packages.db.models.base import Base, TimestampMixin


class Platform(str, enum.Enum):
    """Магазин приложений. Пока работаем с Google Play, но поле есть с самого
    начала: добавление App Store не должно требовать миграции данных."""

    google_play = "google_play"
    app_store = "app_store"
    other = "other"


class AccountType(str, enum.Enum):
    """§12.1. От типа зависит состав проверок §13.4: организации нужен D-U-N-S
    и подтверждение полномочий представителя, физическому лицу — нет."""

    individual = "individual"
    organization = "organization"


class AccountStatus(str, enum.Enum):
    """§12.4. Пятнадцать статусов, охватывающих весь жизненный цикл."""

    draft = "draft"
    data_check = "data_check"
    ready_for_registration = "ready_for_registration"
    registration_started = "registration_started"
    payment_pending = "payment_pending"
    payment_completed = "payment_completed"
    verification_pending = "verification_pending"
    correction_required = "correction_required"
    verified = "verified"
    publishing_enabled = "publishing_enabled"
    suspended = "suspended"
    appeal_pending = "appeal_pending"
    reinstated = "reinstated"
    terminated = "terminated"
    closed = "closed"


class TwoFactorType(str, enum.Enum):
    """§12.2. Хранится тип, а не сам второй фактор."""

    none = "none"
    sms = "sms"
    totp = "totp"
    security_key = "security_key"
    prompt = "prompt"
    backup_codes = "backup_codes"


class AccessState(str, enum.Enum):
    """Есть ли у нас фактический доступ к аккаунту."""

    unknown = "unknown"
    available = "available"
    lost = "lost"
    revoked = "revoked"


class DeveloperAccount(Base, TimestampMixin):
    """§12.1."""

    __tablename__ = "developer_account"

    id: Mapped[int] = mapped_column(primary_key=True)

    platform: Mapped[Platform] = mapped_column(
        Enum(Platform), default=Platform.google_play, nullable=False
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    account_type: Mapped[AccountType] = mapped_column(Enum(AccountType), nullable=False)

    company_id: Mapped[int | None] = mapped_column(
        ForeignKey("company.id", ondelete="RESTRICT"), index=True
    )
    """RESTRICT, а не SET NULL: удаление компании, на которую ссылается
    действующий аккаунт, — это потеря ответа на вопрос «кому юридически
    принадлежит аккаунт», ради которого написан §3."""

    owner_person_id: Mapped[int | None] = mapped_column(
        ForeignKey("person.id", ondelete="RESTRICT")
    )
    representative_person_id: Mapped[int | None] = mapped_column(
        ForeignKey("person.id", ondelete="RESTRICT")
    )
    technical_admin_person_id: Mapped[int | None] = mapped_column(
        ForeignKey("person.id", ondelete="SET NULL")
    )

    country: Mapped[str] = mapped_column(String(2), nullable=False, index=True)
    language: Mapped[str | None] = mapped_column(String(10))

    phone_id: Mapped[int | None] = mapped_column(ForeignKey("phone.id", ondelete="SET NULL"))
    payment_method_id: Mapped[int | None] = mapped_column(
        ForeignKey("payment_method.id", ondelete="SET NULL")
    )

    # Даты этапов (§12.1). Проставляются переходами статусов, а не руками:
    # дата, которую можно поставить любую, не отвечает на вопрос «когда»
    registration_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    account_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    status: Mapped[AccountStatus] = mapped_column(
        Enum(AccountStatus), default=AccountStatus.draft, nullable=False, index=True
    )
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    """По нему считается предупреждение «аккаунт ожидает действия более
    5 рабочих дней» (§7.2)."""

    external_account_id: Mapped[str | None] = mapped_column(String(64))
    """Идентификатор в Play Console. Заполняется вручную после регистрации —
    платформа в консоль не ходит (§39.4)."""

    credentials_vault_ref: Mapped[str | None] = mapped_column(String(200))
    """Ссылка на секреты во внешнем хранилище. Сами секреты в базе не
    хранятся ни в каком виде (§12.2, §4.4)."""

    description: Mapped[str | None] = mapped_column(Text)

    access: Mapped[DeveloperAccountAccess | None] = relationship(
        back_populates="account", uselist=False, cascade="all, delete-orphan"
    )
    environments: Mapped[list[WorkEnvironment]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )
    status_history: Mapped[list[AccountStatusHistory]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
        order_by="AccountStatusHistory.id",
    )

    __table_args__ = (
        # Один и тот же почтовый ящик — это один и тот же аккаунт Google.
        # Две карточки на него разошлись бы по статусам, и стало бы неясно,
        # какая из них описывает действительность
        UniqueConstraint("platform", "email", name="uq_account_platform_email"),
        Index("ix_account_status_country", "status", "country"),
        Index("ix_account_company_status", "company_id", "status"),
    )


class DeveloperAccountAccess(Base, TimestampMixin):
    """Метаданные доступа и 2FA (§12.2).

    Полей под пароль, TOTP seed и резервные коды нет. Это не упущение:
    §4.4 запрещает хранить их в обычной базе, а поле, которого нет,
    невозможно заполнить ни через API, ни импортом, ни по недосмотру.
    """

    __tablename__ = "developer_account_access"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("developer_account.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    account: Mapped[DeveloperAccount] = relationship(back_populates="access")

    two_factor_type: Mapped[TwoFactorType] = mapped_column(
        Enum(TwoFactorType), default=TwoFactorType.none, nullable=False
    )
    two_factor_enabled_at: Mapped[date | None] = mapped_column(Date)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """Когда в последний раз убедились, что доступ действительно есть.
    Проверка «мы же вчера заходили» через полгода не стоит ничего."""

    access_state: Mapped[AccessState] = mapped_column(
        Enum(AccessState), default=AccessState.unknown, nullable=False
    )
    secret_vault_ref: Mapped[str | None] = mapped_column(String(200))
    recovery_vault_ref: Mapped[str | None] = mapped_column(String(200))
    responsible_admin_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL")
    )
    note: Mapped[str | None] = mapped_column(Text)


class WorkEnvironment(Base, TimestampMixin):
    """Рабочее окружение оператора (§12.3).

    Фиксируется для аудита: кто и откуда работал с аккаунтом. Платформа не
    автоматизирует сокрытие реального оператора и обход географических
    ограничений (§12.3, §39.4) — эта таблица нужна, чтобы на вопрос «кто
    заходил» был честный ответ, а не чтобы этот ответ подделывать.
    """

    __tablename__ = "work_environment"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("developer_account.id", ondelete="CASCADE"), index=True, nullable=False
    )
    account: Mapped[DeveloperAccount] = relationship(back_populates="environments")

    device: Mapped[str | None] = mapped_column(String(200))
    operating_system: Mapped[str | None] = mapped_column(String(120))
    browser: Mapped[str | None] = mapped_column(String(120))
    usual_location: Mapped[str | None] = mapped_column(String(200))
    corporate_network: Mapped[str | None] = mapped_column(String(200))

    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    responsible_operator_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL")
    )
    change_reason: Mapped[str | None] = mapped_column(Text)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    """Прежнее окружение не удаляется, а помечается неактуальным: смена
    устройства — как раз то, что интересно аудиту."""


class AccountStatusHistory(Base):
    """История переходов статуса (§12.4, §18).

    Отдельно от общего Audit Log: журнал отвечает на вопрос «кто что делал»,
    а эта таблица — «сколько аккаунт пробыл в каждом статусе», и именно из неё
    считается среднее время рассмотрения §21.1. Собирать это из JSON-полей
    журнала можно, но каждый отчёт делал бы это заново и по-своему.
    """

    __tablename__ = "developer_account_status_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("developer_account.id", ondelete="CASCADE"), index=True, nullable=False
    )
    account: Mapped[DeveloperAccount] = relationship(back_populates="status_history")

    from_status: Mapped[AccountStatus | None] = mapped_column(Enum(AccountStatus))
    """Пусто только у самой первой записи — создания карточки."""
    to_status: Mapped[AccountStatus] = mapped_column(Enum(AccountStatus), nullable=False)

    reason: Mapped[str | None] = mapped_column(Text)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    correlation_id: Mapped[str | None] = mapped_column(String(36))
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    __table_args__ = (Index("ix_account_history_account_ts", "account_id", "ts"),)
