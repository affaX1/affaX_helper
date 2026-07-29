"""Пользователи, вход и доступ (ТЗ §5)."""

from __future__ import annotations

import enum
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, Boolean, DateTime, Enum, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from packages.db.models.base import Base, JSONType, TimestampMixin

if TYPE_CHECKING:
    # Только для аннотаций: projects.py импортирует users.py, и обычный
    # импорт замкнул бы цикл. SQLAlchemy разрешает имя класса по своему
    # реестру во время конфигурации мапперов, а не по модулю.
    from packages.db.models.projects import Project


class UserRole(str, enum.Enum):
    """Роли по ТЗ §5.1.

    В MVP всё выдано единственному администратору, но роль хранится с самого
    начала: система обязана знать, кто выполнил действие, а задним числом
    восстановить это по одной общей учётке невозможно.

    `owner` из прошлой версии переименован в `super_admin` миграцией 0005 —
    смысл тот же, название приведено к ТЗ.
    """

    super_admin = "super_admin"
    admin = "admin"
    operator = "operator"
    developer = "developer"
    auditor = "auditor"
    viewer = "viewer"



class User(Base, TimestampMixin):
    __tablename__ = "app_user"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[str | None] = mapped_column(String(64))
    role: Mapped[UserRole] = mapped_column(Enum(UserRole), default=UserRole.operator, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    projects: Mapped[list[Project]] = relationship(back_populates="owner")


class LoginCode(Base):
    """Одноразовый код входа, выданный ботом.

    Хранится хэш, а не сам код: дамп базы не должен давать возможность войти
    чужим аккаунтом, пока код ещё жив.

    Привязка идёт к telegram_id, а не к user_id, потому что при первом входе
    пользователя в базе ещё нет — он и создаётся в момент подтверждения кода.
    """

    __tablename__ = "login_code"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    code_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class UserSession(Base):
    """Сессия веб-интерфейса.

    Хранится в базе, а не в подписанном токене: подписанный токен нельзя
    отозвать, а «выйти на всех устройствах» и отзыв доступа уволенному
    оператору — обязательные вещи, раз ключи подписи лежат за этим входом.
    """

    __tablename__ = "user_session"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), index=True, nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    """Жёсткий предел жизни сессии (§5.3: 12 часов). Не продлевается
    активностью — иначе постоянно открытая вкладка живёт вечно."""
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    """Считается таймаут бездействия (§5.3: 30 минут)."""
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(256))
    device_fingerprint: Mapped[str | None] = mapped_column(String(64), index=True)
    """Отпечаток устройства. Вход с незнакомого — повод уведомить в Telegram
    (§5.3), а не повод не пустить: сменившийся браузер это норма."""
    last_reauth_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """Когда в этой сессии последний раз подтверждали личность повторно.
    Без свежего подтверждения не отдаются keystore, документы личности и
    массовый экспорт (§5.3)."""
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user: Mapped[User] = relationship()


class ApiToken(Base, TimestampMixin):
    __tablename__ = "api_token"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    """Хранится только хэш. Сам токен показывается один раз при создании."""
    scopes: Mapped[list[str]] = mapped_column(JSONType, default=list)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))



class LoginAttempt(Base):
    """Журнал входов (ТЗ §5.3): успешные и неуспешные, с IP и user agent.

    Отдельно от AuditEvent, потому что пишется до того, как известен
    пользователь: неудачная попытка по определению не имеет actor_id, а
    ограничение попыток должно считаться по этой же таблице.
    """

    __tablename__ = "login_attempt"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
    succeeded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(String(64))
    ip: Mapped[str | None] = mapped_column(String(64), index=True)
    user_agent: Mapped[str | None] = mapped_column(String(256))
    device_fingerprint: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (Index("ix_login_attempt_ip_ts", "ip", "ts"),)


class TelegramAllowlist(Base, TimestampMixin):
    """Кому разрешён вход (ТЗ §5.3).

    В базе, а не в переменной окружения: список редактируется из интерфейса
    `super_admin`, а правка .env требует доступа к серверу и рестарта — то
    есть отозвать доступ уволенному оператору в выходной день нечем.
    Значение `TELEGRAM_ALLOWED_IDS` из окружения продолжает действовать как
    дополнение к этой таблице, чтобы существующие установки не потеряли вход.
    """

    __tablename__ = "telegram_allowlist"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    note: Mapped[str | None] = mapped_column(String(200))
    is_emergency: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    """Аварийный доступ super_admin (§5.3). Каждый вход по нему попадает в
    Audit Log отдельным событием."""
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))
