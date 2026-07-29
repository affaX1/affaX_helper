"""Проекты сборки, ключи подписи, задачи и артефакты.

Модуль достался от версии, решавшей одну задачу — собрать APK. На этапе Э4
Project становится частью Application (ТЗ §14), пока живёт отдельно.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from packages.db.models.base import Base, JSONType, TimestampMixin
from packages.db.models.users import User


class ProjectStatus(str, enum.Enum):
    draft = "draft"
    building = "building"
    ready = "ready"
    published = "published"
    failed = "failed"


class JobType(str, enum.Enum):
    build = "build"
    screenshot = "screenshot"
    ai = "ai"
    site = "site"
    publish = "publish"
    full = "full"
    cleanup = "cleanup"


class JobStatus(str, enum.Enum):
    queued = "queued"
    running = "running"
    success = "success"
    failed = "failed"
    cancelled = "cancelled"


class ArtifactKind(str, enum.Enum):
    apk = "apk"
    aab = "aab"
    mapping = "mapping"
    source_zip = "source_zip"
    screens_zip = "screens_zip"
    screenshot = "screenshot"
    icon_launcher = "icon_launcher"
    icon_play = "icon_play"
    feature_graphic = "feature_graphic"
    metadata_json = "metadata_json"
    keystore_backup = "keystore_backup"
    build_log = "build_log"


class ListingStatus(str, enum.Enum):
    generated = "generated"
    pending_review = "pending_review"
    approved = "approved"
    rejected = "rejected"



class Project(Base, TimestampMixin):
    __tablename__ = "project"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    """Ключ вида affax_apps67 — по нему v1 связывал ZIP, логотип и .jks в масс-импорте.
    Логика связывания сохранена."""
    name: Mapped[str] = mapped_column(String(120))
    package_name: Mapped[str] = mapped_column(String(200), index=True)
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(64))

    version_name: Mapped[str] = mapped_column(String(32), default="1.0.0")
    version_code: Mapped[int] = mapped_column(Integer, default=1)
    """Инкрементируется автоматически при каждой сборке. В v1 задавался руками,
    и забытый инкремент означал отказ Play при загрузке."""

    icon_bg_color: Mapped[str] = mapped_column(String(7), default="#F3FAF0")
    icon_scale_percent: Mapped[int] = mapped_column(Integer, default=70)

    status: Mapped[ProjectStatus] = mapped_column(
        Enum(ProjectStatus), default=ProjectStatus.draft, nullable=False, index=True
    )

    owner_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    owner: Mapped[User | None] = relationship(back_populates="projects")

    drive_folder_id: Mapped[str | None] = mapped_column(String(128))
    site_url: Mapped[str | None] = mapped_column(String(300))
    privacy_url: Mapped[str | None] = mapped_column(String(300))
    play_track: Mapped[str | None] = mapped_column(String(32))

    keystore: Mapped[Keystore | None] = relationship(
        back_populates="project", uselist=False, cascade="all, delete-orphan"
    )
    jobs: Mapped[list[Job]] = relationship(back_populates="project", cascade="all, delete-orphan")
    artifacts: Mapped[list[Artifact]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    listings: Mapped[list[StoreListing]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


# --------------------------------------------------------------------------- #
# Ключи подписи
# --------------------------------------------------------------------------- #


class Keystore(Base, TimestampMixin):
    __tablename__ = "keystore"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("project.id", ondelete="CASCADE"), unique=True, index=True
    )
    project: Mapped[Project] = relationship(back_populates="keystore")

    alias: Mapped[str] = mapped_column(String(64), default="upload")

    # Пароли ТОЛЬКО в зашифрованном виде (Fernet, мастер-ключ в окружении).
    # В v1 они уезжали открытым текстом в config.json внутри отдаваемого
    # релизного архива — см. builds.py:92.
    store_password_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_password_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    file_path: Mapped[str] = mapped_column(String(400))
    sha256_fingerprint: Mapped[str | None] = mapped_column(String(128))
    """Нужен для Firebase, Google Sign-In, App Links. v1 его не сохранял,
    приходилось каждый раз доставать через keytool вручную."""
    dname: Mapped[str | None] = mapped_column(String(400))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    backup_drive_file_id: Mapped[str | None] = mapped_column(String(128))
    """Потеря upload-ключа = невозможность обновлять приложение навсегда.
    Это единственная невосстановимая ошибка во всей цепочке, поэтому резервная
    копия обязательна."""


# --------------------------------------------------------------------------- #
# Задачи
# --------------------------------------------------------------------------- #


class Job(Base, TimestampMixin):
    __tablename__ = "job"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"), index=True)
    project: Mapped[Project] = relationship(back_populates="jobs")

    type: Mapped[JobType] = mapped_column(Enum(JobType), nullable=False)
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus), default=JobStatus.queued, nullable=False, index=True
    )

    progress_percent: Mapped[int] = mapped_column(Integer, default=0)
    current_step: Mapped[str | None] = mapped_column(String(200))
    message: Mapped[str | None] = mapped_column(Text)

    arq_job_id: Mapped[str | None] = mapped_column(String(64), index=True)
    worker_id: Mapped[str | None] = mapped_column(String(64))
    platform: Mapped[str] = mapped_column(String(16), default="android")
    """android | ios — воркеры платформо-агностичны, чтобы Mac-воркер для iOS
    можно было подключить позже без переделки схемы."""

    version_name: Mapped[str | None] = mapped_column(String(32))
    version_code: Mapped[int | None] = mapped_column(Integer)
    """Что именно собрала эта задача. Следующий version_code считается от
    максимума среди успешных сборок, а не от поля проекта, — иначе упавшая
    сборка «съедала» бы номер, и в Play уходили бы дыры в нумерации."""

    # --- §15.2: расширение задачи под общий процесс ---
    application_id: Mapped[int | None] = mapped_column(
        ForeignKey("application.id", ondelete="SET NULL"), index=True
    )
    application_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("application_version.id", ondelete="SET NULL"), index=True
    )
    signing_key_id: Mapped[int | None] = mapped_column(
        ForeignKey("signing_key.id", ondelete="SET NULL")
    )
    """Каким ключом подписана эта сборка. Без записи ответ на вопрос
    «тем ли ключом подписан AAB, что и прошлая опубликованная версия»
    (§7.2) пришлось бы искать в логах."""

    initiator_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL")
    )
    queue_name: Mapped[str | None] = mapped_column(String(64))
    exit_code: Mapped[int | None] = mapped_column(Integer)
    config_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    retry_of_job_id: Mapped[int | None] = mapped_column(
        ForeignKey("job.id", ondelete="SET NULL")
    )
    """Повторный запуск предыдущей задачи (§15.2). Ссылка, а не копия:
    §21.2 считает долю повторных сборок, и для этого нужна связь."""

    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    input_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    result_json: Mapped[dict] = mapped_column(JSONType, default=dict)

    logs: Mapped[list[JobLog]] = relationship(back_populates="job", cascade="all, delete-orphan")
    artifacts: Mapped[list[Artifact]] = relationship(back_populates="job")

    __table_args__ = (Index("ix_job_status_created", "status", "created_at"),)


class JobLog(Base):
    """Лог построчно, а не одним файлом.

    В v1 весь лог был текстовым файлом, статус восстанавливался поиском
    подстроки "ERROR:" — приложение, которое само печатало ERROR:, помечалось
    упавшим. Здесь уровень строки задаётся явно.
    """

    __tablename__ = "job_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("job.id", ondelete="CASCADE"), index=True)
    job: Mapped[Job] = relationship(back_populates="logs")

    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    level: Mapped[str] = mapped_column(String(16), default="info")
    line: Mapped[str] = mapped_column(Text)


# --------------------------------------------------------------------------- #
# Артефакты
# --------------------------------------------------------------------------- #


class Artifact(Base, TimestampMixin):
    __tablename__ = "artifact"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"), index=True)
    project: Mapped[Project] = relationship(back_populates="artifacts")
    job_id: Mapped[int | None] = mapped_column(ForeignKey("job.id", ondelete="SET NULL"))
    job: Mapped[Job | None] = relationship(back_populates="artifacts")

    kind: Mapped[ArtifactKind] = mapped_column(Enum(ArtifactKind), nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str | None] = mapped_column(String(64))

    # Двухуровневое хранение: локально — горячий кэш для сборки, Drive — навсегда.
    local_path: Mapped[str | None] = mapped_column(String(500))
    drive_file_id: Mapped[str | None] = mapped_column(String(128))
    drive_url: Mapped[str | None] = mapped_column(String(400))

    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """Когда локальную копию можно удалить. Сборщик мусора чистит только то,
    что уже уехало в Drive (drive_file_id IS NOT NULL)."""

    # --- §15.4: метаданные артефакта сборки ---
    mime_type: Mapped[str | None] = mapped_column(String(120))
    is_signed: Mapped[bool | None] = mapped_column(Boolean)
    signing_certificate_fingerprint: Mapped[str | None] = mapped_column(String(128))
    """Отпечаток сертификата, которым подписан именно этот файл. Сверяется с
    ключом приложения после сборки (§15.5): подписанный не тем ключом AAB
    Google не примет, а узнать об этом до загрузки дешевле."""


# --------------------------------------------------------------------------- #
# Метаданные магазина
# --------------------------------------------------------------------------- #


class StoreListing(Base, TimestampMixin):
    """Тексты для Google Play. Лимиты зашиты в длину колонок, чтобы невалидное
    значение не доехало до Play API и не вернулось оттуда отказом."""

    __tablename__ = "store_listing"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"), index=True)
    project: Mapped[Project] = relationship(back_populates="listings")

    locale: Mapped[str] = mapped_column(String(10), default="ru-RU")
    version: Mapped[int] = mapped_column(Integer, default=1)

    title: Mapped[str] = mapped_column(String(30))
    short_description: Mapped[str] = mapped_column(String(80))
    full_description: Mapped[str] = mapped_column(String(4000))
    whats_new: Mapped[str | None] = mapped_column(String(500))
    keywords: Mapped[list[str]] = mapped_column(JSONType, default=list)
    screenshot_captions: Mapped[list[str]] = mapped_column(JSONType, default=list)

    status: Mapped[ListingStatus] = mapped_column(
        Enum(ListingStatus), default=ListingStatus.generated, nullable=False
    )
    generated_by: Mapped[str] = mapped_column(String(16), default="ai")
    model_used: Mapped[str | None] = mapped_column(String(64))
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("project_id", "locale", "version", name="uq_listing_version"),)


