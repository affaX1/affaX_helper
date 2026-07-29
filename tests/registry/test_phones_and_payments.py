"""Телефоны §10 и платёжные методы §11.

Главное, что проверяется: система физически не может сохранить то, что §10.3
и §11.2 запрещают хранить, — SMS-коды, CVV, полный номер карты.
"""

from __future__ import annotations

import pytest

PHONE = {"number": "+7 900 123-45-67", "country": "RU", "type": "sim"}

METHOD = {
    "type": "card",
    "holder_name": "IVAN PETROV",
    "owner_kind": "company",
    "owner_company_id": 1,
    "last4": "4242",
}

COMPANY = {
    "legal_name": 'ООО "Ромашка"',
    "entity_type": "llc",
    "country": "RU",
    "registration_number": "1027700132195",
}


@pytest.fixture
def company_id(client):
    return client.post("/api/v1/companies", json=COMPANY).json()["id"]


# --- телефоны ---------------------------------------------------------------- #


def test_phone_stored_in_e164(client):
    response = client.post("/api/v1/phones", json=PHONE)

    assert response.status_code == 201, response.text
    assert response.json()["number_e164"] == "+79001234567"
    assert response.json()["status"] == "available"


def test_same_number_written_differently_is_duplicate(client):
    """§10.3: один номер — один владелец. Запись с пробелами не должна
    создавать второй экземпляр того же номера."""
    client.post("/api/v1/phones", json=PHONE)
    response = client.post("/api/v1/phones", json={**PHONE, "number": "+79001234567"})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PHONE_DUPLICATE"


def test_assignment_requires_exactly_one_owner(client, company_id):
    phone_id = client.post("/api/v1/phones", json=PHONE).json()["id"]

    both = client.post(
        f"/api/v1/phones/{phone_id}/assignments", json={"person_id": 1, "company_id": company_id}
    )
    neither = client.post(f"/api/v1/phones/{phone_id}/assignments", json={})

    assert both.status_code == 400
    assert neither.status_code == 400


def test_previous_assignment_is_closed_not_deleted(client, company_id):
    """§10.3: старое назначение нельзя удалять — оно объясняет, кому номер
    принадлежал в момент прошлой верификации."""
    phone_id = client.post("/api/v1/phones", json=PHONE).json()["id"]
    client.post(f"/api/v1/phones/{phone_id}/assignments", json={"company_id": company_id})
    response = client.post(
        f"/api/v1/phones/{phone_id}/assignments", json={"company_id": company_id, "purpose": "2FA"}
    )

    assignments = response.json()["assignments"]
    assert len(assignments) == 2
    assert assignments[0]["released_at"] is not None
    assert assignments[1]["released_at"] is None


def test_confirmation_stores_only_the_outcome(client, company_id, db):
    """SMS-код не сохраняется (§10.3): в теле запроса его поля нет, в модели
    тоже. Проверяем, что записан только факт."""
    from packages.db.models import PhoneAssignment

    phone_id = client.post("/api/v1/phones", json=PHONE).json()["id"]
    client.post(f"/api/v1/phones/{phone_id}/assignments", json={"company_id": company_id})
    response = client.post(
        f"/api/v1/phones/{phone_id}/confirmations", json={"succeeded": True, "note": "ok"}
    )

    assert response.json()["status"] == "verified"
    row = db.query(PhoneAssignment).filter(PhoneAssignment.phone_id == phone_id).one()
    assert row.confirmation_succeeded is True
    assert not any("code" in c.name for c in PhoneAssignment.__table__.columns)


def test_failed_confirmation_does_not_mark_verified(client, company_id):
    phone_id = client.post("/api/v1/phones", json=PHONE).json()["id"]
    client.post(f"/api/v1/phones/{phone_id}/assignments", json={"company_id": company_id})
    response = client.post(f"/api/v1/phones/{phone_id}/confirmations", json={"succeeded": False})

    assert response.json()["status"] == "verification_pending"


def test_retired_phone_cannot_be_assigned(client, company_id):
    phone_id = client.post("/api/v1/phones", json=PHONE).json()["id"]
    client.post(f"/api/v1/phones/{phone_id}/transitions", json={"status": "retired"})

    response = client.post(
        f"/api/v1/phones/{phone_id}/assignments", json={"company_id": company_id}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PHONE_NOT_ASSIGNABLE"


def test_invalid_number_rejected(client):
    response = client.post("/api/v1/phones", json={**PHONE, "number": "12345"})

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "invalid_e164"


# --- платёжные методы §11 ----------------------------------------------------- #


def test_payment_method_created_masked(client, company_id):
    response = client.post(
        "/api/v1/payment-methods", json={**METHOD, "owner_company_id": company_id}
    )

    assert response.status_code == 201, response.text
    assert response.json()["last4"] == "4242"
    assert response.json()["masked"] == "•••• 4242"


@pytest.mark.parametrize(
    "forbidden",
    [
        {"cvv": "123"},
        {"cvc": "123"},
        {"pin": "0000"},
        {"card_number": "4111111111111111"},
        {"bank_password": "hunter2"},
    ],
)
def test_forbidden_payment_data_rejected(client, company_id, forbidden):
    """§11.2. Отказ явный, а не тихое отбрасывание: молча отброшенный CVV
    выглядит для вызывающего как успешно сохранённый."""
    response = client.post(
        "/api/v1/payment-methods",
        json={**METHOD, "owner_company_id": company_id, **forbidden},
    )

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "forbidden_payment_data"


def test_full_pan_in_last4_rejected(client, company_id):
    response = client.post(
        "/api/v1/payment-methods",
        json={**METHOD, "owner_company_id": company_id, "last4": "4111 1111 1111 1111"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "full_pan_rejected"


def test_owner_is_required(client):
    """§13.4 сверяет, принадлежит ли платёжный профиль заявителю. Без
    владельца эта проверка невыполнима."""
    response = client.post(
        "/api/v1/payment-methods",
        json={"type": "card", "holder_name": "IVAN", "owner_kind": "company"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "owner_required"


def test_payment_method_model_has_no_forbidden_columns():
    """Проверка на уровне схемы: поля, которого нет, не заполнить по
    недосмотру ни через API, ни через импорт, ни из воркера."""
    from packages.db.models import PaymentMethod

    names = {c.name.lower() for c in PaymentMethod.__table__.columns}
    assert not names & {"pan", "card_number", "cvv", "cvc", "pin", "bank_password"}


# --- платежи §11.3 ------------------------------------------------------------ #


def test_payment_registered(client, company_id):
    method_id = client.post(
        "/api/v1/payment-methods", json={**METHOD, "owner_company_id": company_id}
    ).json()["id"]

    response = client.post(
        "/api/v1/payments",
        json={
            "amount_minor": 2500,
            "currency": "usd",
            "kind": "registration_fee",
            "payment_method_id": method_id,
            "external_transaction_id": "tx-1",
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["currency"] == "USD"
    assert response.json()["amount_minor"] == 2500


def test_double_registration_rejected(client):
    """§30.2: двойной регистрации платежа быть не должно. Повторная отправка
    формы и ретрай очереди случаются регулярно."""
    payload = {
        "amount_minor": 2500,
        "currency": "USD",
        "kind": "registration_fee",
        "external_transaction_id": "tx-42",
    }
    client.post("/api/v1/payments", json=payload)
    response = client.post("/api/v1/payments", json=payload)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PAYMENT_DUPLICATE"


def test_zero_amount_rejected(client):
    response = client.post(
        "/api/v1/payments",
        json={"amount_minor": 0, "currency": "USD", "kind": "registration_fee"},
    )

    assert response.status_code == 400


def test_amount_is_integer_minor_units():
    """Деньги не хранятся в плавающей точке: 0.1 + 0.2 в ней не равно 0.3."""
    from sqlalchemy import Integer

    from packages.db.models import Payment

    assert isinstance(Payment.__table__.c.amount_minor.type, Integer)
