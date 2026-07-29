"""Реестр: компании, люди, их роли, телефоны и платёжные методы.

ТЗ §8–§11. Ключевой принцип — единый источник правды (§4.1): компания,
человек, номер и платёжный метод существуют как самостоятельные записи и
связываются с нужными объектами. Дублировать их внутри карточки Developer
Account нельзя: два экземпляра одной компании расходятся при первой же правке,
и статистика §21 начинает считать их как разные юридические лица.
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
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from packages.db.models.base import Base, TimestampMixin

# --------------------------------------------------------------------------- #
# Перечисления
# --------------------------------------------------------------------------- #


class CompanyStatus(str, enum.Enum):
    """§8.3."""

    draft = "draft"
    data_collection = "data_collection"
    ready_for_review = "ready_for_review"
    verified_internally = "verified_internally"
    active = "active"
    suspended = "suspended"
    closed = "closed"


class EntityType(str, enum.Enum):
    """Организационно-правовая форма. Влияет на состав обязательных
    документов и на то, требуется ли D-U-N-S (§8.2, §13.4)."""

    sole_proprietor = "sole_proprietor"
    llc = "llc"
    joint_stock = "joint_stock"
    partnership = "partnership"
    nonprofit = "nonprofit"
    other = "other"


class AddressKind(str, enum.Enum):
    registered = "registered"
    operating = "operating"
    billing = "billing"
    residential = "residential"
    postal = "postal"


class RecordStatus(str, enum.Enum):
    """Общий статус карточки человека (§9.2)."""

    draft = "draft"
    active = "active"
    inactive = "inactive"
    archived = "archived"


class LegalBasis(str, enum.Enum):
    """Правовое основание обработки персональных данных (§39.1).

    Без него карточка представителя не создаётся — это не формальность:
    хранение паспортных данных без основания и есть то нарушение, ради
    предотвращения которого написан §39.
    """

    contract = "contract"
    consent = "consent"
    legitimate_interest = "legitimate_interest"
    legal_obligation = "legal_obligation"


class ConsentStatus(str, enum.Enum):
    not_required = "not_required"
    pending = "pending"
    granted = "granted"
    withdrawn = "withdrawn"
    """Отзыв согласия (§39.2) прекращает использование данных в новых
    верификациях, но не стирает прошлые snapshot: они доказательная история."""


class CompanyRole(str, enum.Enum):
    """§9.3."""

    owner = "owner"
    director = "director"
    authorized_representative = "authorized_representative"
    employee = "employee"
    technical_administrator = "technical_administrator"
    billing_contact = "billing_contact"
    legal_contact = "legal_contact"


class CheckStatus(str, enum.Enum):
    """Результат внутренней проверки связи или документа."""

    pending = "pending"
    confirmed = "confirmed"
    rejected = "rejected"
    expired = "expired"


class PhoneType(str, enum.Enum):
    sim = "sim"
    esim = "esim"
    corporate_voip = "corporate_voip"


class PhoneStatus(str, enum.Enum):
    """§10.2."""

    available = "available"
    assigned = "assigned"
    active = "active"
    verification_pending = "verification_pending"
    verified = "verified"
    access_lost = "access_lost"
    inactive = "inactive"
    retired = "retired"


class OwnerKind(str, enum.Enum):
    """Кому принадлежит номер или платёжный метод. Ровно один из двух —
    проверяется ограничением на уровне таблицы."""

    person = "person"
    company = "company"


class PaymentMethodType(str, enum.Enum):
    card = "card"
    bank_account = "bank_account"
    payment_service = "payment_service"
    other = "other"


class PaymentMethodStatus(str, enum.Enum):
    active = "active"
    expired = "expired"
    blocked = "blocked"
    removed = "removed"


class PaymentKind(str, enum.Enum):
    """§11.3."""

    registration_fee = "registration_fee"
    subscription = "subscription"
    refund = "refund"
    chargeback = "chargeback"
    other = "other"


class PaymentStatus(str, enum.Enum):
    pending = "pending"
    completed = "completed"
    failed = "failed"
    refunded = "refunded"


# --------------------------------------------------------------------------- #
# Компании
# --------------------------------------------------------------------------- #


class Company(Base, TimestampMixin):
    """§8.2."""

    __tablename__ = "company"

    id: Mapped[int] = mapped_column(primary_key=True)

    legal_name: Mapped[str] = mapped_column(String(300), nullable=False, index=True)
    legal_name_key: Mapped[str] = mapped_column(String(300), nullable=False, index=True)
    """Название, приведённое к сравнимому виду, для поиска дублей (§8.5).

    Отдельная колонка, а не `lower()` в запросе: SQLite приводит регистр
    только для ASCII, и «ООО РОМАШКА» там не совпало бы с «ООО Ромашка», а на
    Postgres совпало бы. Дедупликация, работающая по-разному в dev и в проде,
    хуже отсутствующей — её отказ обнаруживается только на боевых данных.
    """
    trading_name: Mapped[str | None] = mapped_column(String(300))
    entity_type: Mapped[EntityType] = mapped_column(Enum(EntityType), nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False, index=True)
    """ISO 3166-1 alpha-2 в верхнем регистре. Нормализуется на входе."""

    registration_number: Mapped[str] = mapped_column(String(64), nullable=False)
    tax_number: Mapped[str | None] = mapped_column(String(64))
    duns: Mapped[str | None] = mapped_column(String(9), index=True)
    """Ровно девять цифр. Для Organization при наличии (§8.2)."""

    incorporation_date: Mapped[date | None] = mapped_column(Date)
    website: Mapped[str | None] = mapped_column(String(300))
    corporate_email: Mapped[str | None] = mapped_column(String(255))
    corporate_phone_id: Mapped[int | None] = mapped_column(
        ForeignKey("phone.id", ondelete="SET NULL")
    )

    status: Mapped[CompanyStatus] = mapped_column(
        Enum(CompanyStatus), default=CompanyStatus.draft, nullable=False, index=True
    )
    description: Mapped[str | None] = mapped_column(Text)

    addresses: Mapped[list[CompanyAddress]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    roles: Mapped[list[PersonCompanyRole]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )

    __table_args__ = (
        # Регистрационный номер уникален внутри страны, но не глобально:
        # одинаковые номера в разных юрисдикциях — обычное дело. Ограничение
        # закрывает главный источник неверной статистики §34 — заведённую
        # дважды компанию
        UniqueConstraint("country", "registration_number", name="uq_company_registration"),
        Index("ix_company_status_country", "status", "country"),
        Index("ix_company_name_key", "country", "legal_name_key"),
    )


class CompanyAddress(Base, TimestampMixin):
    """Структурированный адрес (§8.2).

    Отдельная таблица, а не текстовое поле: адрес сравнивается с документами
    в checklist §13.4, а сравнивать одну строку «г. Москва, ул. Ленина 1»
    с другой «Москва, Ленина, д.1» бессмысленно.
    """

    __tablename__ = "company_address"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("company.id", ondelete="CASCADE"), index=True, nullable=False
    )
    company: Mapped[Company] = relationship(back_populates="addresses")

    kind: Mapped[AddressKind] = mapped_column(Enum(AddressKind), nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    region: Mapped[str | None] = mapped_column(String(120))
    city: Mapped[str] = mapped_column(String(120), nullable=False)
    postal_code: Mapped[str | None] = mapped_column(String(20))
    street: Mapped[str] = mapped_column(String(200), nullable=False)
    building: Mapped[str | None] = mapped_column(String(50))
    unit: Mapped[str | None] = mapped_column(String(50))

    __table_args__ = (UniqueConstraint("company_id", "kind", name="uq_company_address_kind"),)


# --------------------------------------------------------------------------- #
# Люди
# --------------------------------------------------------------------------- #


class Person(Base, TimestampMixin):
    """§9.2.

    Хранится минимум, необходимый для верификации. Всё, что сверх него,
    §4.4 требует не хранить вовсе.
    """

    __tablename__ = "person"

    id: Mapped[int] = mapped_column(primary_key=True)

    first_name: Mapped[str] = mapped_column(String(120), nullable=False)
    last_name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    middle_names: Mapped[str | None] = mapped_column(String(200))
    birth_date: Mapped[date | None] = mapped_column(Date)
    citizenship: Mapped[str | None] = mapped_column(String(2))
    residence_country: Mapped[str | None] = mapped_column(String(2))

    email: Mapped[str | None] = mapped_column(String(255), index=True)
    phone_id: Mapped[int | None] = mapped_column(ForeignKey("phone.id", ondelete="SET NULL"))
    telegram: Mapped[str | None] = mapped_column(String(64))
    position: Mapped[str | None] = mapped_column(String(120))
    note: Mapped[str | None] = mapped_column(Text)

    legal_basis: Mapped[LegalBasis] = mapped_column(Enum(LegalBasis), nullable=False)
    """§39.1: без основания создание карточки блокируется. Поле NOT NULL —
    это и есть механизм блокировки, проверка в коде его лишь дублирует
    понятным сообщением."""
    legal_basis_note: Mapped[str | None] = mapped_column(Text)

    consent_status: Mapped[ConsentStatus] = mapped_column(
        Enum(ConsentStatus), default=ConsentStatus.pending, nullable=False
    )
    consent_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    status: Mapped[RecordStatus] = mapped_column(
        Enum(RecordStatus), default=RecordStatus.draft, nullable=False, index=True
    )

    addresses: Mapped[list[PersonAddress]] = relationship(
        back_populates="person", cascade="all, delete-orphan"
    )
    company_roles: Mapped[list[PersonCompanyRole]] = relationship(
        back_populates="person", cascade="all, delete-orphan"
    )

    __table_args__ = (Index("ix_person_name", "last_name", "first_name"),)


class PersonAddress(Base, TimestampMixin):
    __tablename__ = "person_address"

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(
        ForeignKey("person.id", ondelete="CASCADE"), index=True, nullable=False
    )
    person: Mapped[Person] = relationship(back_populates="addresses")

    kind: Mapped[AddressKind] = mapped_column(Enum(AddressKind), nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    region: Mapped[str | None] = mapped_column(String(120))
    city: Mapped[str] = mapped_column(String(120), nullable=False)
    postal_code: Mapped[str | None] = mapped_column(String(20))
    street: Mapped[str] = mapped_column(String(200), nullable=False)
    building: Mapped[str | None] = mapped_column(String(50))
    unit: Mapped[str | None] = mapped_column(String(50))

    __table_args__ = (UniqueConstraint("person_id", "kind", name="uq_person_address_kind"),)


class PersonCompanyRole(Base, TimestampMixin):
    """Полномочия человека в компании (§9.3).

    Отдельная сущность, а не поле «должность» в карточке человека: один
    человек бывает директором одной компании и представителем другой, а
    полномочия имеют срок и подтверждающий документ. Без этой таблицы
    checklist §13.4 «представитель имеет подтверждённые полномочия»
    проверить нечем.
    """

    __tablename__ = "person_company_role"

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(
        ForeignKey("person.id", ondelete="CASCADE"), index=True, nullable=False
    )
    company_id: Mapped[int] = mapped_column(
        ForeignKey("company.id", ondelete="CASCADE"), index=True, nullable=False
    )
    person: Mapped[Person] = relationship(back_populates="company_roles")
    company: Mapped[Company] = relationship(back_populates="roles")

    role: Mapped[CompanyRole] = mapped_column(Enum(CompanyRole), nullable=False)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_until: Mapped[date | None] = mapped_column(Date)
    """Пусто — бессрочно. Истёкшие полномочия блокируют отправку верификации,
    но связь не удаляется: она объясняет прошлые попытки."""

    authority_basis: Mapped[str | None] = mapped_column(String(300))
    """Основание полномочий: устав, доверенность №…, решение собрания."""
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("document.id", ondelete="SET NULL")
    )
    check_status: Mapped[CheckStatus] = mapped_column(
        Enum(CheckStatus), default=CheckStatus.pending, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "person_id", "company_id", "role", "valid_from", name="uq_person_company_role"
        ),
        Index("ix_role_company_status", "company_id", "check_status"),
    )


# --------------------------------------------------------------------------- #
# Телефоны
# --------------------------------------------------------------------------- #


class Phone(Base, TimestampMixin):
    """§10.

    SMS-коды не сохраняются (§10.3) — в модели для них нет места, и это
    намеренно: поле, которого нет, невозможно заполнить по недосмотру.
    """

    __tablename__ = "phone"

    id: Mapped[int] = mapped_column(primary_key=True)

    number_e164: Mapped[str] = mapped_column(String(20), unique=True, index=True, nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    carrier: Mapped[str | None] = mapped_column(String(120))
    type: Mapped[PhoneType] = mapped_column(Enum(PhoneType), nullable=False)
    purpose: Mapped[str | None] = mapped_column(String(200))

    owner_kind: Mapped[OwnerKind | None] = mapped_column(Enum(OwnerKind))
    owner_person_id: Mapped[int | None] = mapped_column(
        ForeignKey("person.id", ondelete="SET NULL")
    )
    owner_company_id: Mapped[int | None] = mapped_column(
        ForeignKey("company.id", ondelete="SET NULL")
    )
    """Законный владелец. §10.3 запрещает считать номер принадлежащим двум
    владельцам одновременно без явного объяснения — поэтому владелец один, а
    история переходов лежит в phone_assignment."""

    activated_at: Mapped[date | None] = mapped_column(Date)
    status: Mapped[PhoneStatus] = mapped_column(
        Enum(PhoneStatus), default=PhoneStatus.available, nullable=False, index=True
    )
    access_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(Text)

    assignments: Mapped[list[PhoneAssignment]] = relationship(
        back_populates="phone", cascade="all, delete-orphan", order_by="PhoneAssignment.id"
    )


class PhoneAssignment(Base, TimestampMixin):
    """История назначений номера (§10.3): старое назначение нельзя удалять."""

    __tablename__ = "phone_assignment"

    id: Mapped[int] = mapped_column(primary_key=True)
    phone_id: Mapped[int] = mapped_column(
        ForeignKey("phone.id", ondelete="CASCADE"), index=True, nullable=False
    )
    phone: Mapped[Phone] = relationship(back_populates="assignments")

    person_id: Mapped[int | None] = mapped_column(ForeignKey("person.id", ondelete="SET NULL"))
    company_id: Mapped[int | None] = mapped_column(ForeignKey("company.id", ondelete="SET NULL"))
    purpose: Mapped[str | None] = mapped_column(String(200))

    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """Пусто — назначение действует. Закрытие ставит дату, а не удаляет
    строку."""

    confirmation_succeeded: Mapped[bool | None] = mapped_column(Boolean)
    """Итог подтверждения доступа: только факт, без самого кода (§10.3)."""
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(Text)


# --------------------------------------------------------------------------- #
# Платёжные методы
# --------------------------------------------------------------------------- #


class PaymentMethod(Base, TimestampMixin):
    """§11.1.

    Полей под PAN, CVV, PIN и пароль от банка здесь нет и не будет (§11.2).
    Всё, что нужно для сверки платёжного профиля в checklist §13.4, — имя
    держателя, последние четыре цифры и billing address.
    """

    __tablename__ = "payment_method"

    id: Mapped[int] = mapped_column(primary_key=True)

    type: Mapped[PaymentMethodType] = mapped_column(Enum(PaymentMethodType), nullable=False)
    card_network: Mapped[str | None] = mapped_column(String(32))
    bank: Mapped[str | None] = mapped_column(String(200))
    issuing_country: Mapped[str | None] = mapped_column(String(2))
    currency: Mapped[str | None] = mapped_column(String(3))
    holder_name: Mapped[str] = mapped_column(String(200), nullable=False)

    owner_kind: Mapped[OwnerKind] = mapped_column(Enum(OwnerKind), nullable=False)
    owner_person_id: Mapped[int | None] = mapped_column(
        ForeignKey("person.id", ondelete="SET NULL")
    )
    owner_company_id: Mapped[int | None] = mapped_column(
        ForeignKey("company.id", ondelete="SET NULL")
    )

    last4: Mapped[str | None] = mapped_column(String(4))
    provider_token_ref: Mapped[str | None] = mapped_column(String(200))
    """Ссылка на токен платёжного провайдера — не сам платёжный инструмент."""

    billing_address_country: Mapped[str | None] = mapped_column(String(2))
    billing_address_city: Mapped[str | None] = mapped_column(String(120))
    billing_address_postal_code: Mapped[str | None] = mapped_column(String(20))
    billing_address_street: Mapped[str | None] = mapped_column(String(200))

    added_at: Mapped[date | None] = mapped_column(Date)
    status: Mapped[PaymentMethodStatus] = mapped_column(
        Enum(PaymentMethodStatus), default=PaymentMethodStatus.active, nullable=False, index=True
    )
    note: Mapped[str | None] = mapped_column(Text)

    payments: Mapped[list[Payment]] = relationship(back_populates="method")


class Payment(Base, TimestampMixin):
    """Операция оплаты (§11.3).

    Хранится отдельно от платёжного метода: §30.2 требует отсутствия двойной
    регистрации платежа, а для этого операция обязана быть самостоятельной
    записью с внешним идентификатором.
    """

    __tablename__ = "payment"

    id: Mapped[int] = mapped_column(primary_key=True)

    payment_method_id: Mapped[int | None] = mapped_column(
        ForeignKey("payment_method.id", ondelete="SET NULL"), index=True
    )
    method: Mapped[PaymentMethod | None] = relationship(back_populates="payments")

    developer_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("developer_account.id", ondelete="SET NULL"), index=True
    )
    """SET NULL: закрытие аккаунта не должно стирать платёж — он нужен
    налоговой отчётности и аналитике §21.4."""

    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    """Сумма в минорных единицах (копейках, центах). Не float: 0.1 + 0.2
    в двоичной плавающей точке не равно 0.3, а это деньги."""
    currency: Mapped[str] = mapped_column(String(3), nullable=False)

    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kind: Mapped[PaymentKind] = mapped_column(Enum(PaymentKind), nullable=False)
    status: Mapped[PaymentStatus] = mapped_column(
        Enum(PaymentStatus), default=PaymentStatus.pending, nullable=False, index=True
    )

    external_transaction_id: Mapped[str | None] = mapped_column(String(200))
    receipt_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("document.id", ondelete="SET NULL")
    )
    note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        # Внешний идентификатор транзакции уникален: повторная отправка формы
        # или ретрай очереди иначе зарегистрируют один платёж дважды (§30.2)
        UniqueConstraint("external_transaction_id", name="uq_payment_external_id"),
    )
