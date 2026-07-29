"""Люди, полномочия представителей и согласие на обработку (§9, §39)."""

from __future__ import annotations

import pytest

COMPANY = {
    "legal_name": 'ООО "Ромашка"',
    "entity_type": "llc",
    "country": "RU",
    "registration_number": "1027700132195",
}

PERSON = {
    "first_name": "Иван",
    "last_name": "Петров",
    "legal_basis": "contract",
}


@pytest.fixture
def company_id(client):
    return client.post("/api/v1/companies", json=COMPANY).json()["id"]


def create_person(client, **overrides):
    return client.post("/api/v1/people", json={**PERSON, **overrides})


def test_person_created(client):
    response = create_person(client, email="Ivan@Example.COM")

    assert response.status_code == 201, response.text
    assert response.json()["email"] == "ivan@example.com"
    assert response.json()["legal_basis"] == "contract"


def test_person_without_legal_basis_rejected(client):
    """§39.1: без правового основания создание карточки блокируется.

    Это не формальность: хранение паспортных данных без основания и есть то
    нарушение, ради предотвращения которого написан §39.
    """
    payload = {k: v for k, v in PERSON.items() if k != "legal_basis"}
    response = client.post("/api/v1/people", json=payload)

    assert response.status_code == 400


def test_empty_legal_basis_rejected(client):
    response = create_person(client, legal_basis="")

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "legal_basis_required"


def test_unknown_legal_basis_rejected(client):
    response = create_person(client, legal_basis="просто так")

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "unknown_legal_basis"


def test_personal_data_not_copied_into_audit_log(client, db):
    """§4.4 требует минимизировать персональные данные. Дублировать имя и
    дату рождения ещё и в неудаляемый журнал — противоречие этому."""
    from packages.db.models import AuditEvent

    create_person(client, first_name="Иван", last_name="Петров", birth_date="1980-05-01")

    events = db.query(AuditEvent).filter(AuditEvent.event_type == "person.created").all()
    assert events
    dumped = str([e.new_values for e in events])
    assert "Петров" not in dumped
    assert "1980-05-01" not in dumped


# --- полномочия §9.3 --------------------------------------------------------- #


def test_role_assigned_as_pending(client, company_id):
    person_id = create_person(client).json()["id"]
    response = client.post(
        f"/api/v1/people/{person_id}/roles",
        json={
            "company_id": company_id,
            "role": "authorized_representative",
            "valid_from": "2026-01-01",
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["check_status"] == "pending"


def test_role_with_reversed_period_rejected(client, company_id):
    person_id = create_person(client).json()["id"]
    response = client.post(
        f"/api/v1/people/{person_id}/roles",
        json={
            "company_id": company_id,
            "role": "director",
            "valid_from": "2026-05-01",
            "valid_until": "2026-01-01",
        },
    )

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "invalid_period"


def test_role_for_missing_company_rejected(client):
    person_id = create_person(client).json()["id"]
    response = client.post(
        f"/api/v1/people/{person_id}/roles",
        json={"company_id": 9999, "role": "director", "valid_from": "2026-01-01"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "COMPANY_NOT_FOUND"


def test_duplicate_role_rejected(client, company_id):
    person_id = create_person(client).json()["id"]
    payload = {"company_id": company_id, "role": "director", "valid_from": "2026-01-01"}
    client.post(f"/api/v1/people/{person_id}/roles", json=payload)
    response = client.post(f"/api/v1/people/{person_id}/roles", json=payload)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ROLE_DUPLICATE"


def test_authority_cannot_be_confirmed_without_document(client, company_id):
    """Критическая проверка §13.4 опирается на это подтверждение.
    Подтверждение «на словах» сделало бы её бессмысленной."""
    person_id = create_person(client).json()["id"]
    role_id = client.post(
        f"/api/v1/people/{person_id}/roles",
        json={"company_id": company_id, "role": "director", "valid_from": "2026-01-01"},
    ).json()["id"]

    response = client.post(
        f"/api/v1/people/{person_id}/roles/{role_id}/check", json={"check_status": "confirmed"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AUTHORITY_DOCUMENT_REQUIRED"


def test_authority_rejected_without_document_is_allowed(client, company_id):
    """Отклонить полномочия можно и без документа: отказ не создаёт прав."""
    person_id = create_person(client).json()["id"]
    role_id = client.post(
        f"/api/v1/people/{person_id}/roles",
        json={"company_id": company_id, "role": "director", "valid_from": "2026-01-01"},
    ).json()["id"]

    response = client.post(
        f"/api/v1/people/{person_id}/roles/{role_id}/check", json={"check_status": "rejected"}
    )

    assert response.status_code == 200
    assert response.json()["check_status"] == "rejected"


# --- согласие §39.2 ---------------------------------------------------------- #


def test_consent_withdrawal_recorded(client):
    person_id = create_person(client, legal_basis="consent", consent_status="granted").json()["id"]
    response = client.post(f"/api/v1/people/{person_id}/consent-withdrawal")

    assert response.status_code == 200
    assert response.json()["consent_status"] == "withdrawn"


def test_withdrawn_consent_blocks_checks(client, company_id):
    """Отзыв согласия прекращает использование данных в новых верификациях
    (§39.2), но карточку не удаляет — она нужна прошлым snapshot."""
    person_id = create_person(client, legal_basis="consent", consent_status="granted").json()["id"]
    client.post(f"/api/v1/people/{person_id}/consent-withdrawal")

    report = client.post(f"/api/v1/people/{person_id}/run-checks").json()
    consent = next(r for r in report["results"] if r["code"] == "consent")

    assert report["outcome"] == "BLOCKED"
    assert consent["passed"] is False


def test_contract_basis_does_not_require_consent(client):
    """При основании «договор» требовать отдельное согласие значило бы
    блокировать законную обработку."""
    person_id = create_person(client, legal_basis="contract").json()["id"]
    report = client.post(f"/api/v1/people/{person_id}/run-checks").json()
    consent = next(r for r in report["results"] if r["code"] == "consent")

    assert consent["passed"] is True


def test_checks_report_missing_authority(client, company_id):
    person_id = create_person(client).json()["id"]
    report = client.post(
        f"/api/v1/people/{person_id}/run-checks", params={"company_id": company_id}
    ).json()

    authority = next(r for r in report["results"] if r["code"] == "authority")
    assert authority["passed"] is False
    assert report["outcome"] == "BLOCKED"


def test_people_filtered_by_company(client, company_id):
    inside = create_person(client, last_name="Внутри").json()["id"]
    create_person(client, last_name="Снаружи")
    client.post(
        f"/api/v1/people/{inside}/roles",
        json={"company_id": company_id, "role": "director", "valid_from": "2026-01-01"},
    )

    response = client.get("/api/v1/people", params={"company_id": company_id})

    assert response.json()["page"]["total"] == 1
    assert response.json()["items"][0]["last_name"] == "Внутри"
