"""Флаг видимости поля «Ключ проекта».

Ключ теперь собирается из названия, и в форме его по умолчанию нет. Флаг
нужен тем, кто заводит проекты под уже существующие .jks: имя файла подписи
совпадает с ключом, и подобранный автоматически туда не попадёт.

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from packages.db.migrations.helpers import add_column_if_missing

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    add_column_if_missing(
        "app_settings",
        sa.Column("show_key_field", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("app_settings", "show_key_field")
