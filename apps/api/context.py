"""Контекст запроса: кто, откуда, под каким correlation ID.

Отдельный модуль, чтобы роутеры не собирали одни и те же поля из Request
вручную. Разное происхождение IP (прокси или нет) и разный способ считать
отпечаток устройства — это решения, которые должны приниматься в одном месте.
"""

from __future__ import annotations

import hashlib

from starlette.requests import Request

from packages.audit import ActorContext

CORRELATION_HEADER = "X-Correlation-ID"


def client_ip(request: Request) -> str | None:
    """IP клиента.

    За обратным прокси `request.client.host` — это адрес прокси, одинаковый
    для всех: ограничение попыток по нему заблокировало бы вход сразу всем
    после пяти чужих опечаток. Заголовку доверяем только когда прокси
    объявлен настройкой: иначе любой отправит X-Forwarded-For сам и обойдёт
    ограничение.
    """
    from packages.core.settings import get_settings

    if get_settings().trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64] or None
    return request.client.host if request.client else None


def device_fingerprint(request: Request) -> str | None:
    """Грубый отпечаток устройства для уведомления о новом входе (§5.3).

    Считается по user agent и языку — того, что доступно без JS и без
    дополнительного сбора данных о человеке. Отпечаток намеренно слабый: он
    отвечает на вопрос «это похоже на прежний вход?», а не идентифицирует
    устройство. Сильный отпечаток был бы сбором персональных данных, который
    §4.4 требует минимизировать.
    """
    agent = request.headers.get("user-agent")
    if not agent:
        return None
    language = request.headers.get("accept-language", "")
    return hashlib.sha256(f"{agent}|{language}".encode()).hexdigest()[:32]


def correlation_id(request: Request) -> str | None:
    return getattr(request.state, "correlation_id", None)


def actor_from(request: Request) -> ActorContext:
    """Собрать контекст действующего лица для Audit Log."""
    user = getattr(request.state, "user", None)
    return ActorContext(
        user_id=user.id if user else None,
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        device_fingerprint=device_fingerprint(request),
        correlation_id=correlation_id(request),
    )
