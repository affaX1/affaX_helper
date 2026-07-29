"""Формы создания и редактирования (§40).

Формы отправляются так же, как их отправляет браузер: urlencoded или
multipart с токеном в поле, а не в заголовке. Это важно — именно этот путь
однажды оказался сломан, а тесты с токеном в заголовке ничего не замечали.
"""

from __future__ import annotations

import pytest

from packages.db.models import UserRole

CSRF = "test-csrf-token"
PDF = b"%PDF-1.4\n" + b"x" * 200

COMPANY_FORM = {
    "legal_name": 'ООО "Ромашка"',
    "entity_type": "llc",
    "country": "RU",
    "registration_number": "1027700132195",
    "address_country": "RU",
    "address_city": "Москва",
    "address_street": "Ленина 1",
}
PERSON_FORM = {"last_name": "Петров", "first_name": "Иван", "legal_basis": "contract"}


@pytest.fixture
def browser(client):
    """Клиент, ведущий себя как браузер: токен в поле формы, а не в заголовке."""
    from apps.api.perimeter import CSRF_HEADER

    client.headers.pop(CSRF_HEADER, None)

    def submit(url, data=None, files=None, follow=False):
        return client.post(
            url,
            data={**(data or {}), "csrf_token": CSRF},
            files=files,
            follow_redirects=follow,
        )

    client.submit = submit
    return client


# --- формы открываются -------------------------------------------------------- #


@pytest.mark.parametrize(
    "path",
    [
        "/companies/new",
        "/people/new",
        "/phones/new",
        "/payment-methods/new",
        "/developer-accounts/new",
        "/applications/new",
        "/expenses/new",
        "/documents/new",
        "/verification-cases/new",
        "/publishing-cases/new",
    ],
)
def test_form_opens(client, path):
    response = client.get(path)

    assert response.status_code == 200, path
    assert "form-field" in response.text
    assert "csrf_token" in response.text


def test_form_has_russian_labels(client):
    """§40: интерфейс на русском языке в первой версии."""
    body = client.get("/companies/new").text

    assert "Юридическое название" in body
    assert "ООО / LLC" in body


# --- создание ------------------------------------------------------------------ #


def test_company_created_through_form(browser):
    response = browser.submit("/companies/new", COMPANY_FORM)

    assert response.status_code == 303
    assert response.headers["location"] == "/companies/1"
    assert "Ромашка" in browser.get("/companies").text


def test_company_address_saved(browser):
    browser.submit("/companies/new", COMPANY_FORM)
    body = browser.get("/companies/1").text

    assert "Москва" in body
    assert "Ленина 1" in body


def test_person_created_through_form(browser):
    response = browser.submit("/people/new", PERSON_FORM)

    assert response.status_code == 303
    assert "Петров" in browser.get("/people").text


def test_phone_normalized_by_form(browser):
    """Человек вводит номер как привык, хранится он в одном виде."""
    browser.submit(
        "/phones/new", {"number": "+7 (900) 123-45-67", "country": "RU", "type": "sim"}
    )

    assert "+79001234567" in browser.get("/phones").text


def test_expense_amount_converted_to_minor_units(browser, db):
    """Человек вводит «25.00», хранится 2500: деньги не в плавающей точке."""
    from packages.db.models import Expense

    browser.submit(
        "/expenses/new",
        {
            "amount": "25.00",
            "currency": "usd",
            "spent_on": "2026-07-01",
            "category": "registration_fee",
        },
    )

    expense = db.query(Expense).one()
    assert expense.amount_minor == 2500
    assert expense.currency == "USD"


def test_document_uploaded_through_multipart_form(browser):
    browser.submit("/companies/new", COMPANY_FORM)
    response = browser.submit(
        "/documents/new",
        {"type": "registry_extract", "entity_type": "company", "entity_id": "1"},
        files={"file": ("r.pdf", PDF, "application/pdf")},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/companies/1"
    assert "registry_extract" in browser.get("/companies/1").text


def test_checkbox_absent_means_false(browser):
    """Браузер не присылает снятый чекбокс вовсе."""
    browser.submit(
        "/applications/new",
        {"internal_name": "Сказки", "package_name": "com.affax.tales"},
    )

    assert browser.get("/api/v1/applications/1").json()["has_ads"] is False


def test_checkbox_present_means_true(browser):
    browser.submit(
        "/applications/new",
        {"internal_name": "Сказки", "package_name": "com.affax.tales", "has_ads": "1"},
    )

    assert browser.get("/api/v1/applications/1").json()["has_ads"] is True


# --- ошибки не теряют введённое ------------------------------------------------- #


def test_validation_error_keeps_entered_values(browser):
    """Заставлять набирать двадцать полей заново из-за опечатки в одном —
    самый дешёвый способ сделать интерфейс неработоспособным."""
    response = browser.submit("/companies/new", {**COMPANY_FORM, "country": "RUS"})

    assert response.status_code == 400
    assert "Ромашка" in response.text
    assert "1027700132195" in response.text


def test_validation_error_highlights_the_field(browser):
    response = browser.submit("/companies/new", {**COMPANY_FORM, "country": "RUS"})

    assert "has-error" in response.text
    assert "field-error" in response.text


def test_duplicate_shows_domain_message(browser):
    browser.submit("/companies/new", COMPANY_FORM)
    response = browser.submit("/companies/new", COMPANY_FORM)

    assert response.status_code == 400
    assert "уже заведена" in response.text


def test_person_without_legal_basis_blocked(browser):
    """§39.1: без правового основания карточка не создаётся."""
    response = browser.submit("/people/new", {**PERSON_FORM, "legal_basis": ""})

    assert response.status_code == 400
    assert "основани" in response.text.lower()


def test_forbidden_payment_data_rejected_by_form(browser):
    """§11.2: запрещённые поля отвергаются и при отправке формой."""
    response = browser.submit(
        "/payment-methods/new",
        {
            "type": "card",
            "holder_name": "IVAN",
            "owner_kind": "person",
            "owner_person_id": "1",
            "cvv": "123",
        },
    )

    assert response.status_code == 400
    assert "не хранит" in response.text or "11.2" in response.text


# --- редактирование --------------------------------------------------------------- #


def test_company_edit_prefills_current_values(browser):
    browser.submit("/companies/new", COMPANY_FORM)
    body = browser.get("/companies/1/edit").text

    assert 'value="ООО &#34;Ромашка&#34;"' in body or "Ромашка" in body
    assert "1027700132195" in body


def test_company_updated_through_form(browser):
    browser.submit("/companies/new", COMPANY_FORM)
    response = browser.submit(
        "/companies/1/edit", {**COMPANY_FORM, "trading_name": "Ромашка Трейд"}
    )

    assert response.status_code == 303
    assert "Ромашка Трейд" in browser.get("/companies/1").text


def test_edit_change_is_journalled(browser, db):
    """§4.2: изменение не уничтожает прежнее значение."""
    from packages.db.models import AuditEvent

    browser.submit("/companies/new", COMPANY_FORM)
    browser.submit("/companies/1/edit", {**COMPANY_FORM, "tax_number": "7700000000"})
    db.expire_all()

    events = db.query(AuditEvent).filter(AuditEvent.event_type == "company.updated").all()
    assert events
    assert events[0].new_values.get("tax_number") == "7700000000"


# --- CSRF на формах ---------------------------------------------------------------- #


def test_form_without_token_rejected(browser):
    """Форма, отправленная с чужого сайта, не должна проходить."""
    response = browser.post("/companies/new", data=COMPANY_FORM, follow_redirects=False)

    assert response.status_code == 403


def test_form_with_wrong_token_rejected(browser):
    response = browser.post(
        "/companies/new",
        data={**COMPANY_FORM, "csrf_token": "чужой"},
        follow_redirects=False,
    )

    assert response.status_code == 403


def test_multipart_without_token_rejected(browser):
    response = browser.post(
        "/documents/new",
        data={"type": "registry_extract"},
        files={"file": ("r.pdf", PDF, "application/pdf")},
        follow_redirects=False,
    )

    assert response.status_code == 403


# --- права §5.4a ------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("role", "path"),
    [
        (UserRole.viewer, "/companies/new"),
        (UserRole.auditor, "/people/new"),
        (UserRole.developer, "/phones/new"),
        (UserRole.viewer, "/developer-accounts/new"),
        (UserRole.developer, "/publishing-cases/new"),
    ],
)
def test_form_closed_for_role(client, role, path):
    client.become(role)

    assert client.get(path).status_code == 403


def test_operator_can_open_registry_forms(client):
    client.become(UserRole.operator)

    assert client.get("/companies/new").status_code == 200
    assert client.get("/people/new").status_code == 200


def test_developer_can_create_applications(client):
    """§5.4a: «Applications, Builds — создание и запуск сборок» доступно
    разработчику."""
    client.become(UserRole.developer)

    assert client.get("/applications/new").status_code == 200


# --- связи между формами ------------------------------------------------------------ #


def test_company_card_links_to_edit_and_upload(browser):
    browser.submit("/companies/new", COMPANY_FORM)
    body = browser.get("/companies/1").text

    assert "/companies/1/edit" in body
    assert "entity_type=company&amp;entity_id=1" in body or "entity_type=company" in body


def test_document_form_prefills_link_from_card(browser):
    browser.submit("/companies/new", COMPANY_FORM)
    body = browser.get("/documents/new?entity_type=company&entity_id=1").text

    assert 'value="1"' in body
    assert "/companies/1" in body


def test_lists_have_add_button(client):
    for path in ("/companies", "/people", "/phones", "/applications", "/expenses"):
        assert "Добавить" in client.get(path).text, path
