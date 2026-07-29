"""Права §5.4a на настоящих маршрутах.

Матрица проверена отдельно в tests/security/test_rbac.py. Здесь проверяется
то, что нельзя проверить на матрице: что маршруты действительно её
спрашивают. Право, описанное в таблице, но не подключённое к эндпоинту, —
это открытый доступ с документацией об обратном.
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
PDF = b"%PDF-1.4\n" + b"x" * 200


@pytest.fixture
def company_id(client):
    return client.post("/api/v1/companies", json=COMPANY).json()["id"]


@pytest.mark.parametrize("role", [UserRole.viewer, UserRole.auditor, UserRole.developer])
def test_read_only_roles_cannot_create_company(client, role):
    client.become(role)
    response = client.post("/api/v1/companies", json=COMPANY)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


@pytest.mark.parametrize("role", [UserRole.viewer, UserRole.auditor, UserRole.operator])
def test_registry_is_readable_by_supervising_roles(client, company_id, role):
    client.become(role)

    assert client.get("/api/v1/companies").status_code == 200


def test_developer_cannot_read_registry(client, company_id):
    """§5.4a: у разработчика в строках Companies/People стоит прочерк —
    для сборки приложений юридические данные не нужны."""
    client.become(UserRole.developer)

    assert client.get("/api/v1/companies").status_code == 403
    assert client.get("/api/v1/people").status_code == 403


@pytest.mark.parametrize("role", [UserRole.viewer, UserRole.developer])
def test_roles_without_sensitive_access_cannot_request_download(reauthenticated, role):
    client = reauthenticated
    document_id = client.post(
        "/api/v1/documents",
        params={"type": "passport"},
        files={"file": ("p.pdf", PDF, "application/pdf")},
    ).json()["id"]

    client.become(role)
    response = client.post(f"/api/v1/documents/{document_id}/download-link")

    assert response.status_code == 403


def test_auditor_sees_metadata_but_not_the_file(reauthenticated):
    """§5.4a: у аудитора «только просмотр метаданных». Полный доступ означал
    бы, что проверяющий может выгрузить паспорта, которые проверяет."""
    client = reauthenticated
    document_id = client.post(
        "/api/v1/documents",
        params={"type": "passport"},
        files={"file": ("p.pdf", PDF, "application/pdf")},
    ).json()["id"]

    client.become(UserRole.auditor)

    assert client.get(f"/api/v1/documents/{document_id}").status_code == 200
    assert client.post(f"/api/v1/documents/{document_id}/download-link").status_code == 403


def test_operator_can_run_the_registry(client):
    """Оператор — основная рабочая роль: заводит компании, людей и телефоны."""
    client.become(UserRole.operator)

    assert client.post("/api/v1/companies", json=COMPANY).status_code == 201
    assert client.post(
        "/api/v1/people",
        json={"first_name": "Иван", "last_name": "Петров", "legal_basis": "contract"},
    ).status_code == 201


def test_forbidden_response_does_not_reveal_permission_names(client):
    """§25.3: сообщения не раскрывают внутреннюю реализацию."""
    client.become(UserRole.viewer)
    body = client.post("/api/v1/companies", json=COMPANY).text

    assert "registry" not in body
    assert "viewer" not in body


def test_permissions_are_checked_on_every_request(client, company_id):
    """Скрытая в интерфейсе кнопка защитой не является: повышение прав
    подделкой запроса должно упираться в серверную проверку."""
    client.become(UserRole.viewer)

    for method, path in [
        ("post", "/api/v1/companies"),
        ("patch", f"/api/v1/companies/{company_id}"),
        ("post", f"/api/v1/companies/{company_id}/transitions"),
        ("post", "/api/v1/people"),
        ("post", "/api/v1/phones"),
        ("post", "/api/v1/payment-methods"),
        ("post", "/api/v1/payments"),
    ]:
        response = getattr(client, method)(path, json={})
        assert response.status_code == 403, f"{method.upper()} {path} доступен viewer"


# --- Developer Accounts §5.4a -------------------------------------------------- #

ACCOUNT = {"email": "dev@example.com", "account_type": "individual", "country": "RU"}


@pytest.mark.parametrize("role", [UserRole.viewer, UserRole.auditor])
def test_supervising_roles_see_accounts_but_cannot_move_them(client, role):
    """§5.4a: просмотр — да, переходы статусов — нет."""
    account_id = client.post("/api/v1/developer-accounts", json=ACCOUNT).json()["id"]
    client.become(role)

    assert client.get("/api/v1/developer-accounts").status_code == 200
    assert client.get(f"/api/v1/developer-accounts/{account_id}").status_code == 200
    assert client.post(
        f"/api/v1/developer-accounts/{account_id}/transitions", json={"status": "data_check"}
    ).status_code == 403


def test_developer_sees_no_accounts_until_projects_are_linked(client):
    """§5.4a: разработчику аккаунты видны «ограничено своими проектами».
    Связь проекта с аккаунтом появится в Э4; пока её нет, список пуст —
    это честнее полного доступа."""
    client.post("/api/v1/developer-accounts", json=ACCOUNT)
    client.become(UserRole.developer)

    body = client.get("/api/v1/developer-accounts").json()
    assert body["items"] == []
    assert body["page"]["total"] == 0


def test_developer_cannot_open_a_foreign_account(client):
    account_id = client.post("/api/v1/developer-accounts", json=ACCOUNT).json()["id"]
    client.become(UserRole.developer)

    assert client.get(f"/api/v1/developer-accounts/{account_id}").status_code == 404
    assert client.get(f"/api/v1/developer-accounts/{account_id}/timeline").status_code == 404


def test_only_privileged_roles_create_accounts(client):
    for role, expected in [
        (UserRole.operator, 201),
        (UserRole.viewer, 403),
        (UserRole.developer, 403),
        (UserRole.auditor, 403),
    ]:
        client.become(role)
        response = client.post(
            "/api/v1/developer-accounts",
            json={**ACCOUNT, "email": f"{role.value}@example.com"},
        )
        assert response.status_code == expected, role.value


# --- Verification Cases §5.4a --------------------------------------------------- #


def test_only_privileged_roles_submit_verification(client):
    """§5.4a строка «Verification Cases — запуск и отправка»: super_admin,
    admin и operator. Остальным — нет."""
    account_id = client.post("/api/v1/developer-accounts", json=ACCOUNT).json()["id"]
    case_id = client.post(
        "/api/v1/verification-cases",
        json={"account_id": account_id, "verification_type": "combined"},
    ).json()["id"]

    for role in [UserRole.viewer, UserRole.auditor, UserRole.developer]:
        client.become(role)
        assert client.post(
            f"/api/v1/verification-cases/{case_id}/run-checks"
        ).status_code == 403, role.value
        assert client.post(
            f"/api/v1/verification-cases/{case_id}/submit"
        ).status_code == 403, role.value


def test_auditor_reads_cases_and_snapshots(client):
    """Аудитору кейсы видны: без них проверить процесс невозможно."""
    account_id = client.post("/api/v1/developer-accounts", json=ACCOUNT).json()["id"]
    case_id = client.post(
        "/api/v1/verification-cases",
        json={"account_id": account_id, "verification_type": "combined"},
    ).json()["id"]

    client.become(UserRole.auditor)

    assert client.get("/api/v1/verification-cases").status_code == 200
    assert client.get(f"/api/v1/verification-cases/{case_id}").status_code == 200
