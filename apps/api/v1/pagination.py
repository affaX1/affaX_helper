"""Серверная пагинация (ТЗ §25.1, §40).

Таблицы карточек растут неограниченно, и полная выгрузка в браузер — не
вопрос удобства: страница на десять тысяч компаний просто не открывается.
Поэтому предел жёсткий и задан здесь, а не выбирается клиентом.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from fastapi import Query

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

T = TypeVar("T")


@dataclass(frozen=True)
class PageParams:
    limit: int = DEFAULT_LIMIT
    offset: int = 0


def page_params(
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
) -> PageParams:
    """Зависимость FastAPI. `le=MAX_LIMIT` отвергает limit=100000 на границе,
    а не после того, как база уже прочитала всё."""
    return PageParams(limit=limit, offset=offset)


@dataclass(frozen=True)
class Page(Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "items": list(self.items),
            "page": {
                "total": self.total,
                "limit": self.limit,
                "offset": self.offset,
                "has_more": self.offset + len(self.items) < self.total,
            },
        }
