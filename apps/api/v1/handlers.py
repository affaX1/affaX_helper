"""Превращение исключений в конверт ошибок §25.3.

Регистрируется один раз в main.py. Ради этого бизнес-логика может кидать
доменные исключения (`PermissionDenied`, `ChecklistBlocked`) и ничего не знать
про HTTP: иначе каждый сервис пришлось бы учить возвращать статусы, а слой
API — превращать их обратно в объекты.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from apps.api.context import CORRELATION_HEADER, correlation_id
from apps.api.v1.errors import ApiError, ErrorDetail, ValidationFailed
from packages.security import PermissionDenied

logger = logging.getLogger("affax.api.errors")

_STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "STATE_CONFLICT",
    422: "UNPROCESSABLE",
    429: "RATE_LIMITED",
}


def _respond(request: Request, error: ApiError) -> JSONResponse:
    cid = correlation_id(request)
    return JSONResponse(
        error.envelope(cid),
        status_code=error.status_code,
        headers={CORRELATION_HEADER: cid} if cid else None,
    )


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return _respond(request, exc)

    @app.exception_handler(PermissionDenied)
    async def _denied(request: Request, exc: PermissionDenied) -> JSONResponse:
        # Роль и право уходят в журнал, но не в ответ: перечислять клиенту,
        # какого именно права не хватило, значит описывать ему устройство
        # системы прав (§25.3 — сообщения не раскрывают реализацию).
        logger.info("Отказано в доступе: %s не имеет %s", exc.role.value, exc.permission.value)
        return _respond(request, ApiError("FORBIDDEN", "Недостаточно прав", 403))

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            ErrorDetail(
                field=".".join(str(part) for part in err.get("loc", ()) if part != "body"),
                reason=err.get("type", "invalid"),
            )
            for err in exc.errors()
        ]
        return _respond(request, ValidationFailed(details=details))

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        # Страницы продолжают отдавать HTML: конверт нужен только API.
        if not request.url.path.startswith("/api/"):
            raise exc
        code = _STATUS_CODES.get(exc.status_code, "ERROR")
        message = exc.detail if isinstance(exc.detail, str) else "Ошибка запроса"
        return _respond(request, ApiError(code, message, exc.status_code))

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Текст исключения наружу не идёт: в нём бывают пути на диске и куски
        # SQL. Связь с деталями — через correlation_id в логе.
        logger.exception("Необработанная ошибка [%s]", correlation_id(request))
        return _respond(request, ApiError())
