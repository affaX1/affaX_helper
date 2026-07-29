"""Единый формат ошибок §25.3 и correlation ID §25.1.

`code` — контракт: интерфейс различает ситуации по нему, а не по тексту.
Тесты фиксируют именно это, чтобы правка формулировки не оказалась молчаливым
ломающим изменением API.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.context import CORRELATION_HEADER
from apps.api.middleware import CorrelationMiddleware
from apps.api.v1 import handlers
from apps.api.v1.errors import (
    ChecklistBlocked,
    Conflict,
    ErrorDetail,
    NotFound,
    RateLimited,
    StaleVersion,
    ValidationFailed,
)
from packages.db.models import UserRole
from packages.security import Permission, PermissionDenied


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(CorrelationMiddleware)
    handlers.install(app)

    @app.get("/api/v1/boom/{kind}")
    async def boom(kind: str):
        raise {
            "not_found": NotFound(),
            "conflict": Conflict(),
            "stale": StaleVersion(),
            "rate": RateLimited(),
            "denied": PermissionDenied(Permission.registry_edit, UserRole.viewer),
            "blocked": ChecklistBlocked(
                "VERIFICATION_CHECKLIST_BLOCKED",
                "Отправка невозможна: обнаружено критическое несоответствие",
                [ErrorDetail("company.legal_name", "mismatch_with_document")],
            ),
            "validation": ValidationFailed(
                details=[ErrorDetail("country", "unknown_country_code")]
            ),
            "crash": RuntimeError("пароль подписи hunter2 в /var/keystores/app.jks"),
        }[kind]

    @app.get("/api/v1/fine")
    async def fine():
        return {"status": "ok"}

    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("kind", "status", "code"),
    [
        ("not_found", 404, "NOT_FOUND"),
        ("conflict", 409, "STATE_CONFLICT"),
        ("stale", 409, "STALE_VERSION"),
        ("rate", 429, "RATE_LIMITED"),
        ("denied", 403, "FORBIDDEN"),
        ("blocked", 422, "VERIFICATION_CHECKLIST_BLOCKED"),
        ("validation", 400, "VALIDATION_FAILED"),
        ("crash", 500, "INTERNAL_ERROR"),
    ],
)
def test_status_matches_error_class(client, kind, status, code):
    """§25.3: HTTP-статус соответствует классу ошибки. 409 и 422 означают
    разное — конфликт решается перезагрузкой карточки, блокировка checklist
    только исправлением данных."""
    response = client.get(f"/api/v1/boom/{kind}")

    assert response.status_code == status
    assert response.json()["error"]["code"] == code


def test_envelope_has_all_required_fields(client):
    error = client.get("/api/v1/boom/blocked").json()["error"]

    assert set(error) == {"code", "message", "details", "correlation_id"}
    assert error["details"] == [
        {"field": "company.legal_name", "reason": "mismatch_with_document"}
    ]


def test_correlation_id_is_in_body_and_header(client):
    response = client.get("/api/v1/boom/not_found")

    assert response.headers[CORRELATION_HEADER] == response.json()["error"]["correlation_id"]


def test_correlation_id_is_present_on_success_too(client):
    """Иначе разбор жалобы на удачный, но неверный ответ начинается с поиска
    по времени."""
    assert client.get("/api/v1/fine").headers[CORRELATION_HEADER]


def test_client_correlation_id_is_kept(client):
    given = "3f1c2e4a-0000-4000-8000-000000000001"
    response = client.get("/api/v1/fine", headers={CORRELATION_HEADER: given})

    assert response.headers[CORRELATION_HEADER] == given


@pytest.mark.parametrize("garbage", ["not-a-uuid", "", "1; DROP TABLE audit_event", "../../etc"])
def test_garbage_correlation_id_is_replaced(client, garbage):
    """Заголовок клиента попадает в лог и в Audit Log: принимаем его только
    как UUID, иначе туда приедет что угодно."""
    response = client.get("/api/v1/fine", headers={CORRELATION_HEADER: garbage})
    received = response.headers[CORRELATION_HEADER]

    assert received != garbage
    uuid.UUID(received)


def test_internal_error_does_not_leak_details(client):
    """В тексте исключения бывают пути на диске и пароли. Наружу идёт только
    код и correlation_id, по которому событие ищется в логе."""
    body = client.get("/api/v1/boom/crash").text

    assert "hunter2" not in body
    assert "/var/keystores" not in body


def test_permission_denied_does_not_name_the_permission(client):
    """§25.3: сообщения не раскрывают внутреннюю реализацию. Перечислять,
    какого права не хватило, значит описывать устройство системы прав."""
    body = client.get("/api/v1/boom/denied").text

    assert "registry" not in body
    assert "viewer" not in body
