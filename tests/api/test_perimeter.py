"""Периметр §27.1: заголовки, CSRF, ограничение частоты.

Проверяется не «есть ли middleware», а что защита действительно срабатывает:
подделанный межсайтовый запрос отвергается, перебор упирается в лимит, а
заголовки приходят на каждом ответе.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.perimeter import (
    CSP,
    CSRF_COOKIE,
    CSRF_FIELD,
    CSRF_HEADER,
    CsrfMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
)


def build_app(*middleware) -> FastAPI:
    app = FastAPI()
    for item in middleware:
        app.add_middleware(item)

    @app.get("/page")
    async def page():
        return {"ok": True}

    @app.post("/page")
    async def submit():
        return {"ok": True}

    @app.post("/api/v1/thing")
    async def api_thing():
        return {"ok": True}

    @app.get("/health")
    async def health():
        return {"ok": True}

    return app


@pytest.fixture
def headers_client():
    return TestClient(build_app(SecurityHeadersMiddleware), raise_server_exceptions=False)


@pytest.fixture
def csrf_client():
    return TestClient(build_app(CsrfMiddleware), raise_server_exceptions=False)


@pytest.fixture
def limited_client(monkeypatch):
    from packages.core import settings as core_settings

    core_settings.get_settings.cache_clear()
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_READ_PER_MINUTE", "5")
    monkeypatch.setenv("RATE_LIMIT_WRITE_PER_MINUTE", "2")
    client = TestClient(build_app(RateLimitMiddleware), raise_server_exceptions=False)
    yield client
    core_settings.get_settings.cache_clear()


# --- заголовки ------------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("X-Content-Type-Options", "nosniff"),
        ("X-Frame-Options", "DENY"),
        ("Referrer-Policy", "strict-origin-when-cross-origin"),
    ],
)
def test_security_headers_present(headers_client, header, expected):
    assert headers_client.get("/page").headers[header] == expected


def test_csp_forbids_inline_scripts(headers_client):
    """Главная строчка политики: именно запрет inline превращает найденную
    XSS из «выполнить что угодно» в «ничего»."""
    policy = headers_client.get("/page").headers["Content-Security-Policy"]

    assert "script-src 'self'" in policy
    assert "'unsafe-inline'" not in policy.split("style-src")[0]
    assert "frame-ancestors 'none'" in policy
    assert "object-src 'none'" in CSP


def test_hsts_absent_outside_production(headers_client):
    """HSTS на localhost по http сделал бы сайт недоступным до истечения
    max-age — на год."""
    assert "Strict-Transport-Security" not in headers_client.get("/page").headers


# --- CSRF ------------------------------------------------------------------------ #


def test_csrf_token_issued_on_first_request(csrf_client):
    response = csrf_client.get("/page")

    assert CSRF_COOKIE in response.cookies


def test_form_without_token_rejected(csrf_client):
    csrf_client.cookies.set(CSRF_COOKIE, "abc")
    response = csrf_client.post("/page", data={"field": "value"})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


def test_form_with_wrong_token_rejected(csrf_client):
    csrf_client.cookies.set(CSRF_COOKIE, "abc")
    response = csrf_client.post("/page", data={CSRF_FIELD: "другой"})

    assert response.status_code == 403


def test_form_with_matching_token_passes(csrf_client):
    csrf_client.cookies.set(CSRF_COOKIE, "abc")
    response = csrf_client.post("/page", data={CSRF_FIELD: "abc"})

    assert response.status_code == 200


def test_header_token_accepted(csrf_client):
    csrf_client.cookies.set(CSRF_COOKIE, "abc")
    response = csrf_client.post("/page", data={"x": "1"}, headers={CSRF_HEADER: "abc"})

    assert response.status_code == 200


def test_multipart_upload_requires_token(csrf_client):
    """Multipart — «простой запрос», который браузер отправляет межсайтово
    без спроса. Загрузка документа по такому запросу была бы уязвимостью."""
    csrf_client.cookies.set(CSRF_COOKIE, "abc")
    response = csrf_client.post("/page", files={"file": ("a.txt", b"data", "text/plain")})

    assert response.status_code == 403


def test_json_request_is_exempt(csrf_client):
    """Браузер не может отправить JSON на чужой домен без preflight —
    подделать такой запрос с чужого сайта нельзя в принципе."""
    csrf_client.cookies.set(CSRF_COOKIE, "abc")
    response = csrf_client.post("/api/v1/thing", json={"a": 1})

    assert response.status_code == 200


def test_safe_methods_never_blocked(csrf_client):
    assert csrf_client.get("/page").status_code == 200


# --- ограничение частоты --------------------------------------------------------- #


def test_read_limit_enforced(limited_client):
    for _ in range(5):
        assert limited_client.get("/page").status_code == 200

    response = limited_client.get("/page")
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "RATE_LIMITED"


def test_write_limit_is_stricter(limited_client):
    """§27.1 задаёт разные пределы: изменяющих операций меньше."""
    for _ in range(2):
        assert limited_client.post("/api/v1/thing", json={}).status_code == 200

    assert limited_client.post("/api/v1/thing", json={}).status_code == 429


def test_limit_response_tells_when_to_retry(limited_client):
    for _ in range(6):
        response = limited_client.get("/page")

    assert response.headers["Retry-After"] == "60"


def test_health_is_never_limited(limited_client):
    """Проверка живости не должна упираться в лимит: мониторинг опрашивает
    её чаще человека, и его отказ выглядел бы как падение сервиса."""
    for _ in range(20):
        assert limited_client.get("/health").status_code == 200
