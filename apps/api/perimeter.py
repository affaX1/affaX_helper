"""Периметр: заголовки безопасности, CSRF и ограничение частоты (ТЗ §27.1).

Три middleware, которые по отдельности выглядят формальностью, а вместе
закрывают три разных способа добраться до ключей подписи чужими руками:
чужой скрипт на странице, чужая форма на чужом сайте и перебор.
"""

from __future__ import annotations

import hmac
import secrets
import time
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from apps.api.v1.errors import Forbidden, RateLimited
from packages.core.settings import get_settings

CSRF_COOKIE = "affax_csrf"
CSRF_HEADER = "X-CSRF-Token"
CSRF_FIELD = "csrf_token"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "base-uri 'self'; "
    "object-src 'none'"
)
"""§27.1. `script-src 'self'` без `unsafe-inline` — главная строчка: именно
она превращает найденную XSS из «выполнить что угодно» в «ничего».
`style-src` с unsafe-inline оставлен: шаблоны используют инлайновые стили,
и запрет сломал бы вёрстку, не добавив защиты сопоставимого уровня."""


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Заголовки безопасности и принудительный HTTPS (§27.1)."""

    async def dispatch(self, request: Request, call_next) -> Response:
        settings = get_settings()

        # Редирект на HTTPS до обработки запроса: смысл в том, чтобы cookie
        # сессии не ушла по открытому каналу, а после обработки она уже в
        # ответе
        if settings.is_prod and settings.force_https:
            proto = request.headers.get("x-forwarded-proto", request.url.scheme)
            if proto == "http":
                target = request.url.replace(scheme="https")
                return JSONResponse(
                    {"error": {"code": "HTTPS_REQUIRED", "message": "Требуется HTTPS"}},
                    status_code=307,
                    headers={"Location": str(target)},
                )

        response = await call_next(request)

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"
        )
        if settings.is_prod and settings.force_https:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response


class CsrfMiddleware:
    """Защита от подделки межсайтовых запросов (§27.1).

    Схема double submit: токен лежит и в cookie, и в теле формы либо в
    заголовке. Чужой сайт может заставить браузер отправить запрос с нашей
    cookie, но прочитать её значение и подставить в тело — не может.

    Написано как ASGI-middleware, а не поверх BaseHTTPMiddleware, по
    необходимости: чтобы достать токен из тела формы, тело надо прочитать, а
    прочитанный поток до обработчика уже не доедет — тот получит пустую
    форму. Здесь тело буферизуется и проигрывается заново.

    Ошибка эта не теоретическая: с ней все формы интерфейса молча приходили
    бы на сервер пустыми, а тесты бы не падали — тестовый клиент шлёт токен
    заголовком, и до чтения тела дело не доходит.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        request = Request(scope)

        if request.method in SAFE_METHODS or not settings.csrf_enabled or _csrf_exempt(request):
            await self._pass_through(scope, receive, send, request)
            return

        body = await _read_body(receive)
        submitted = request.headers.get(CSRF_HEADER)
        if submitted is None and _is_form(request):
            submitted = await _token_from_body(scope, body)

        if not _tokens_match(request.cookies.get(CSRF_COOKIE), submitted):
            error = Forbidden("Проверка CSRF не пройдена")
            response = JSONResponse(
                error.envelope(scope.get("state", {}).get("correlation_id")), status_code=403
            )
            await response(scope, _replay(body, receive), send)
            return

        await self._pass_through(scope, _replay(body, receive), send, request)

    async def _pass_through(self, scope, receive, send, request) -> None:
        """Пропустить запрос дальше, выдав токен, если его ещё нет."""
        if request.cookies.get(CSRF_COOKIE):
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        token = secrets.token_urlsafe(32)

        async def send_with_cookie(message):
            if message["type"] == "http.response.start":
                # Токен выдаётся на первый же запрос: форма входа должна
                # иметь его до того, как появится сессия
                response = Response()
                response.set_cookie(
                    CSRF_COOKIE,
                    token,
                    httponly=False,  # его читает форма, поэтому не HttpOnly
                    samesite="strict",
                    secure=settings.is_prod,
                    path="/",
                )
                headers = list(message.get("headers", []))
                headers.append(
                    (b"set-cookie", response.headers["set-cookie"].encode("latin-1"))
                )
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_cookie)


async def _read_body(receive) -> bytes:
    """Собрать тело запроса целиком."""
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        chunks.append(message.get("body", b""))
        if not message.get("more_body"):
            break
    return b"".join(chunks)


def _replay(body: bytes, original=None):
    """Заново отдать прочитанное тело обработчику.

    Первый вызов возвращает буфер, дальше управление передаётся исходному
    каналу. Оба упрощения здесь ломаются: вернуть `http.disconnect` сразу —
    и Starlette решит, что клиент отключился, и оборвёт обработку без
    ответа; возвращать пустые `http.request` бесконечно — и слушатель
    отключения упадёт на неожиданном типе сообщения. Правильно — отдать
    буфер один раз и дальше просто не мешать.
    """
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        if original is not None:
            return await original()
        return {"type": "http.disconnect"}

    return receive


async def _token_from_body(scope, body: bytes) -> str | None:
    """Достать токен из формы, не ломая последующий разбор.

    Разбирается копия тела: multipart парсит сам Starlette, повторять его
    работу вручную значило бы завести второй разбор границ и однажды
    разойтись с первым.
    """
    request = Request(scope, receive=_replay(body))
    try:
        form = await request.form()
    except Exception:  # noqa: BLE001 — битую форму трактуем как отсутствие токена
        return None
    value = form.get(CSRF_FIELD)
    return value if isinstance(value, str) else None


def _tokens_match(cookie_token: str | None, submitted: str | None) -> bool:
    """Сравнение токенов за постоянное время.

    Сравниваются байты, а не строки: `compare_digest` принимает только
    ASCII-строки и на любом другом вводе бросает TypeError — то есть
    подделанный запрос с кириллицей в токене возвращал бы 500 вместо 403 и
    заодно писал бы трассировку в лог на каждую попытку.
    """
    if not cookie_token or not submitted:
        return False
    return hmac.compare_digest(str(cookie_token).encode(), str(submitted).encode())


def _csrf_exempt(request: Request) -> bool:
    """Что не требует токена.

    Служебные пути — очевидно. А вот запросы с `application/json` исключены
    по существу: браузер не может отправить их на чужой домен без preflight,
    то есть подделать такой запрос с чужого сайта нельзя в принципе.

    Формы и multipart проверяются: это как раз «простые запросы», которые
    браузер отправляет межсайтово без спроса, — и загрузка документа по
    такому запросу была бы настоящей уязвимостью.
    """
    if request.url.path.startswith(("/health", "/static")):
        return True
    return request.headers.get("content-type", "").startswith("application/json")


def _is_form(request: Request) -> bool:
    content_type = request.headers.get("content-type", "")
    return content_type.startswith(
        ("application/x-www-form-urlencoded", "multipart/form-data")
    )


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Ограничение частоты запросов (§27.1: 100 чтений и 20 записей в минуту).

    Счётчик в памяти процесса. Это осознанное ограничение: при нескольких
    воркерах лимит станет кратно мягче реального. Переезд в Redis — вопрос
    замены `_Counter`, интерфейс от этого не меняется. Отсутствие лимита
    вовсе было бы хуже: перебор кодов входа ничем не ограничивался бы на
    уровне HTTP.
    """

    def __init__(self, app) -> None:
        super().__init__(app)
        self._reads = _Counter()
        self._writes = _Counter()

    async def dispatch(self, request: Request, call_next) -> Response:
        settings = get_settings()
        if not settings.rate_limit_enabled or _rate_exempt(request.url.path):
            return await call_next(request)

        identity = _identity(request)
        is_write = request.method not in SAFE_METHODS
        counter = self._writes if is_write else self._reads
        limit = (
            settings.rate_limit_write_per_minute
            if is_write
            else settings.rate_limit_read_per_minute
        )

        if counter.hit(identity, limit):
            error = RateLimited(
                f"Не больше {limit} {'изменяющих' if is_write else 'обычных'} "
                "запросов в минуту"
            )
            return JSONResponse(
                error.envelope(getattr(request.state, "correlation_id", None)),
                status_code=429,
                headers={"Retry-After": "60"},
            )
        return await call_next(request)


def _rate_exempt(path: str) -> bool:
    return path.startswith(("/health", "/static"))


def _identity(request: Request) -> str:
    """Кого ограничиваем.

    Сессию, если она есть, иначе IP. По сессии точнее: NAT прячет за одним
    адресом целый офис, и лимит по IP наказал бы всех за одного.
    """
    user = getattr(request.state, "user", None)
    if user is not None:
        return f"user:{user.id}"
    from apps.api.context import client_ip

    return f"ip:{client_ip(request) or 'unknown'}"


class _Counter:
    """Скользящее окно в одну минуту."""

    WINDOW = 60.0

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def hit(self, identity: str, limit: int) -> bool:
        """Зарегистрировать запрос. True — лимит превышен."""
        now = time.monotonic()
        window = self._hits[identity]
        while window and window[0] <= now - self.WINDOW:
            window.popleft()
        if len(window) >= limit:
            return True
        window.append(now)

        # Изредка чистим словарь целиком: без этого он растёт по числу
        # уникальных адресов и живёт до рестарта
        if len(self._hits) > 10_000:
            for key in [k for k, v in self._hits.items() if not v]:
                del self._hits[key]
        return False

    def reset(self) -> None:
        self._hits.clear()
