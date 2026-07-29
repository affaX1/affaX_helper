"""Видимость полей в форме нового проекта.

Четыре флага в app_settings. Значение по умолчанию — «скрыто»: всё, что они
включают, уже задано в самих настройках, и поле, повторяющее настройку, только
удлиняет форму.

server_default нужен именно здесь, а не только default в модели: default
применяется в Python при вставке новой строки, а строка настроек уже
существует, и без server_default существующая запись получила бы NULL в
колонке NOT NULL.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from packages.db.migrations.helpers import add_column_if_missing

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels = None
depends_on = None

COLUMNS = (
    "show_version_field",
    "show_icon_fields",
    "show_category_field",
    "show_keystore_fields",
)


def upgrade() -> None:
    # На чистой базе эти колонки уже созданы ревизией 0001: она строится из
    # живых метаданных моделей. Подробности — в packages/db/migrations/helpers
    for name in COLUMNS:
        add_column_if_missing(
            "app_settings",
            sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    for name in COLUMNS:
        op.drop_column("app_settings", name)
