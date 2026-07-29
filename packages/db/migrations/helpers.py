"""Проверки существования объектов схемы для миграций.

Нужны из-за устройства ревизии 0001: она строит схему вызовом
`Base.metadata.create_all`, то есть из *текущих* моделей, а не из их состояния
на момент 0001. Поэтому на чистой базе 0001 создаёт сразу всю сегодняшнюю
схему, и следующие ревизии обнаруживают свои колонки уже существующими.

Получается две разные, но одинаково правильные траектории:

* чистая база — 0001 создаёт всё, ревизии 0002+ ничего не делают;
* работающая установка — 0001 давно применена в старом виде, ревизии 0002+
  доводят её до головы.

Обе сходятся к одной схеме. Без этих проверок первая траектория падает —
то есть развернуть staging (§38.1) с нуля нельзя вообще.

Правильное решение — заморозить 0001 явным DDL вместо живых метаданных;
до тех пор каждая новая ревизия обязана пользоваться этими проверками.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


def has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def has_column(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return False
    return any(existing["name"] == column for existing in inspector.get_columns(table))


def has_index(table: str, name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return False
    return any(existing["name"] == name for existing in inspector.get_indexes(table))


def add_column_if_missing(table: str, column: sa.Column) -> None:
    if not has_column(table, column.name):
        op.add_column(table, column)


def create_index_if_missing(name: str, table: str, columns: list[str], **kwargs) -> None:
    if has_table(table) and not has_index(table, name):
        op.create_index(name, table, columns, **kwargs)
