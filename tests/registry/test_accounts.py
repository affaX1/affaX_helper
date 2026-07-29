"""Developer Accounts через API: §12, Timeline §18."""

from __future__ import annotations

import pytest

COMPANY = {
    "legal_name": 'ООО "Ромашка"',
    "entity_type": "llc",
    "country": "RU",
    "registration_number": "1027700132195",
}
PERSON = {"first_name": "Иван", "last_name": "Петров", "legal_basis": "contract"}
ACCOUNT = {"email": "dev@example.com", "account_type": "individual", "country": "RU"}

# Путь до publishing_enabled по §12.5. Пригодится всюду, где нужен «живой»
# аккаунт: короче него довести карточку до рабочего состояния нельзя, и это
# ровно то, что машина состояний и обеспечивает.
FULL_PATH = [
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
def company_id(client):
    return client.post("/api/v1/companies", json=COMPANY).json()["id"]


def create(client, **overrides):
    return client.post("/api/v1/developer-accounts", json={**ACCOUNT, **overrides})


def walk(client, account_id, path=FULL_PATH):
    for status in path:
        response = client.post(
            f"/api/v1/developer-accounts/{account_id}/transitions", json={"status": status}
        )
        assert response.status_code == 200, f"{status}: {response.text}"
    return response


# --- создание ------------------------------------------------------------------ #


def test_account_created_as_draft(client):
    response = create(client)

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "draft"
    assert response.json()["email"] == "dev@example.com"


def test_organization_requires_company(client):
    """Аккаунт организации без юридического лица не отвечает на первый же
    вопрос §3 — кому он юридически принадлежит."""
    response = create(client, account_type="organization")

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "company_required"


def test_organization_with_company_created(client, company_id):
    response = create(client, account_type="organization", company_id=company_id)

    assert response.status_code == 201


def test_duplicate_email_rejected(client):
    """Один почтовый ящик — один аккаунт Google. Две карточки на него
    разошлись бы по статусам, и стало бы неясно, какая описывает
    действительность."""
    create(client)
    response = create(client, email="DEV@example.com")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ACCOUNT_DUPLICATE"


def test_representative_must_have_role_in_company(client, company_id):
    """Иначе критическая проверка §13.4 «представитель имеет подтверждённые
    полномочия» окажется без предмета проверки."""
    person_id = client.post("/api/v1/people", json=PERSON).json()["id"]
    response = create(
        client,
        account_type="organization",
        company_id=company_id,
        representative_person_id=person_id,
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "REPRESENTATIVE_NOT_LINKED"


def test_representative_with_role_accepted(client, company_id):
    person_id = client.post("/api/v1/people", json=PERSON).json()["id"]
    client.post(
        f"/api/v1/people/{person_id}/roles",
        json={
            "company_id": company_id,
            "role": "authorized_representative",
            "valid_from": "2026-01-01",
        },
    )

    response = create(
        client,
        account_type="organization",
        company_id=company_id,
        representative_person_id=person_id,
    )

    assert response.status_code == 201


def test_unknown_company_rejected(client):
    response = create(client, account_type="organization", company_id=9999)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "COMPANY_NOT_FOUND"


# --- переходы §12.5 ------------------------------------------------------------ #


def test_full_lifecycle(client):
    account_id = create(client).json()["id"]
    response = walk(client, account_id)

    assert response.json()["status"] == "publishing_enabled"


def test_forbidden_transition_returns_409(client):
    account_id = create(client).json()["id"]
    response = client.post(
        f"/api/v1/developer-accounts/{account_id}/transitions",
        json={"status": "publishing_enabled"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ACCOUNT_TRANSITION_NOT_ALLOWED"


def test_patch_cannot_change_status(client):
    """PATCH карточки статус не меняет: произвольная запись в поле обошла бы
    граф переходов, ради которого он и заведён."""
    account_id = create(client).json()["id"]
    response = client.patch(
        f"/api/v1/developer-accounts/{account_id}",
        json={**ACCOUNT, "status": "publishing_enabled"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "draft"


def test_response_lists_available_transitions(client):
    """Интерфейс не должен показывать заведомо недоступные команды."""
    account_id = create(client).json()["id"]
    body = client.get(f"/api/v1/developer-accounts/{account_id}").json()

    assert body["allowed_transitions"] == ["closed", "data_check"]


def test_stage_dates_filled_by_transitions(client):
    """§12.1: даты этапов проставляются переходом, а не формой."""
    account_id = create(client).json()["id"]
    body = walk(client, account_id).json()

    assert body["registration_started_at"] is not None
    assert body["paid_at"] is not None
    assert body["account_created_at"] is not None
    assert body["activated_at"] is not None


def test_stage_date_is_not_overwritten_on_second_pass(client):
    """После апелляции аккаунт снова проходит publishing_enabled — дата
    активации при этом обязана остаться первой."""
    account_id = create(client).json()["id"]
    first = walk(client, account_id).json()["activated_at"]

    walk(client, account_id, ["suspended", "appeal_pending", "reinstated", "publishing_enabled"])
    again = client.get(f"/api/v1/developer-accounts/{account_id}").json()

    assert again["activated_at"] == first


def test_terminated_account_is_frozen(client):
    account_id = create(client).json()["id"]
    walk(client, account_id, [*FULL_PATH, "suspended", "appeal_pending", "terminated"])

    for status in ["publishing_enabled", "closed", "data_check", "reinstated"]:
        response = client.post(
            f"/api/v1/developer-accounts/{account_id}/transitions", json={"status": status}
        )
        assert response.status_code == 409, status


def test_unknown_status_lists_allowed_values(client):
    account_id = create(client).json()["id"]
    response = client.post(
        f"/api/v1/developer-accounts/{account_id}/transitions", json={"status": "готов"}
    )

    assert response.status_code == 400
    assert "draft" in response.json()["error"]["message"]


# --- доступ и 2FA §12.2 --------------------------------------------------------- #


def test_access_metadata_stored_without_secrets(client):
    account_id = create(client).json()["id"]
    response = client.put(
        f"/api/v1/developer-accounts/{account_id}/access",
        json={
            "two_factor_type": "totp",
            "access_state": "available",
            "secret_vault_ref": "vault://accounts/1/totp",
        },
    )

    access = response.json()["access"]
    assert access["two_factor_type"] == "totp"
    assert access["has_secret_ref"] is True
    # Сама ссылка наружу не выводится — по ней всё равно нужен доступ к vault,
    # а в списках она только мешает
    assert "secret_vault_ref" not in access


def test_access_model_has_no_secret_columns():
    """§4.4 и §12.2: TOTP seed и резервные коды не хранятся в обычной базе.
    Поля, которого нет, не заполнить ни через API, ни импортом."""
    from packages.db.models import DeveloperAccountAccess

    names = {c.name.lower() for c in DeveloperAccountAccess.__table__.columns}
    forbidden = {"password", "totp_seed", "seed", "recovery_codes", "secret"}
    assert not names & forbidden


def test_account_model_has_no_secret_columns():
    from packages.db.models import DeveloperAccount

    names = {c.name.lower() for c in DeveloperAccount.__table__.columns}
    assert not names & {"password", "totp_seed", "recovery_codes"}


# --- рабочее окружение §12.3 ---------------------------------------------------- #


def test_environment_replaces_previous_without_deleting(client):
    account_id = create(client).json()["id"]
    client.post(
        f"/api/v1/developer-accounts/{account_id}/environments",
        json={"device": "MacBook", "browser": "Chrome"},
    )
    response = client.post(
        f"/api/v1/developer-accounts/{account_id}/environments",
        json={"device": "ThinkPad", "change_reason": "смена ноутбука"},
    )

    environments = response.json()["environments"]
    assert len(environments) == 2
    assert environments[0]["is_current"] is False
    assert environments[1]["is_current"] is True


# --- Timeline §18 --------------------------------------------------------------- #


def test_timeline_starts_with_creation(client):
    account_id = create(client).json()["id"]
    items = client.get(f"/api/v1/developer-accounts/{account_id}/timeline").json()["items"]

    assert items[0]["kind"] == "status"
    assert items[0]["to"] == "draft"


def test_timeline_records_every_transition(client):
    account_id = create(client).json()["id"]
    walk(client, account_id)

    items = client.get(f"/api/v1/developer-accounts/{account_id}/timeline").json()["items"]
    statuses = [i["to"] for i in items if i["kind"] == "status"]

    assert statuses == ["draft", *FULL_PATH]


def test_timeline_keeps_reason(client):
    account_id = create(client).json()["id"]
    client.post(
        f"/api/v1/developer-accounts/{account_id}/transitions",
        json={"status": "data_check", "reason": "получили устав"},
    )

    items = client.get(f"/api/v1/developer-accounts/{account_id}/timeline").json()["items"]
    assert any(i.get("reason") == "получили устав" for i in items)


def test_timeline_includes_actions_not_only_statuses(client):
    account_id = create(client).json()["id"]
    client.put(
        f"/api/v1/developer-accounts/{account_id}/access", json={"two_factor_type": "totp"}
    )

    items = client.get(f"/api/v1/developer-accounts/{account_id}/timeline").json()["items"]
    kinds = {i["kind"] for i in items}

    assert kinds == {"status", "action"}
    assert any(i["event_type"] == "developer_account.access_updated" for i in items)


def test_timeline_does_not_duplicate_status_changes(client):
    """Смена статуса попадает и в историю, и в общий журнал. В ленте это
    должна быть одна строка, а не две об одном событии."""
    account_id = create(client).json()["id"]
    client.post(
        f"/api/v1/developer-accounts/{account_id}/transitions", json={"status": "data_check"}
    )

    items = client.get(f"/api/v1/developer-accounts/{account_id}/timeline").json()["items"]
    to_data_check = [i for i in items if i.get("to") == "data_check"]

    assert len(to_data_check) == 1
    assert not any(i["event_type"] == "developer_account.status_changed" for i in items)


def test_history_survives_in_audit_log(client, db):
    """§28.1: изменение статуса логируется в общем журнале тоже — там оно
    видно рядом с остальными действиями администратора."""
    from packages.db.models import AuditEvent

    account_id = create(client).json()["id"]
    client.post(
        f"/api/v1/developer-accounts/{account_id}/transitions", json={"status": "data_check"}
    )

    events = (
        db.query(AuditEvent)
        .filter(AuditEvent.event_type == "developer_account.status_changed")
        .all()
    )
    assert len(events) == 1
    assert events[0].old_values["status"] == "draft"
    assert events[0].new_values["status"] == "data_check"
