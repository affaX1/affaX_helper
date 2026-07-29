"""Applications, версии, ключи подписи и проверки сборки (ТЗ §14–§16).

Application — продукт, Build — конкретная сборка (§4.6). Существующий
`Project` остаётся: он описывает исходники и настройки сборки, а Application
добавляет над ним всё, чего требует публикация — декларации, листинг,
владельца, привязку к Developer Account. Ломать `Project` нельзя, на нём
работает действующий конвейер.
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


class ApplicationStatus(str, enum.Enum):
    """§14.2."""

    idea = "idea"
    requirements = "requirements"
    development = "development"
    qa = "qa"
    store_assets = "store_assets"
    compliance_review = "compliance_review"
    ready_for_build = "ready_for_build"
    ready_for_publish = "ready_for_publish"
    in_review = "in_review"
    published = "published"
    rejected = "rejected"
    suspended = "suspended"
    archived = "archived"


class DataSafetyStatus(str, enum.Enum):
    """Состояние декларации Data Safety (§14.1). Без неё публикация
    невозможна — Google не принимает приложение без заполненной формы."""

    not_started = "not_started"
    draft = "draft"
    completed = "completed"
    needs_update = "needs_update"


class TargetAudience(str, enum.Enum):
    children = "children"
    teens = "teens"
    adults = "adults"
    mixed = "mixed"
    """Приложение для смешанной аудитории попадает под Families Policy —
    это отдельный набор требований (§14.4)."""


class QaStatus(str, enum.Enum):
    not_tested = "not_tested"
    in_progress = "in_progress"
    passed = "passed"
    failed = "failed"


class DeclarationKind(str, enum.Enum):
    """§14.4."""

    app_access = "app_access"
    ads = "ads"
    content_rating = "content_rating"
    target_audience = "target_audience"
    data_safety = "data_safety"
    news = "news"
    health = "health"
    finance = "finance"
    families_policy = "families_policy"
    permissions = "permissions"
    account_deletion = "account_deletion"
    testing_requirements = "testing_requirements"


class DeclarationState(str, enum.Enum):
    not_applicable = "not_applicable"
    pending = "pending"
    completed = "completed"


class StoreAssetKind(str, enum.Enum):
    """§14.3."""

    icon = "icon"
    feature_graphic = "feature_graphic"
    phone_screenshot = "phone_screenshot"
    tablet_screenshot = "tablet_screenshot"
    tv_banner = "tv_banner"
    promo_video = "promo_video"


class SigningKeySource(str, enum.Enum):
    generated = "generated"
    imported = "imported"


class SigningKeyStatus(str, enum.Enum):
    active = "active"
    rotated = "rotated"
    """Заменён другим ключом. Не удалён: §16.2 запрещает удаление, пока
    существуют связанные публикации."""
    compromised = "compromised"
    lost = "lost"
    """Потеря upload-ключа означает невозможность обновлять приложение
    навсегда — единственная невосстановимая ошибка во всей цепочке."""


class BuildCheckStatus(str, enum.Enum):
    passed = "passed"
    failed = "failed"
    skipped = "skipped"
    """Проверку невозможно выполнить в этом окружении (например, установку
    на устройство без подключённого устройства). Отдельно от `passed`:
    пропущенная проверка ничего не подтверждает."""


class Application(Base, TimestampMixin):
    """§14.1."""

    __tablename__ = "application"

    id: Mapped[int] = mapped_column(primary_key=True)

    internal_name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    store_title: Mapped[str | None] = mapped_column(String(50))
    """Лимит Google Play — 30 символов; 50 оставлено на локализации, где
    лимит считается иначе."""

    project_key: Mapped[str | None] = mapped_column(String(64), index=True)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("project.id", ondelete="SET NULL"), index=True
    )
    """Связь с существующим Flutter-проектом. SET NULL: удаление проекта не
    должно стирать историю публикаций приложения."""

    package_name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)

    category: Mapped[str | None] = mapped_column(String(64))
    subcategory: Mapped[str | None] = mapped_column(String(64))
    target_audience: Mapped[TargetAudience | None] = mapped_column(Enum(TargetAudience))
    content_rating: Mapped[str | None] = mapped_column(String(32))

    has_ads: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    has_in_app_purchases: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    has_user_accounts: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    collects_personal_data: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    privacy_policy_url: Mapped[str | None] = mapped_column(String(300))
    terms_url: Mapped[str | None] = mapped_column(String(300))
    data_safety_status: Mapped[DataSafetyStatus] = mapped_column(
        Enum(DataSafetyStatus), default=DataSafetyStatus.not_started, nullable=False
    )

    developer_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("developer_account.id", ondelete="RESTRICT"), index=True
    )
    company_id: Mapped[int | None] = mapped_column(
        ForeignKey("company.id", ondelete="RESTRICT"), index=True
    )
    responsible_developer_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), index=True
    )
    """По этому полю разработчик видит «свои проекты» (§5.4a)."""

    current_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("application_version.id", ondelete="SET NULL", use_alter=True)
    )
    status: Mapped[ApplicationStatus] = mapped_column(
        Enum(ApplicationStatus), default=ApplicationStatus.idea, nullable=False, index=True
    )

    versions: Mapped[list[ApplicationVersion]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
        foreign_keys="ApplicationVersion.application_id",
        order_by="ApplicationVersion.version_code",
    )
    localizations: Mapped[list[ApplicationLocalization]] = relationship(
        back_populates="application", cascade="all, delete-orphan"
    )
    declarations: Mapped[list[ApplicationDeclaration]] = relationship(
        back_populates="application", cascade="all, delete-orphan"
    )
    assets: Mapped[list[ApplicationStoreAsset]] = relationship(
        back_populates="application", cascade="all, delete-orphan"
    )

    __table_args__ = (
        # Package name в Google Play уникален глобально и навсегда: занятый
        # однажды, он не освобождается даже после удаления приложения
        UniqueConstraint("package_name", name="uq_application_package"),
        Index("ix_application_account_status", "developer_account_id", "status"),
    )


class ApplicationVersion(Base, TimestampMixin):
    """§15.1."""

    __tablename__ = "application_version"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(
        ForeignKey("application.id", ondelete="CASCADE"), index=True, nullable=False
    )
    application: Mapped[Application] = relationship(
        back_populates="versions", foreign_keys=[application_id]
    )

    version_name: Mapped[str] = mapped_column(String(32), nullable=False)
    version_code: Mapped[int] = mapped_column(Integer, nullable=False)
    changelog: Mapped[str | None] = mapped_column(Text)

    source_artifact_id: Mapped[int | None] = mapped_column(
        ForeignKey("artifact.id", ondelete="SET NULL")
    )
    commit_hash: Mapped[str | None] = mapped_column(String(40))

    flutter_version: Mapped[str | None] = mapped_column(String(32))
    dart_version: Mapped[str | None] = mapped_column(String(32))
    agp_version: Mapped[str | None] = mapped_column(String(32))
    target_sdk: Mapped[int | None] = mapped_column(Integer)
    min_sdk: Mapped[int | None] = mapped_column(Integer)
    permissions: Mapped[list] = mapped_column(JSONType, default=list)

    qa_status: Mapped[QaStatus] = mapped_column(
        Enum(QaStatus), default=QaStatus.not_tested, nullable=False
    )

    __table_args__ = (
        # versionCode уникален внутри приложения: повторный номер Google Play
        # не принимает, и поймать это до сборки дешевле, чем после
        UniqueConstraint("application_id", "version_code", name="uq_version_code"),
        Index("ix_version_app_name", "application_id", "version_name"),
    )


class ApplicationLocalization(Base, TimestampMixin):
    """Store Listing на конкретном языке (§14.3)."""

    __tablename__ = "application_localization"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(
        ForeignKey("application.id", ondelete="CASCADE"), index=True, nullable=False
    )
    application: Mapped[Application] = relationship(back_populates="localizations")

    locale: Mapped[str] = mapped_column(String(10), nullable=False)
    title: Mapped[str] = mapped_column(String(30), nullable=False)
    short_description: Mapped[str] = mapped_column(String(80), nullable=False)
    full_description: Mapped[str] = mapped_column(String(4000), nullable=False)
    """Лимиты Google Play зашиты в длину колонок: невалидное значение не
    должно доезжать до Play и возвращаться оттуда отказом."""
    release_notes: Mapped[str | None] = mapped_column(String(500))
    privacy_policy_url: Mapped[str | None] = mapped_column(String(300))

    __table_args__ = (UniqueConstraint("application_id", "locale", name="uq_localization_locale"),)


class ApplicationDeclaration(Base, TimestampMixin):
    """Декларация из §14.4.

    Хранится строкой на каждый вид: «не заполнено» и «не применимо» —
    разные состояния, и pre-publish checklist §17.5 обязан их различать.
    """

    __tablename__ = "application_declaration"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(
        ForeignKey("application.id", ondelete="CASCADE"), index=True, nullable=False
    )
    application: Mapped[Application] = relationship(back_populates="declarations")

    kind: Mapped[DeclarationKind] = mapped_column(Enum(DeclarationKind), nullable=False)
    state: Mapped[DeclarationState] = mapped_column(
        Enum(DeclarationState), default=DeclarationState.pending, nullable=False
    )
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    note: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL")
    )

    __table_args__ = (UniqueConstraint("application_id", "kind", name="uq_declaration_kind"),)


class ApplicationStoreAsset(Base, TimestampMixin):
    """Графика листинга (§14.3)."""

    __tablename__ = "application_store_asset"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(
        ForeignKey("application.id", ondelete="CASCADE"), index=True, nullable=False
    )
    application: Mapped[Application] = relationship(back_populates="assets")

    kind: Mapped[StoreAssetKind] = mapped_column(Enum(StoreAssetKind), nullable=False)
    locale: Mapped[str | None] = mapped_column(String(10))
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifact.id", ondelete="SET NULL"))
    url: Mapped[str | None] = mapped_column(String(400))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(Text)


class SigningKey(Base, TimestampMixin):
    """Реестр ключей подписи (§16.1).

    Отдельно от существующей таблицы `keystore`: та хранит один ключ на
    проект и обслуживает действующий конвейер сборки. §16.2 требует историю
    ключей на один package name — то есть несколько записей там, где у
    `keystore` ровно одна. Ломать работающую сборку ради этого нельзя,
    поэтому реестр надстроен сверху и ссылается на `keystore`.
    """

    __tablename__ = "signing_key"

    id: Mapped[int] = mapped_column(primary_key=True)

    package_name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    application_id: Mapped[int | None] = mapped_column(
        ForeignKey("application.id", ondelete="SET NULL"), index=True
    )
    keystore_id: Mapped[int | None] = mapped_column(
        ForeignKey("keystore.id", ondelete="SET NULL"), index=True
    )
    company_id: Mapped[int | None] = mapped_column(ForeignKey("company.id", ondelete="SET NULL"))

    alias: Mapped[str] = mapped_column(String(64), nullable=False)
    created_on: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    sha1_fingerprint: Mapped[str | None] = mapped_column(String(64), index=True)
    sha256_fingerprint: Mapped[str | None] = mapped_column(String(128), index=True)
    """Отпечаток попадает в Firebase, Google Sign-In и App Links, а ещё
    именно по нему проверяется, что AAB подписан тем же ключом, что и
    предыдущая опубликованная версия (§7.2, §15.5)."""

    source: Mapped[SigningKeySource] = mapped_column(Enum(SigningKeySource), nullable=False)
    status: Mapped[SigningKeyStatus] = mapped_column(
        Enum(SigningKeyStatus), default=SigningKeyStatus.active, nullable=False, index=True
    )
    vault_ref: Mapped[str | None] = mapped_column(String(200))
    replaced_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("signing_key.id", ondelete="SET NULL")
    )
    note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_signing_key_package_status", "package_name", "status"),)


class BuildCheck(Base):
    """Проверка после сборки (§15.5).

    Двенадцать проверок из списка. Хранятся результаты, а не пересчёт:
    вопрос «что показала проверка этой сборки» не имеет смысла задавать
    сегодняшнему коду — артефакт мог быть удалён по retention.
    """

    __tablename__ = "build_check"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("job.id", ondelete="CASCADE"), index=True, nullable=False
    )

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[BuildCheckStatus] = mapped_column(Enum(BuildCheckStatus), nullable=False)
    expected: Mapped[str | None] = mapped_column(String(200))
    actual: Mapped[str | None] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text, nullable=False)
    ran_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_build_check_job_code", "job_id", "code"),)


class Expense(Base, TimestampMixin):
    """Затраты (§20).

    Лежит здесь, а не в отдельном модуле: расход всегда привязан к чему-то
    из этой цепочки — компании, аккаунту или приложению.
    """

    __tablename__ = "expense"

    id: Mapped[int] = mapped_column(primary_key=True)

    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """В минорных единицах, как и `payment.amount_minor`: деньги не хранятся
    в плавающей точке."""
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    spent_on: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    company_id: Mapped[int | None] = mapped_column(
        ForeignKey("company.id", ondelete="SET NULL"), index=True
    )
    developer_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("developer_account.id", ondelete="SET NULL"), index=True
    )
    application_id: Mapped[int | None] = mapped_column(
        ForeignKey("application.id", ondelete="SET NULL"), index=True
    )

    vendor: Mapped[str | None] = mapped_column(String(200))
    payment_method_id: Mapped[int | None] = mapped_column(
        ForeignKey("payment_method.id", ondelete="SET NULL")
    )
    receipt_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("document.id", ondelete="SET NULL")
    )
    note: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL")
    )
