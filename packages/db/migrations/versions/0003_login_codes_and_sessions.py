"""Коды входа и сессии веб-интерфейса.

Revision ID: 0003
Revises: 0002
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from packages.db.migrations.helpers import create_index_if_missing, has_table

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # На чистой базе таблицы уже созданы ревизией 0001 из живых метаданных;
    # подробности — в packages/db/migrations/helpers
    if not has_table("login_code"):
        op.create_table(
            "login_code",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("telegram_id", sa.BigInteger(), nullable=False),
            sa.Column("username", sa.String(64)),
            sa.Column("code_hash", sa.String(64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("used_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.now()),
        )
    create_index_if_missing("ix_login_code_telegram_id", "login_code", ["telegram_id"])
    create_index_if_missing("ix_login_code_code_hash", "login_code", ["code_hash"])

    if not has_table("user_session"):
        op.create_table(
            "user_session",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(),
                      sa.ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False),
            sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("ip", sa.String(64)),
            sa.Column("user_agent", sa.String(256)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.now()),
        )
    create_index_if_missing("ix_user_session_user_id", "user_session", ["user_id"])
    create_index_if_missing("ix_user_session_token_hash", "user_session", ["token_hash"],
                            unique=True)


def downgrade() -> None:
    op.drop_table("user_session")
    op.drop_table("login_code")
