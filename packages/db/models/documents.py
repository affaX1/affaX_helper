"""Единое хранилище документов (ТЗ §19).

Документ загружается один раз и связывается с чем угодно: компанией,
человеком, верификацией, аккаунтом, оплатой, публикацией. Копия одного и того
же устава в четырёх карточках означала бы четыре разных хеша и четыре разных
срока действия — то есть невозможность ответить, какой именно файл ушёл в
Google.
"""

from __future__ import annotations

import enum
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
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

from packages.db.models.base import Base, JSONType, TimestampMixin


class DocumentType(str, enum.Enum):
    """§8.4 (компания) и §9.4 (человек)."""

    certificate_of_incorporation = "certificate_of_incorporation"
    registry_extract = "registry_extract"
    articles = "articles"
    proof_of_address = "proof_of_address"
    tax_document = "tax_document"
    duns_confirmation = "duns_confirmation"
    representative_authorization = "representative_authorization"

    passport = "passport"
    id_card = "id_card"
    driver_license = "driver_license"
    residence_permit = "residence_permit"

    payment_receipt = "payment_receipt"
    bank_statement = "bank_statement"
    screenshot = "screenshot"
    correspondence = "correspondence"
    other = "other"


IDENTITY_DOCUMENT_TYPES = frozenset(
    {
        DocumentType.passport,
        DocumentType.id_card,
        DocumentType.driver_license,
        DocumentType.residence_permit,
    }
)
"""Документы личности. По §5.3 их просмотр требует повторной аутентификации,
по §5.4a аудитору доступны только метаданные, по §19.3 срок хранения ограничен
основанием обработки. Набор нужен, чтобы эти правила проверялись в одном
месте, а не перечислением типов по всему коду."""


class DocumentStatus(str, enum.Enum):
    uploaded = "uploaded"
    checking = "checking"
    verified = "verified"
    rejected = "rejected"
    expired = "expired"
    superseded = "superseded"
    """Заменён новой версией. Старая версия остаётся: §19.2 запрещает
    перезапись оригинала."""


class ScanStatus(str, enum.Enum):
    """Антивирусная проверка перед сохранением (§19.3)."""

    pending = "pending"
    clean = "clean"
    infected = "infected"
    failed = "failed"
    """Проверить не удалось — файл недоступен для скачивания до выяснения.
    Отдельно от infected: «не проверен» и «заражён» требуют разных действий."""


class LinkedEntity(str, enum.Enum):
    """К чему привязан документ (§19.1)."""

    company = "company"
    person = "person"
    person_company_role = "person_company_role"
    developer_account = "developer_account"
    verification_case = "verification_case"
    payment = "payment"
    publishing_case = "publishing_case"


class AccessAction(str, enum.Enum):
    view_metadata = "view_metadata"
    view = "view"
    download = "download"
    link_issued = "link_issued"


class Document(Base, TimestampMixin):
    """Карточка документа. Сам файл — в версиях (§19.2)."""

    __tablename__ = "document"

    id: Mapped[int] = mapped_column(primary_key=True)

    type: Mapped[DocumentType] = mapped_column(Enum(DocumentType), nullable=False, index=True)
    title: Mapped[str | None] = mapped_column(String(300))

    issuing_country: Mapped[str | None] = mapped_column(String(2))
    number_masked: Mapped[str | None] = mapped_column(String(64))
    """Только маскированный номер (§9.4): «…4567». Полный номер паспорта в
    базе не хранится — для сверки с профилем Google достаточно последних
    цифр, а утечка полного номера невосполнима."""
    name_in_document: Mapped[str | None] = mapped_column(String(300))
    birth_date_in_document: Mapped[date | None] = mapped_column(Date)

    issued_at: Mapped[date | None] = mapped_column(Date)
    expires_at: Mapped[date | None] = mapped_column(Date, index=True)
    """По нему считается предупреждение «истекает документ» за 30 дней (§7.2)."""

    status: Mapped[DocumentStatus] = mapped_column(
        Enum(DocumentStatus), default=DocumentStatus.uploaded, nullable=False, index=True
    )
    check_note: Mapped[str | None] = mapped_column(Text)

    retention_until: Mapped[date | None] = mapped_column(Date)
    """До какой даты законно хранить (§19.3, §39.2). Пусто — пока действует
    основание обработки."""

    current_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("document_version.id", ondelete="SET NULL", use_alter=True)
    )
    uploaded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL")
    )

    versions: Mapped[list[DocumentVersion]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        foreign_keys="DocumentVersion.document_id",
        order_by="DocumentVersion.version",
    )
    links: Mapped[list[DocumentLink]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )

    @property
    def is_identity_document(self) -> bool:
        return self.type in IDENTITY_DOCUMENT_TYPES


class DocumentVersion(Base):
    """Конкретный файл. Замена создаёт новую версию (§19.2)."""

    __tablename__ = "document_version"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document: Mapped[Document] = relationship(
        back_populates="versions", foreign_keys=[document_id]
    )

    version: Mapped[int] = mapped_column(Integer, nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    """Хеш исходного файла (§8.4). Попадает в snapshot верификации §13.3 и
    отвечает на вопрос «тот ли самый файл был отправлен»."""

    mime_type: Mapped[str] = mapped_column(String(120), nullable=False)
    """Определяется по содержимому файла, а не по расширению (§19.3):
    переименованный в .pdf исполняемый файл расширению не противоречит."""
    declared_mime_type: Mapped[str | None] = mapped_column(String(120))
    """Что заявил браузер. Расхождение с фактическим — повод для отказа и
    само по себе интересное для журнала событие."""

    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    is_encrypted: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    """Шифрование на диске (§19.3). Флаг существует, чтобы отличить файлы,
    сохранённые до включения шифрования, а не чтобы его отключать."""

    scan_status: Mapped[ScanStatus] = mapped_column(
        Enum(ScanStatus), default=ScanStatus.pending, nullable=False
    )
    scan_note: Mapped[str | None] = mapped_column(String(300))

    uploaded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("document_id", "version", name="uq_document_version"),)


class DocumentLink(Base):
    """Связь документа с карточкой (§19.1).

    Полиморфная пара `entity_type` + `entity_id` вместо десятка внешних
    ключей: сущностей, к которым привязывается документ, семь и будет больше,
    а колонок под каждую — семь всегда пустых на восьмую заполненную.
    Цена решения — отсутствие ссылочной целостности на уровне базы;
    поэтому отвязка выполняется явно при удалении карточки.
    """

    __tablename__ = "document_link"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document: Mapped[Document] = relationship(back_populates="links")

    entity_type: Mapped[LinkedEntity] = mapped_column(Enum(LinkedEntity), nullable=False)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("document_id", "entity_type", "entity_id", name="uq_document_link"),
        Index("ix_document_link_entity", "entity_type", "entity_id"),
    )


class DocumentAccessLog(Base):
    """Журнал просмотра и скачивания (§19.3, §9.4).

    Отдельно от общего Audit Log: по §28.1 обращение к документу логируется в
    любом случае, а здесь ещё и хранится, какая именно версия была выдана.
    Общий журнал этого поля не имеет и не должен: он про действия, а не про
    файлы.
    """

    __tablename__ = "document_access_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("document_version.id", ondelete="SET NULL")
    )
    user_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))

    action: Mapped[AccessAction] = mapped_column(Enum(AccessAction), nullable=False)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(256))
    correlation_id: Mapped[str | None] = mapped_column(String(36))
    meta: Mapped[dict] = mapped_column(JSONType, default=dict)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    __table_args__ = (Index("ix_document_access_doc_ts", "document_id", "ts"),)
