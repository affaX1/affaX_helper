"""Developer Accounts §12: карточка, доступ, окружение, история статусов.

DDL записан явно, а не собран из `Base.metadata` — по той же причине, что и в
0006: миграция должна означать одно и то же и через год, а метаданные меняются
вместе с моделями. Проверки `has_table` нужны из-за устройства ревизии 0001
(см. packages/db/migrations/helpers).

Отдельно добавляется внешний ключ payment.developer_account_id: в 0006 это
поле было обычным integer, потому что таблицы аккаунтов ещё не существовало.

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from packages.db.migrations.helpers import create_index_if_missing, has_table

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels = None
depends_on = None

TABLES = (
    "developer_account",
    "developer_account_access",
    "work_environment",
    "developer_account_status_history",
)


def upgrade() -> None:
    if not has_table("developer_account"):
        op.create_table(
            "developer_account",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "platform",
                sa.Enum("google_play", "app_store", "other", name="platform"),
                nullable=False,
            ),
            sa.Column("email", sa.String(255), nullable=False),
            sa.Column(
                "account_type",
                sa.Enum("individual", "organization", name="accounttype"),
                nullable=False,
            ),
            sa.Column(
                "company_id",
                sa.Integer(),
                sa.ForeignKey("company.id", ondelete="RESTRICT"),
                nullable=True,
            ),
            sa.Column(
                "owner_person_id",
                sa.Integer(),
                sa.ForeignKey("person.id", ondelete="RESTRICT"),
                nullable=True,
            ),
            sa.Column(
                "representative_person_id",
                sa.Integer(),
                sa.ForeignKey("person.id", ondelete="RESTRICT"),
                nullable=True,
            ),
            sa.Column(
                "technical_admin_person_id",
                sa.Integer(),
                sa.ForeignKey("person.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("country", sa.String(2), nullable=False),
            sa.Column("language", sa.String(10), nullable=True),
            sa.Column(
                "phone_id",
                sa.Integer(),
                sa.ForeignKey("phone.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "payment_method_id",
                sa.Integer(),
                sa.ForeignKey("payment_method.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("registration_started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("account_created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "status",
                sa.Enum(
                    "draft", "data_check", "ready_for_registration", "registration_started",
                    "payment_pending", "payment_completed", "verification_pending",
                    "correction_required", "verified", "publishing_enabled", "suspended",
                    "appeal_pending", "reinstated", "terminated", "closed",
                    name="accountstatus",
                ),
                nullable=False,
            ),
            sa.Column(
                "status_changed_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("external_account_id", sa.String(64), nullable=True),
            sa.Column("credentials_vault_ref", sa.String(200), nullable=True),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("platform", "email", name="uq_account_platform_email"),
        )
    create_index_if_missing("ix_account_status_country", "developer_account", ["status", "country"])
    create_index_if_missing("ix_account_company_status", "developer_account", ["company_id", "status"])
    create_index_if_missing("ix_developer_account_company_id", "developer_account", ["company_id"])
    create_index_if_missing("ix_developer_account_status", "developer_account", ["status"])
    create_index_if_missing("ix_developer_account_email", "developer_account", ["email"])
    create_index_if_missing("ix_developer_account_country", "developer_account", ["country"])

    if not has_table("developer_account_access"):
        op.create_table(
            "developer_account_access",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "account_id",
                sa.Integer(),
                sa.ForeignKey("developer_account.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "two_factor_type",
                sa.Enum(
                    "none", "sms", "totp", "security_key", "prompt", "backup_codes",
                    name="twofactortype",
                ),
                nullable=False,
            ),
            sa.Column("two_factor_enabled_at", sa.Date(), nullable=True),
            sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "access_state",
                sa.Enum("unknown", "available", "lost", "revoked", name="accessstate"),
                nullable=False,
            ),
            sa.Column("secret_vault_ref", sa.String(200), nullable=True),
            sa.Column("recovery_vault_ref", sa.String(200), nullable=True),
            sa.Column(
                "responsible_admin_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing(
        "ix_developer_account_access_account_id",
        "developer_account_access",
        ["account_id"],
        unique=True,
    )

    if not has_table("work_environment"):
        op.create_table(
            "work_environment",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "account_id",
                sa.Integer(),
                sa.ForeignKey("developer_account.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("device", sa.String(200), nullable=True),
            sa.Column("operating_system", sa.String(120), nullable=True),
            sa.Column("browser", sa.String(120), nullable=True),
            sa.Column("usual_location", sa.String(200), nullable=True),
            sa.Column("corporate_network", sa.String(200), nullable=True),
            sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "responsible_operator_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("change_reason", sa.Text(), nullable=True),
            sa.Column("is_current", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_work_environment_account_id", "work_environment", ["account_id"])

    if not has_table("developer_account_status_history"):
        op.create_table(
            "developer_account_status_history",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "account_id",
                sa.Integer(),
                sa.ForeignKey("developer_account.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "from_status",
                sa.Enum(
                    "draft", "data_check", "ready_for_registration", "registration_started",
                    "payment_pending", "payment_completed", "verification_pending",
                    "correction_required", "verified", "publishing_enabled", "suspended",
                    "appeal_pending", "reinstated", "terminated", "closed",
                    name="accountstatus",
                ),
                nullable=True,
            ),
            sa.Column(
                "to_status",
                sa.Enum(
                    "draft", "data_check", "ready_for_registration", "registration_started",
                    "payment_pending", "payment_completed", "verification_pending",
                    "correction_required", "verified", "publishing_enabled", "suspended",
                    "appeal_pending", "reinstated", "terminated", "closed",
                    name="accountstatus",
                ),
                nullable=False,
            ),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column(
                "actor_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("correlation_id", sa.String(36), nullable=True),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing(
        "ix_account_history_account_ts",
        "developer_account_status_history",
        ["account_id", "ts"],
    )
    create_index_if_missing(
        "ix_developer_account_status_history_account_id",
        "developer_account_status_history",
        ["account_id"],
    )
    create_index_if_missing(
        "ix_developer_account_status_history_ts",
        "developer_account_status_history",
        ["ts"],
    )

    # SQLite не умеет ALTER TABLE ADD CONSTRAINT, поэтому внешний ключ на
    # payment.developer_account_id добавляется только там, где это возможно.
    # На SQLite колонка остаётся без ограничения — целостность там и так
    # проверяется только при включённом PRAGMA foreign_keys, а дев-режим
    # работает на пустой или тестовой базе
    if op.get_bind().dialect.name == "postgresql":
        op.create_foreign_key(
            "fk_payment_developer_account",
            "payment",
            "developer_account",
            ["developer_account_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.drop_constraint("fk_payment_developer_account", "payment", type_="foreignkey")

    for name in reversed(TABLES):
        if has_table(name):
            op.drop_table(name)
