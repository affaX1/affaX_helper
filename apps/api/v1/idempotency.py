"""Идемпотентность критических операций (ТЗ §25.1, §30.2).

Повторная отправка формы, ретрай очереди и двойной клик — не исключение, а
норма. Без ключа второй запрос создал бы вторую попытку верификации или
второй платёж; с ключом он получает ответ первого.

Ключ передаётся заголовком `Idempotency-Key` и действует в паре с маршрутом:
один и тот же ключ на разных операциях — разные записи, иначе клиент,
использующий UUID запроса как ключ везде, получил бы на создание кейса ответ
от прошлой отправки.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.v1.errors import ApiError, Conflict
from packages.db.models import IdempotencyKey

HEADER = "Idempotency-Key"
MAX_KEY_LENGTH = 128


class KeyReused(ApiError):
    """Тот же ключ с другим телом запроса.

    Это ошибка клиента, а не повтор: вернуть ему сохранённый ответ значило бы
    подтвердить операцию, которую он не выполнял.
    """

    def __init__(self) -> None:
        super().__init__(
            "IDEMPOTENCY_KEY_REUSED",
            "Этот Idempotency-Key уже использован с другими данными",
            409,
        )


@dataclass(frozen=True)
class StoredResponse:
    status_code: int
    body: dict[str, Any]


def fingerprint(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def key_from(request: Request) -> str | None:
    value = (request.headers.get(HEADER) or "").strip()
    return value[:MAX_KEY_LENGTH] or None


async def replay(
    session: AsyncSession,
    key: str | None,
    endpoint: str,
    payload: Any,
) -> StoredResponse | None:
    """Вернуть сохранённый ответ, если операция с этим ключом уже выполнена."""
    if not key:
        return None

    row = await session.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.key == key, IdempotencyKey.endpoint == endpoint
        )
    )
    if row is None:
        return None
    if row.request_fingerprint != fingerprint(payload):
        raise KeyReused()
    return StoredResponse(status_code=row.response_status, body=row.response_body)


async def remember(
    session: AsyncSession,
    key: str | None,
    endpoint: str,
    payload: Any,
    *,
    status_code: int,
    body: dict,
    user_id: int | None = None,
) -> None:
    """Сохранить результат операции под ключом.

    Пишется в ту же транзакцию, что и сама операция: иначе возможна запись
    «выполнено» при откатившейся операции — то есть ретрай получил бы ответ
    об успехе того, чего не произошло.
    """
    if not key:
        return
    session.add(
        IdempotencyKey(
            key=key,
            endpoint=endpoint,
            user_id=user_id,
            request_fingerprint=fingerprint(payload),
            response_status=status_code,
            response_body=body,
        )
    )
    await session.flush()


def conflict(code: str, message: str) -> Conflict:
    return Conflict(code, message)
