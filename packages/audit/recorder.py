"""Единственная точка записи в Audit Log.

Почему сервис, а не `session.add(AuditEvent(...))` по месту: §28.2 требует,
чтобы секреты не попадали в события. Если каждый вызывающий сам решает, что
класть в `new_values`, однажды туда положат пароль keystore — целиком, вместе
с формой. Здесь маскирование одно на всех и обойти его нельзя, не обойдя
сервис.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from packages.db.models import AuditEvent

MASK = "***"

SENSITIVE_KEYS = frozenset(
    {
        "password",
        "store_password",
        "key_password",
        "store_password_enc",
        "key_password_enc",
        "secret",
        "token",
        "code",
        "code_hash",
        "token_hash",
        "totp",
        "totp_seed",
        "recovery_codes",
        "cvv",
        "cvc",
        "pin",
        "pan",
        "card_number",
        "api_key",
    }
)
"""Имена полей, значение которых не попадает в журнал ни при каких условиях.
Сравнение идёт по вхождению подстроки, поэтому `keystore_store_password`
и `new_password` тоже маскируются."""

MAX_VALUE_LENGTH = 500
"""Длинные значения обрезаются: в журнал попадали бы целые файлы описаний,
раздувая таблицу и не добавляя доказательности."""


@dataclass(frozen=True)
class ActorContext:
    """Кто и откуда выполняет действие.

    Собирается один раз из запроса и передаётся вниз, чтобы бизнес-логика не
    зависела от объекта Request и оставалась вызываемой из воркера и бота.
    """

    user_id: int | None = None
    ip: str | None = None
    user_agent: str | None = None
    device_fingerprint: str | None = None
    correlation_id: str | None = None


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in SENSITIVE_KEYS)


def _clean_value(value: Any) -> Any:
    if isinstance(value, dict):
        return _clean(value)
    if isinstance(value, list | tuple):
        return [_clean_value(item) for item in value]
    if isinstance(value, bytes):
        return MASK
    if isinstance(value, str) and len(value) > MAX_VALUE_LENGTH:
        return value[:MAX_VALUE_LENGTH] + "…"
    return value


def _clean(values: dict[str, Any] | None) -> dict[str, Any]:
    if not values:
        return {}
    return {
        key: MASK if _is_sensitive(key) else _clean_value(value) for key, value in values.items()
    }


def diff(before: dict[str, Any], after: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Оставить только изменившиеся поля.

    Журнал должен отвечать, что именно изменилось. Полный снимок карточки в
    каждом событии этот ответ прячет: глазами искать одно изменившееся поле
    среди сорока неизменившихся никто не станет.
    """
    changed = [key for key in after if before.get(key) != after[key]]
    return (
        {key: before.get(key) for key in changed},
        {key: after[key] for key in changed},
    )


async def record(
    session: AsyncSession,
    event_type: str,
    *,
    actor: ActorContext | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    old_values: dict[str, Any] | None = None,
    new_values: dict[str, Any] | None = None,
    reason: str | None = None,
    links: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
) -> AuditEvent:
    """Записать событие. Возвращает созданную запись (обычно не нужна).

    Commit не делается: событие обязано попасть в ту же транзакцию, что и
    само изменение. Иначе возможна запись «статус изменён» при откатившемся
    изменении статуса — то есть журнал, которому нельзя верить.
    """
    actor = actor or ActorContext()
    event = AuditEvent(
        event_type=event_type,
        entity_type=entity_type,
        entity_id=entity_id,
        actor_id=actor.user_id,
        old_values=_clean(old_values),
        new_values=_clean(new_values),
        reason=reason,
        ip=actor.ip,
        user_agent=(actor.user_agent or "")[:256] or None,
        device_fingerprint=actor.device_fingerprint,
        correlation_id=actor.correlation_id,
        links=_clean(links),
        meta=_clean(meta),
    )
    session.add(event)
    return event
