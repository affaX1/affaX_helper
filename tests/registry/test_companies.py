"""Компании: §8, дедупликация §34, переходы статусов §8.3."""

from __future__ import annotations

import pytest

VALID = {
    "legal_name": 'ООО "Ромашка"',
    "entity_type": "llc",
    "country": "RU",
    "registration_number": "1027700132195",
    "addresses": [
        {"kind": "registered", "country": "RU", "city": "Москва", "street": "Ленина 1"}
    ],
}


def create(client, **overrides):
    return client.post("/api/v1/companies", json={**VALID, **overrides})


def test_company_created_with_normalized_fields(client):
    response = create(client, country="ru", duns="12-345-6789", corporate_email="Boss@X.COM")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["country"] == "RU"
    assert body["duns"] == "123456789"
    assert body["corporate_email"] == "boss@x.com"
    assert body["status"] == "draft"


def test_new_company_starts_as_draft(client):
    """Компания не может появиться сразу активной: §8.3 задаёт путь через
    сбор данных и внутреннюю проверку, и пропускать его нельзя."""
    assert create(client).json()["status"] == "draft"


def test_duplicate_registration_number_rejected(client):
    create(client)
    response = create(client, legal_name="Другое название")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "COMPANY_DUPLICATE"


def test_duplicate_legal_name_in_same_country_rejected(client):
    """§8.5 «компания не создана повторно»: совпадения номера мало —
    одну и ту же компанию заводят и с опечаткой в номере."""
    create(client)
    response = create(client, registration_number="9999999999999")

    assert response.status_code == 409


def test_same_name_in_other_country_allowed(client):
    """Одноимённые юридические лица в разных странах — обычное дело."""
    create(client)
    response = create(
        client,
        country="DE",
        registration_number="HRB 12345",
        addresses=[{"kind": "registered", "country": "DE", "city": "Berlin", "street": "Haupt 1"}],
    )

    assert response.status_code == 201


def test_case_differences_still_count_as_duplicate(client):
    create(client)
    response = create(client, legal_name='ООО "РОМАШКА"', registration_number="777")

    assert response.status_code == 409


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("country", "RUS", "invalid_country_code"),
        ("duns", "12345", "invalid_duns"),
        ("corporate_email", "нет-собаки", "invalid_email"),
        ("entity_type", "кооператив", "unknown_entity_type"),
    ],
)
def test_invalid_field_returns_field_and_reason(client, field, value, reason):
    """§25.3: details указывает поле и машиночитаемую причину — интерфейс
    должен подсветить конкретный ввод, а не показать общий текст."""
    response = create(client, **{field: value})

    assert response.status_code == 400
    details = response.json()["error"]["details"]
    assert details[0]["field"] == field
    assert details[0]["reason"] == reason


# --- переходы статусов ------------------------------------------------------- #


def test_allowed_transition_applied(client):
    company_id = create(client).json()["id"]
    response = client.post(
        f"/api/v1/companies/{company_id}/transitions", json={"status": "data_collection"}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "data_collection"


def test_forbidden_transition_blocked(client):
    """Прыжок draft → active минует внутреннюю проверку, ради которой
    статусы и заведены."""
    company_id = create(client).json()["id"]
    response = client.post(
        f"/api/v1/companies/{company_id}/transitions", json={"status": "active"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "COMPANY_TRANSITION_NOT_ALLOWED"


def test_closed_company_is_final(client):
    company_id = create(client).json()["id"]
    client.post(f"/api/v1/companies/{company_id}/transitions", json={"status": "closed"})
    response = client.post(
        f"/api/v1/companies/{company_id}/transitions", json={"status": "data_collection"}
    )

    assert response.status_code == 409


def test_unknown_status_lists_allowed_values(client):
    company_id = create(client).json()["id"]
    response = client.post(
        f"/api/v1/companies/{company_id}/transitions", json={"status": "активна"}
    )

    assert response.status_code == 400
    assert "draft" in response.json()["error"]["message"]


# --- список и поиск ---------------------------------------------------------- #


def test_list_is_paginated(client):
    for i in range(5):
        create(client, legal_name=f"Компания {i}", registration_number=f"100000000{i}")

    response = client.get("/api/v1/companies", params={"limit": 2})
    body = response.json()

    assert len(body["items"]) == 2
    assert body["page"]["total"] == 5
    assert body["page"]["has_more"] is True


def test_limit_above_maximum_rejected(client):
    """Полная выгрузка в браузер запрещена §40: страница на десять тысяч
    компаний просто не открывается."""
    assert client.get("/api/v1/companies", params={"limit": 100_000}).status_code == 400


def test_search_by_registration_number(client):
    create(client)
    response = client.get("/api/v1/companies", params={"query": "1027700"})

    assert response.json()["page"]["total"] == 1


def test_filter_by_country(client):
    create(client)
    create(
        client,
        country="DE",
        registration_number="HRB 1",
        legal_name="GmbH Blume",
        addresses=[{"kind": "registered", "country": "DE", "city": "Berlin", "street": "Haupt 1"}],
    )

    assert client.get("/api/v1/companies", params={"country": "DE"}).json()["page"]["total"] == 1


def test_missing_company_is_404(client):
    response = client.get("/api/v1/companies/9999")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
