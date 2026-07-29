"""Начальная схема.

Базовая ревизия строится напрямую из метаданных моделей: на пустой БД это
эквивалентно автогенерации, но не требует поднятого Postgres в момент создания
миграции. Все последующие ревизии — обычные автогенерируемые диффы
(`alembic revision --autogenerate`).

Revision ID: 0001
Revises:
"""

from __future__ import annotations

from alembic import op

from packages.db.models import Base

revision: str = "0001"
down_revision: str | None = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
