"""Applications §14–§16, Publishing §17, Expenses §20, Analytics §21 через API."""

from __future__ import annotations

import pytest

APP = {
    "internal_name": "Сказки",
    "package_name": "com.affax.tales",
    "privacy_policy_url": "https://example.com/privacy",
    "target_audience": "adults",
}
ACCOUNT = {"email": "dev@example.com", "account_type": "individual", "country": "RU"}

TO_PUBLISHING = [
    "data_check",
    "ready_for_registration",
    "registration_started",
    "payment_pending",
    "payment_completed",
    "verification_pending",
    "verified",
    "publishing_enabled",
]


@pytest.fixture
def account_id(client):
    account_id = client.post("/api/v1/developer-accounts", json=ACCOUNT).json()["id"]
    for status in TO_PUBLISHING:
        client.post(
            f"/api/v1/developer-accounts/{account_id}/transitions", json={"status": status}
        )
    return account_id


@pytest.fixture
def app_id(client, account_id):
    return client.post(
        "/api/v1/applications", json={**APP, "developer_account_id": account_id}
    ).json()["id"]


# --- приложения §14 ------------------------------------------------------------- #


def test_application_created(client, account_id):
    response = client.post(
        "/api/v1/applications", json={**APP, "developer_account_id": account_id}
    )

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "idea"


def test_duplicate_package_name_rejected(client):
    """В Google Play package name занимается навсегда — второе приложение с
    тем же именем существовать не может."""
    client.post("/api/v1/applications", json=APP)
    response = client.post("/api/v1/applications", json={**APP, "internal_name": "Другое"})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "APPLICATION_DUPLICATE"


def test_package_name_cannot_be_changed(client, app_id):
    """Смена package name означает другое приложение, а не переименование."""
    response = client.patch(
        f"/api/v1/applications/{app_id}", json={**APP, "package_name": "com.other.app"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PACKAGE_NAME_IMMUTABLE"


def test_invalid_package_name_rejected(client):
    response = client.post("/api/v1/applications", json={**APP, "package_name": "не пакет"})

    assert response.status_code == 400


def test_forbidden_application_transition(client, app_id):
    response = client.post(
        f"/api/v1/applications/{app_id}/transitions", json={"status": "published"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "APPLICATION_TRANSITION_NOT_ALLOWED"


# --- версии §15.1 ---------------------------------------------------------------- #


def test_version_code_increments_from_maximum(client, app_id):
    """От максимума, а не от количества: пропущенный номер не должен
    приводить к повтору, который Google Play не примет."""
    client.post(f"/api/v1/applications/{app_id}/versions", json={"version_name": "1.0.0"})
    client.post(
        f"/api/v1/applications/{app_id}/versions",
        json={"version_name": "1.1.0", "version_code": 10},
    )
    response = client.post(
        f"/api/v1/applications/{app_id}/versions", json={"version_name": "1.2.0"}
    )

    assert response.json()["version_code"] == 11


def test_duplicate_version_code_rejected(client, app_id):
    client.post(
        f"/api/v1/applications/{app_id}/versions",
        json={"version_name": "1.0.0", "version_code": 3},
    )
    response = client.post(
        f"/api/v1/applications/{app_id}/versions",
        json={"version_name": "1.0.1", "version_code": 3},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERSION_CODE_TAKEN"


@pytest.mark.parametrize("bad", ["v1.0", "1", "1.0-beta", "первая"])
def test_invalid_version_name_rejected(client, app_id, bad):
    """version_name виден пользователю в магазине — «v1.0-beta final» там
    выглядит именно так, как написано."""
    response = client.post(
        f"/api/v1/applications/{app_id}/versions", json={"version_name": bad}
    )

    assert response.status_code == 400


# --- листинг §14.3 --------------------------------------------------------------- #


def test_listing_limits_enforced(client, app_id):
    """Лимиты Google Play проверяются здесь, чтобы невалидное значение не
    доехало до Play и не вернулось оттуда отказом."""
    response = client.put(
        f"/api/v1/applications/{app_id}/localizations",
        json={
            "locale": "ru-RU",
            "title": "х" * 31,
            "short_description": "коротко",
            "full_description": "подробно",
        },
    )

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "too_long"


def test_listing_saved_and_replaced(client, app_id):
    for title in ("Сказки", "Сказки 2"):
        client.put(
            f"/api/v1/applications/{app_id}/localizations",
            json={
                "locale": "ru-RU",
                "title": title,
                "short_description": "коротко",
                "full_description": "подробно",
            },
        )

    body = client.get(f"/api/v1/applications/{app_id}").json()
    assert len(body["localizations"]) == 1
    assert body["localizations"][0]["title"] == "Сказки 2"


def test_data_safety_declaration_updates_application(client, app_id):
    """Два источника правды разошлись бы: checklist §17.5 смотрит в карточку."""
    client.put(
        f"/api/v1/applications/{app_id}/declarations",
        json={"kind": "data_safety", "state": "completed"},
    )

    assert client.get(f"/api/v1/applications/{app_id}").json()["data_safety_status"] == "completed"


# --- ключи подписи §16 ------------------------------------------------------------ #


def test_signing_key_history_kept(client):
    """§16.2: история ключей на один package name."""
    first = client.post(
        "/api/v1/signing-keys",
        json={"package_name": "com.affax.tales", "alias": "upload", "source": "generated"},
    ).json()
    second = client.post(
        "/api/v1/signing-keys",
        json={"package_name": "com.affax.tales", "alias": "upload2", "source": "imported"},
    ).json()

    history = client.get(
        "/api/v1/signing-keys", params={"package_name": "com.affax.tales"}
    ).json()["items"]

    assert len(history) == 2
    assert history[0]["id"] == first["id"]
    assert history[0]["status"] == "rotated"
    assert history[0]["replaced_by_id"] == second["id"]
    assert history[1]["status"] == "active"


def test_vault_reference_not_exposed(client):
    """Ссылка на vault наружу не выводится: по ней всё равно нужен доступ к
    хранилищу, а в списке она только повышает риск."""
    body = client.post(
        "/api/v1/signing-keys",
        json={
            "package_name": "com.affax.tales",
            "alias": "upload",
            "source": "generated",
            "vault_ref": "vault://keys/1",
        },
    ).json()

    assert body["has_vault_ref"] is True
    assert "vault_ref" not in body


# --- публикации §17 ---------------------------------------------------------------- #


@pytest.fixture
def ready_publication(client, account_id, app_id):
    """Публикация, у которой всё заполнено, кроме ручных подтверждений."""
    version_id = client.post(
        f"/api/v1/applications/{app_id}/versions", json={"version_name": "1.0.0"}
    ).json()["id"]

    client.put(
        f"/api/v1/applications/{app_id}/localizations",
        json={
            "locale": "ru-RU",
            "title": "Сказки",
            "short_description": "коротко",
            "full_description": "подробно",
        },
    )
    for kind in ("app_access", "ads", "content_rating", "target_audience", "data_safety"):
        client.put(
            f"/api/v1/applications/{app_id}/declarations",
            json={"kind": kind, "state": "completed"},
        )
    for kind in ("icon", "phone_screenshot"):
        client.post(f"/api/v1/applications/{app_id}/assets", json={"kind": kind})
    client.post(
        f"/api/v1/applications/{app_id}/versions/{version_id}/qa", json={"qa_status": "passed"}
    )

    case_id = client.post(
        "/api/v1/publishing-cases",
        json={
            "application_id": app_id,
            "application_version_id": version_id,
            "developer_account_id": account_id,
            "track": "internal_testing",
        },
    ).json()["id"]
    return {"case_id": case_id, "app_id": app_id, "version_id": version_id}


def test_publishing_case_created(client, ready_publication):
    body = client.get(f"/api/v1/publishing-cases/{ready_publication['case_id']}").json()

    assert body["status"] == "draft"
    assert body["track"] == "internal_testing"


def test_same_version_and_track_rejected(client, account_id, ready_publication):
    response = client.post(
        "/api/v1/publishing-cases",
        json={
            "application_id": ready_publication["app_id"],
            "application_version_id": ready_publication["version_id"],
            "developer_account_id": account_id,
            "track": "internal_testing",
        },
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PUBLISHING_DUPLICATE"


def test_submit_blocked_without_manual_confirmations(client, ready_publication):
    """§4.5 — блокировка, а не предупреждение."""
    response = client.post(
        f"/api/v1/publishing-cases/{ready_publication['case_id']}/submit"
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "PUBLISHING_CHECKLIST_BLOCKED"


def test_submit_succeeds_after_confirmations(client, ready_publication):
    case_id = ready_publication["case_id"]
    client.post(
        f"/api/v1/publishing-cases/{case_id}/manual-confirmations",
        json={
            "codes": [
                "screenshots_match_app",
                "tested_on_devices",
                "no_open_critical_bugs",
                "review_response_plan",
            ]
        },
    )
    # Артефакт и ключ подписи обязательны — без них checklist блокирует
    response = client.post(f"/api/v1/publishing-cases/{case_id}/run-checks").json()
    blocking = {r["code"] for r in response["results"] if r["blocks"]}

    assert blocking == {"aab_built", "artifact_hash_recorded", "signature_matches_previous"}


def test_status_transition_rules(client, ready_publication):
    case_id = ready_publication["case_id"]
    response = client.post(
        f"/api/v1/publishing-cases/{case_id}/transitions", json={"status": "published"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PUBLISHING_TRANSITION_NOT_ALLOWED"


def test_rejection_requires_policy_category(client, ready_publication, db):
    """§21.3 не покажет, какие проблемы повторяются, без категории."""
    from packages.db.models import PublishingCase, PublishingStatus

    case_id = ready_publication["case_id"]
    case = db.query(PublishingCase).filter(PublishingCase.id == case_id).one()
    case.status = PublishingStatus.submitted
    db.commit()

    response = client.post(
        f"/api/v1/publishing-cases/{case_id}/result",
        json={"outcome": "rejected", "google_message": "Не приняли"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "category_required"


def test_rejection_creates_policy_issue(client, ready_publication, db):
    """Одна отправка может собрать несколько претензий, а одна претензия —
    повторяться из версии в версию (§21.3)."""
    from packages.db.models import PublishingCase, PublishingStatus

    case_id = ready_publication["case_id"]
    case = db.query(PublishingCase).filter(PublishingCase.id == case_id).one()
    case.status = PublishingStatus.submitted
    db.commit()

    response = client.post(
        f"/api/v1/publishing-cases/{case_id}/result",
        json={
            "outcome": "rejected",
            "policy_category": "data_safety",
            "google_message": "Data Safety не соответствует",
        },
    )

    assert response.status_code == 200
    issues = response.json()["policy_issues"]
    assert len(issues) == 1
    assert issues[0]["category"] == "data_safety"


# --- расходы §20 и аналитика §21 ---------------------------------------------------- #


def test_expense_recorded(client):
    response = client.post(
        "/api/v1/expenses",
        json={
            "amount_minor": 2500,
            "currency": "usd",
            "spent_on": "2026-07-01",
            "category": "registration_fee",
        },
    )

    assert response.status_code == 201
    assert response.json()["currency"] == "USD"


def test_unknown_expense_category_rejected(client):
    """Свободная категория превращает отчёт §21.4 в набор синонимов."""
    response = client.post(
        "/api/v1/expenses",
        json={
            "amount_minor": 100,
            "currency": "USD",
            "spent_on": "2026-07-01",
            "category": "всякое",
        },
    )

    assert response.status_code == 400


def test_analytics_reports_sample_size(client):
    """§21.5: процент без числа наблюдений — та самая ошибка интерпретации,
    о которой предупреждает ТЗ."""
    body = client.get("/api/v1/analytics/verification").json()

    assert "sample_size" in body["approval_rate"]
    assert "small_sample" in body["approval_rate"]
    assert "методолог" in body["methodology_note"].lower() or "корреляц" in body[
        "methodology_note"
    ].lower()


def test_small_sample_flagged(client, account_id):
    """Одна попытка — не статистика, и интерфейс обязан это показать."""
    case_id = client.post(
        "/api/v1/verification-cases",
        json={"account_id": account_id, "verification_type": "identity"},
    ).json()["id"]
    assert case_id

    body = client.get("/api/v1/analytics/verification").json()
    assert body["approval_rate"]["small_sample"] is True


def test_dashboard_returns_all_sections(client):
    body = client.get("/api/v1/dashboard").json()

    assert "counts" in body
    assert "attention" in body
    assert "recent_events" in body
    assert body["counts"]["developer_accounts"] >= 0


def test_finance_does_not_mix_currencies(client):
    """Складывать рубли с долларами без курса нельзя, а курс — отдельная
    сущность, которой в ТЗ нет."""
    for currency in ("USD", "EUR"):
        client.post(
            "/api/v1/expenses",
            json={
                "amount_minor": 1000,
                "currency": currency,
                "spent_on": "2026-07-01",
                "category": "development",
            },
        )

    body = client.get("/api/v1/analytics/finance").json()
    currencies = {row["currency"] for row in body["by_category"]}

    assert currencies == {"USD", "EUR"}


# --- поиск §22 ---------------------------------------------------------------------- #


def test_search_finds_across_sections(client, app_id):
    body = client.get("/api/v1/search", params={"q": "tales"}).json()

    assert "applications" in body["results"]


def test_search_ignores_short_queries(client):
    assert client.get("/api/v1/search", params={"q": "a"}).json()["results"] == {}


def test_search_does_not_index_sensitive_fields(client, app_id):
    """§22: чувствительные поля не индексируются — поиск не должен
    становиться способом обойти разграничение доступа."""
    client.post(
        "/api/v1/signing-keys",
        json={
            "package_name": "com.affax.tales",
            "alias": "upload",
            "source": "generated",
            "vault_ref": "vault://secret/xyz",
        },
    )

    body = client.get("/api/v1/search", params={"q": "vault"}).json()
    assert body["results"] == {}
