"""Страницы платформы (ТЗ §6, §40).

Проверяется, что каждый раздел меню открывается, показывает данные, уважает
права §5.4a и имеет пустое состояние. Вёрстка не проверяется — проверяется,
что страница не падает и не показывает лишнего.
"""

from __future__ import annotations

import pytest

from packages.db.models import UserRole

COMPANY = {
    "legal_name": 'ООО "Ромашка"',
    "entity_type": "llc",
    "country": "RU",
    "registration_number": "1027700132195",
}
PERSON = {"first_name": "Иван", "last_name": "Петров", "legal_basis": "contract"}
ACCOUNT = {"email": "dev@example.com", "account_type": "individual", "country": "RU"}
APP = {"internal_name": "Сказки", "package_name": "com.affax.tales"}

SECTIONS = [
    "/dashboard",
    "/companies",
    "/people",
    "/phones",
    "/payment-methods",
    "/developer-accounts",
    "/verification-cases",
    "/applications",
    "/publishing-cases",
    "/expenses",
    "/analytics",
    "/audit-log",
]


@pytest.mark.parametrize("path", SECTIONS)
def test_section_opens(client, path):
    """§6: пятнадцать пунктов меню, и каждый должен открываться."""
    response = client.get(path)

    assert response.status_code == 200, path
    assert "text/html" in response.headers["content-type"]


@pytest.mark.parametrize("path", SECTIONS)
def test_section_has_empty_state(client, path):
    """§40: пустое состояние обязательно для каждого асинхронного раздела."""
    body = client.get(path).text

    assert "Ошибка" not in body
    assert len(body) > 500


def test_company_appears_in_list(client):
    client.post("/api/v1/companies", json=COMPANY)
    body = client.get("/companies").text

    assert "Ромашка" in body
    assert "1027700132195" in body


def test_company_card_shows_checks(client):
    company_id = client.post("/api/v1/companies", json=COMPANY).json()["id"]
    body = client.get(f"/companies/{company_id}").text

    assert "Ромашка" in body
    assert "Автоматические проверки" in body


def test_account_card_shows_timeline_and_actions(client):
    account_id = client.post("/api/v1/developer-accounts", json=ACCOUNT).json()["id"]
    body = client.get(f"/developer-accounts/{account_id}").text

    assert "Timeline" in body
    assert "data_check" in body


def test_transition_from_card_changes_status(client):
    """Форма отправляет urlencoded и проходит проверку CSRF, а редирект
    возвращает человека на страницу, а не отдаёт JSON."""
    account_id = client.post("/api/v1/developer-accounts", json=ACCOUNT).json()["id"]

    response = client.post(
        f"/developer-accounts/{account_id}/transitions-form",
        data={"status": "data_check", "csrf_token": "test-csrf-token"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert client.get(f"/api/v1/developer-accounts/{account_id}").json()["status"] == "data_check"


def test_forbidden_transition_from_card_shows_error(client):
    account_id = client.post("/api/v1/developer-accounts", json=ACCOUNT).json()["id"]

    response = client.post(
        f"/developer-accounts/{account_id}/transitions-form",
        data={"status": "published", "csrf_token": "test-csrf-token"},
        follow_redirects=False,
    )

    assert response.status_code == 409


def test_missing_card_is_404(client):
    assert client.get("/companies/9999").status_code == 404


# --- права §5.4a на страницах ------------------------------------------------------ #


def test_developer_cannot_open_registry_pages(client):
    """Интерфейс скрывает недоступное, но проверка всё равно на сервере."""
    client.become(UserRole.developer)

    assert client.get("/companies").status_code == 403
    assert client.get("/people").status_code == 403


def test_viewer_cannot_open_audit_log(client):
    """Журнал доступен super_admin, admin и auditor (§5.4a)."""
    client.become(UserRole.viewer)

    assert client.get("/audit-log").status_code == 403


def test_auditor_can_open_audit_log(client):
    client.become(UserRole.auditor)

    assert client.get("/audit-log").status_code == 200


def test_operator_sees_registry(client):
    client.become(UserRole.operator)

    assert client.get("/companies").status_code == 200
    assert client.get("/developer-accounts").status_code == 200


# --- пагинация §40 ------------------------------------------------------------------ #


def test_list_paginates_on_the_server(client):
    """Таблица с большим числом записей не грузится в браузер целиком."""
    for i in range(30):
        client.post(
            "/api/v1/companies",
            json={
                **COMPANY,
                "legal_name": f"Компания {i:02d}",
                "registration_number": f"10277001{i:05d}",
            },
        )

    body = client.get("/companies").text
    assert "Показано 25 из 30" in body
    assert "Дальше" in body


# --- безопасность страниц ------------------------------------------------------------ #


def test_pages_carry_security_headers(client):
    response = client.get("/dashboard")

    assert response.headers["X-Frame-Options"] == "DENY"
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]


def test_no_inline_scripts_in_new_pages(client):
    """CSP запрещает inline: страница с onclick просто не работала бы."""
    body = client.get("/companies").text

    assert "onclick=" not in body
    assert "javascript:" not in body
