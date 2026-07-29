"""Единый конверт ошибок API (ТЗ §25.3).

Смысл конверта в том, что `code` — стабильный контракт. Клиент различает
ситуации по нему, а не по тексту сообщения: текст переводится и уточняется,
и любая правка формулировки ломала бы разбор ответа на стороне интерфейса.

HTTP-статус выбирается по классу ошибки, а не «всё 400»: 409 и 422 означают
принципиально разное — конфликт состояния можно решить перезагрузкой карточки,
блокировку checklist — только исправлением данных.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ErrorDetail:
    """Одна конкретная причина. `field` — путь в теле запроса."""

    field: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {"field": self.field, "reason": self.reason}


@dataclass
class ApiError(Exception):
    """Базовая ошибка API. Всё, что доходит до клиента, — её потомки."""

    code: str = "INTERNAL_ERROR"
    message: str = "Внутренняя ошибка"
    status_code: int = 500
    details: list[ErrorDetail] = field(default_factory=list)

    def __post_init__(self) -> None:
        Exception.__init__(self, self.message)

    def envelope(self, correlation_id: str | None) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": [d.as_dict() for d in self.details],
                "correlation_id": correlation_id,
            }
        }


class ValidationFailed(ApiError):
    def __init__(self, message: str = "Данные не прошли проверку", details=None) -> None:
        super().__init__("VALIDATION_FAILED", message, 400, list(details or []))


class Unauthorized(ApiError):
    def __init__(self, message: str = "Требуется вход") -> None:
        super().__init__("UNAUTHORIZED", message, 401)


class ReauthRequired(ApiError):
    """Отдельный код, а не общий 403: интерфейс должен показать форму
    повторного подтверждения, а не сообщение «нет прав» (§5.3)."""

    def __init__(self, message: str = "Подтвердите личность повторно") -> None:
        super().__init__("REAUTH_REQUIRED", message, 401)


class Forbidden(ApiError):
    def __init__(self, message: str = "Недостаточно прав") -> None:
        super().__init__("FORBIDDEN", message, 403)


class NotFound(ApiError):
    def __init__(self, message: str = "Не найдено") -> None:
        super().__init__("NOT_FOUND", message, 404)


class Conflict(ApiError):
    """Состояние объекта изменилось: запрещённый переход статуса или
    устаревшая версия при optimistic locking (§25.1)."""

    def __init__(self, code: str = "STATE_CONFLICT", message: str = "Конфликт состояния") -> None:
        super().__init__(code, message, 409)


class StaleVersion(Conflict):
    def __init__(self) -> None:
        super().__init__(
            "STALE_VERSION",
            "Карточку изменили, пока вы её редактировали. Обновите страницу.",
        )


class ChecklistBlocked(ApiError):
    """422 по ТЗ §25.3: данные синтаксически верны, но действие запрещено
    критическим несоответствием (§13.4, §17.5)."""

    def __init__(self, code: str, message: str, details=None) -> None:
        super().__init__(code, message, 422, list(details or []))


class RateLimited(ApiError):
    def __init__(self, message: str = "Слишком много запросов") -> None:
        super().__init__("RATE_LIMITED", message, 429)
