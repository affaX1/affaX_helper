"""Publishing Cases: отправка версии в Google Play (ТЗ §17).

Publishing Case — конкретная отправка конкретной версии в конкретный
Developer Account на определённый track (§17.1). Не «состояние приложения в
магазине»: одна версия уходит в internal testing, потом та же — в production,
и это две разные отправки с разными результатами.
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
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from packages.db.models.base import Base, JSONType, TimestampMixin


class Track(str, enum.Enum):
    """§17.3."""

    internal_testing = "internal_testing"
    closed_testing = "closed_testing"
    open_testing = "open_testing"
    production = "production"


class PublishingStatus(str, enum.Enum):
    """§17.4. Четырнадцать состояний."""

    draft = "draft"
    assets_pending = "assets_pending"
    declarations_pending = "declarations_pending"
    compliance_check = "compliance_check"
    ready = "ready"
    uploading = "uploading"
    submitted = "submitted"
    in_review = "in_review"
    changes_requested = "changes_requested"
    rejected = "rejected"
    approved = "approved"
    published = "published"
    halted = "halted"
    removed = "removed"


class PublishingOutcome(str, enum.Enum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    changes_requested = "changes_requested"
    withdrawn = "withdrawn"


class PolicyCategory(str, enum.Enum):
    """Категория нарушения политики Google. Нужна для §21.3 «количество
    policy issues» и для понимания, повторяется ли одна и та же проблема."""

    permissions = "permissions"
    data_safety = "data_safety"
    privacy_policy = "privacy_policy"
    deceptive_behavior = "deceptive_behavior"
    intellectual_property = "intellectual_property"
    restricted_content = "restricted_content"
    families = "families"
    monetization = "monetization"
    device_and_network_abuse = "device_and_network_abuse"
    spam_and_metadata = "spam_and_metadata"
    other = "other"


class PolicyIssueStatus(str, enum.Enum):
    open = "open"
    fixed = "fixed"
    disputed = "disputed"
    accepted = "accepted"
    """Согласились с претензией и отказались от спорной функции."""


class PublishingCase(Base, TimestampMixin):
    """§17.2."""

    __tablename__ = "publishing_case"

    id: Mapped[int] = mapped_column(primary_key=True)

    developer_account_id: Mapped[int] = mapped_column(
        ForeignKey("developer_account.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    application_id: Mapped[int] = mapped_column(
        ForeignKey("application.id", ondelete="CASCADE"), index=True, nullable=False
    )
    application_version_id: Mapped[int] = mapped_column(
        ForeignKey("application_version.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    """RESTRICT: удалить версию, которая уже уходила в Google, нельзя —
    вместе с ней исчез бы ответ на вопрос, что именно было опубликовано."""

    build_artifact_id: Mapped[int | None] = mapped_column(
        ForeignKey("artifact.id", ondelete="SET NULL")
    )
    signing_key_id: Mapped[int | None] = mapped_column(
        ForeignKey("signing_key.id", ondelete="SET NULL")
    )

    track: Mapped[Track] = mapped_column(Enum(Track), nullable=False, index=True)
    countries: Mapped[list] = mapped_column(JSONType, default=list)
    staged_rollout_percent: Mapped[int | None] = mapped_column(Integer)

    prepared_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    responsible_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), index=True
    )
    """По этому полю оператору разрешена отправка «ограничено ролью
    ответственный» (§5.4a)."""

    status: Mapped[PublishingStatus] = mapped_column(
        Enum(PublishingStatus), default=PublishingStatus.draft, nullable=False, index=True
    )
    outcome: Mapped[PublishingOutcome] = mapped_column(
        Enum(PublishingOutcome), default=PublishingOutcome.pending, nullable=False, index=True
    )

    google_message: Mapped[str | None] = mapped_column(Text)
    policy_category: Mapped[PolicyCategory | None] = mapped_column(Enum(PolicyCategory))
    console_url: Mapped[str | None] = mapped_column(String(400))
    comment: Mapped[str | None] = mapped_column(Text)

    checklist_snapshot: Mapped[dict] = mapped_column(JSONType, default=dict)
    """Результат pre-publish checklist на момент отправки (§17.5). Тот же
    принцип, что и у snapshot верификации: вопрос «что показывал checklist
    тогда», а не «что он показывает сейчас»."""

    checks: Mapped[list[PublishingCheck]] = relationship(
        back_populates="case", cascade="all, delete-orphan", order_by="PublishingCheck.id"
    )
    events: Mapped[list[PublishingEvent]] = relationship(
        back_populates="case", cascade="all, delete-orphan", order_by="PublishingEvent.id"
    )
    policy_issues: Mapped[list[PolicyIssue]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )

    __table_args__ = (
        # Одна и та же версия на один и тот же track в один и тот же аккаунт
        # дважды — это повторная отправка, а не новая: §30.2 требует
        # отсутствия двойного запуска одной операции
        UniqueConstraint(
            "developer_account_id",
            "application_version_id",
            "track",
            name="uq_publishing_version_track",
        ),
        Index("ix_publishing_app_status", "application_id", "status"),
        Index("ix_publishing_outcome_category", "outcome", "policy_category"),
    )


class PublishingCheck(Base):
    """Результат одного пункта pre-publish checklist (§17.5)."""

    __tablename__ = "publishing_check"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("publishing_case.id", ondelete="CASCADE"), index=True, nullable=False
    )
    case: Mapped[PublishingCase] = relationship(back_populates="checks")

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    verdict: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    field: Mapped[str | None] = mapped_column(String(64))
    ran_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PublishingEvent(Base):
    __tablename__ = "publishing_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(
        ForeignKey("publishing_case.id", ondelete="CASCADE"), index=True, nullable=False
    )
    case: Mapped[PublishingCase] = relationship(back_populates="events")

    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    correlation_id: Mapped[str | None] = mapped_column(String(36))
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class PolicyIssue(Base, TimestampMixin):
    """Претензия Google по политике (§17, §21.3).

    Отдельно от самой отправки: одна отправка может собрать несколько
    претензий, а одна и та же претензия — повторяться из версии в версию.
    Без отдельной сущности вопрос «сколько раз нам предъявляли Data Safety»
    остаётся без ответа.
    """

    __tablename__ = "policy_issue"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int | None] = mapped_column(
        ForeignKey("publishing_case.id", ondelete="CASCADE"), index=True
    )
    case: Mapped[PublishingCase | None] = relationship(back_populates="policy_issues")
    application_id: Mapped[int | None] = mapped_column(
        ForeignKey("application.id", ondelete="CASCADE"), index=True
    )

    category: Mapped[PolicyCategory] = mapped_column(
        Enum(PolicyCategory), nullable=False, index=True
    )
    status: Mapped[PolicyIssueStatus] = mapped_column(
        Enum(PolicyIssueStatus), default=PolicyIssueStatus.open, nullable=False, index=True
    )
    summary: Mapped[str] = mapped_column(String(300), nullable=False)
    details: Mapped[str | None] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(Text)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    responsible_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL")
    )
