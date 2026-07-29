"""Вход по коду из Telegram."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api import auth
from apps.api.context import actor_from, client_ip, device_fingerprint
from apps.api.templating import templates
from packages import audit
from packages.core.settings import get_settings
from packages.db.session import get_session

router = APIRouter(include_in_schema=False)


def _safe_next(value: str | None) -> str:
    """Куда вернуть после входа.

    Принимаем только свои пути: без этой проверки ссылка вида
    /login?next=https://зло.example уводила бы человека на чужой сайт сразу
    после успешного входа, и выглядело бы это как часть нашего интерфейса.
    Две косые в начале — тоже внешний адрес (//host/path).
    """
    if not value or not value.startswith("/") or value.startswith("//"):
        return "/"
    return value


@router.get("/login", response_class=HTMLResponse)
async def login_form(
    request: Request, next: str = "", session: AsyncSession = Depends(get_session)
):
    if getattr(request.state, "user", None) is not None:
        return RedirectResponse(_safe_next(next), status_code=303)

    settings = get_settings()
    policy = await auth.load_policy(session)
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "next": _safe_next(next),
            "bot_configured": bool(settings.telegram_bot_token),
            "code_minutes": int(policy.code_ttl.total_seconds() // 60),
        },
    )


@router.post("/login", response_class=HTMLResponse)
async def login_submit(
    request: Request,
    code: str = Form(""),
    next: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    settings = get_settings()
    policy = await auth.load_policy(session)
    target = _safe_next(next)
    ip = client_ip(request)
    fingerprint = device_fingerprint(request)
    agent = request.headers.get("user-agent")

    try:
        user = await auth.redeem_code(
            session, code, ip=ip, user_agent=agent, device_fingerprint=fingerprint
        )
    except auth.AuthError as exc:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "next": target,
                "error": str(exc),
                "bot_configured": bool(settings.telegram_bot_token),
                "code_minutes": int(policy.code_ttl.total_seconds() // 60),
            },
            status_code=400,
        )

    opened = await auth.open_session(
        session, user, ip=ip, user_agent=agent, device_fingerprint=fingerprint
    )

    await audit.record(
        session,
        "auth.login",
        actor=audit.ActorContext(
            user_id=user.id,
            ip=ip,
            user_agent=agent,
            device_fingerprint=fingerprint,
            correlation_id=getattr(request.state, "correlation_id", None),
        ),
        entity_type="user",
        entity_id=user.id,
        meta={"new_device": opened.is_new_device},
    )

    if opened.is_new_device:
        # Уведомление ставится в очередь, а не отправляется здесь: недоступный
        # Telegram не должен превращать успешный вход в ошибку
        await _notify_new_device(user, ip)

    response = RedirectResponse(target, status_code=303)
    response.set_cookie(
        auth.SESSION_COOKIE, opened.token, **auth.cookie_kwargs(policy.session_ttl)
    )
    return response


async def _notify_new_device(user, ip: str | None) -> None:
    """Сообщить в Telegram о входе с незнакомого устройства (§5.3).

    Пока — запись в лог: отправка появится вместе с модулем уведомлений
    (§23, этап Э3). Заглушка оставлена намеренно вызываемой, чтобы точка
    вызова была на месте и её не пришлось искать заново.
    """
    import logging

    logging.getLogger("affax.api.auth").info(
        "Вход с нового устройства: пользователь %s, IP %s", user.id, ip or "неизвестен"
    )


@router.post("/logout")
async def logout(request: Request, session: AsyncSession = Depends(get_session)):
    await audit.record(session, "auth.logout", actor=actor_from(request))
    await auth.close_session(session, request.cookies.get(auth.SESSION_COOKIE))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response
