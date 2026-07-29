"""Роли §5.1, Audit Log §18.1, журнал входов и whitelist §5.3.

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from alembic import op

from packages.db.migrations.helpers import (
    add_column_if_missing,
    create_index_if_missing,
    has_table,
)

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels = None
depends_on = None

NEW_ROLES = ("super_admin", "admin", "operator", "developer", "auditor", "viewer")
OLD_ROLES = ("owner", "operator", "viewer")


def _retype_role(values: tuple[str, ...], rename: tuple[str, str], fallback: str) -> None:
    """Сменить набор допустимых значений у app_user.role.

    На Postgres роль — нативный ENUM: пока колонка имеет старый тип, записать
    в неё новое значение нельзя, а пока в таблице есть старое значение —
    нельзя сменить тип. Разрывается это только через промежуточный text.

    На SQLite тип — обычный VARCHAR (SQLAlchemy 2.0 не создаёт CHECK, если не
    попросить явно), и достаточно UPDATE. Разница в диалектах здесь неизбежна:
    dev поднимается на SQLite одной командой, прод работает на Postgres.

    `fallback` нужен для отката: роли, которых в старом наборе не было,
    иначе не прошли бы приведение типа и уронили бы миграцию.
    """
    old, new = rename
    known = ", ".join(f"'{value}'" for value in values)
    bind = op.get_bind()
    postgres = bind.dialect.name == "postgresql"

    if postgres:
        op.execute("ALTER TABLE app_user ALTER COLUMN role TYPE text USING role::text")
        op.execute("DROP TYPE userrole")

    op.execute(
        sa.text("UPDATE app_user SET role = :new WHERE role = :old").bindparams(old=old, new=new)
    )
    # known собирается из литералов NEW_ROLES/OLD_ROLES в этом же файле,
    # пользовательских данных в запросе нет — параметризовать список IN
    # переносимо между диалектами всё равно нельзя
    reset_unknown = f"UPDATE app_user SET role = :fallback WHERE role NOT IN ({known})"  # noqa: S608
    op.execute(sa.text(reset_unknown).bindparams(fallback=fallback))

    if postgres:
        op.execute(f"CREATE TYPE userrole AS ENUM ({known})")
        op.execute("ALTER TABLE app_user ALTER COLUMN role TYPE userrole USING role::userrole")


def upgrade() -> None:
    # --- роли -------------------------------------------------------------- #
    # owner переименован в super_admin: смысл прежний, название приведено к ТЗ.
    _retype_role(NEW_ROLES, ("owner", "super_admin"), fallback="operator")

    # --- журнал действий §18.1 --------------------------------------------- #
    # На чистой базе таблица уже создана ревизией 0001 из живых метаданных;
    # подробности — в packages/db/migrations/helpers
    if not has_table("audit_event"):
        op.create_table(
            "audit_event",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("event_type", sa.String(64), nullable=False),
            sa.Column("entity_type", sa.String(64)),
            sa.Column("entity_id", sa.Integer()),
            sa.Column("actor_id", sa.Integer(),
                      sa.ForeignKey("app_user.id", ondelete="SET NULL")),
            sa.Column("old_values", sa.JSON()),
            sa.Column("new_values", sa.JSON()),
            sa.Column("reason", sa.Text()),
            sa.Column("ip", sa.String(64)),
            sa.Column("user_agent", sa.String(256)),
            sa.Column("device_fingerprint", sa.String(64)),
            sa.Column("correlation_id", sa.String(36)),
            sa.Column("links", sa.JSON()),
            sa.Column("meta", sa.JSON()),
        )
    create_index_if_missing("ix_audit_event_ts", "audit_event", ["ts"])
    create_index_if_missing("ix_audit_event_event_type", "audit_event", ["event_type"])
    create_index_if_missing("ix_audit_event_entity_type", "audit_event", ["entity_type"])
    create_index_if_missing("ix_audit_event_correlation_id", "audit_event", ["correlation_id"])
    create_index_if_missing("ix_audit_entity", "audit_event", ["entity_type", "entity_id"])

    # Прежние события переносятся, а не выбрасываются: §28.2 запрещает удалять
    # записи журнала, и «мы поменяли схему» исключением из этого правила не
    # является. Полей old/new у них нет — их тогда не собирали.
    if has_table("audit_log"):
        op.execute(
            "INSERT INTO audit_event (ts, event_type, entity_type, entity_id, actor_id, ip, meta) "
            "SELECT ts, action, entity_type, entity_id, user_id, ip, meta FROM audit_log"
        )
        op.drop_table("audit_log")

    # --- журнал входов §5.3 ------------------------------------------------- #
    if not has_table("login_attempt"):
        op.create_table(
            "login_attempt",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("telegram_id", sa.BigInteger()),
            sa.Column("user_id", sa.Integer(),
                      sa.ForeignKey("app_user.id", ondelete="SET NULL")),
            sa.Column("succeeded", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("failure_reason", sa.String(64)),
            sa.Column("ip", sa.String(64)),
            sa.Column("user_agent", sa.String(256)),
            sa.Column("device_fingerprint", sa.String(64)),
        )
    create_index_if_missing("ix_login_attempt_ts", "login_attempt", ["ts"])
    create_index_if_missing("ix_login_attempt_telegram_id", "login_attempt", ["telegram_id"])
    create_index_if_missing("ix_login_attempt_ip", "login_attempt", ["ip"])
    create_index_if_missing("ix_login_attempt_ip_ts", "login_attempt", ["ip", "ts"])

    # --- whitelist §5.3 ----------------------------------------------------- #
    if not has_table("telegram_allowlist"):
        op.create_table(
            "telegram_allowlist",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("telegram_id", sa.BigInteger(), nullable=False, unique=True),
            sa.Column("note", sa.String(200)),
            sa.Column("is_emergency", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("added_by_id", sa.Integer(),
                      sa.ForeignKey("app_user.id", ondelete="SET NULL")),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.now()),
        )
    create_index_if_missing("ix_telegram_allowlist_telegram_id", "telegram_allowlist",
                            ["telegram_id"], unique=True)

    # --- сессии §5.3 -------------------------------------------------------- #
    add_column_if_missing("user_session", sa.Column("device_fingerprint", sa.String(64)))
    add_column_if_missing("user_session", sa.Column("last_reauth_at", sa.DateTime(timezone=True)))
    create_index_if_missing("ix_user_session_device_fingerprint", "user_session",
                            ["device_fingerprint"])

    # Существующие сессии выданы по прежнему правилу (30 дней) и по §5.3
    # держаться не должны: срок сокращается до 12 часов от текущего момента,
    # а не обрывается сразу — иначе правка схемы выкидывает работающего
    # администратора из системы посреди дела.
    cutoff = datetime.now(UTC) + timedelta(hours=12)
    op.execute(
        sa.text("UPDATE user_session SET expires_at = :cutoff WHERE expires_at > :cutoff")
        .bindparams(cutoff=cutoff)
    )

    # --- параметры безопасности в настройках §5.3 --------------------------- #
    for column, default in (
        ("login_code_ttl_minutes", "5"),
        ("login_max_attempts", "5"),
        ("login_lockout_minutes", "15"),
        ("session_idle_minutes", "30"),
        ("session_max_hours", "12"),
        ("reauth_valid_minutes", "5"),
    ):
        add_column_if_missing(
            "app_settings",
            sa.Column(column, sa.Integer(), nullable=False, server_default=default),
        )


def downgrade() -> None:
    for column in (
        "reauth_valid_minutes",
        "session_max_hours",
        "session_idle_minutes",
        "login_lockout_minutes",
        "login_max_attempts",
        "login_code_ttl_minutes",
    ):
        op.drop_column("app_settings", column)

    op.drop_index("ix_user_session_device_fingerprint", table_name="user_session")
    op.drop_column("user_session", "last_reauth_at")
    op.drop_column("user_session", "device_fingerprint")

    op.drop_table("telegram_allowlist")
    op.drop_table("login_attempt")

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("app_user.id", ondelete="SET NULL")),
        sa.Column("action", sa.String(64)),
        sa.Column("entity_type", sa.String(64)),
        sa.Column("entity_id", sa.Integer()),
        sa.Column("ip", sa.String(64)),
        sa.Column("meta", sa.JSON()),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.execute(
        "INSERT INTO audit_log (ts, action, entity_type, entity_id, user_id, ip, meta) "
        "SELECT ts, event_type, entity_type, entity_id, actor_id, ip, meta FROM audit_event"
    )
    op.drop_table("audit_event")

    # Ролей admin, developer и auditor в старом наборе нет — они становятся
    # operator. Откат к схеме, которая их не знает, теряет это различие;
    # альтернативы, кроме отказа откатываться вовсе, здесь нет.
    _retype_role(OLD_ROLES, ("super_admin", "owner"), fallback="operator")
