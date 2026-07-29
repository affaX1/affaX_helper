"""Verification Cases через API: §13, snapshot §13.3, идемпотентность §25.1."""

from __future__ import annotations

import pytest

COMPANY = {
    "legal_name": 'ООО "Ромашка"',
    "entity_type": "llc",
    "country": "RU",
    "registration_number": "1027700132195",
    "duns": "123456789",
    "addresses": [
        {"kind": "registered", "country": "RU", "city": "Москва", "street": "Ленина 1"}
    ],
}
PERSON = {"first_name": "Иван", "last_name": "Петров", "legal_basis": "contract"}
PDF = b"%PDF-1.4\n" + b"x" * 200

TO_PAYMENT_COMPLETED = [
    "data_check",
    "ready_for_registration",
    "registration_started",
    "payment_pending",
    "payment_completed",
]


@pytest.fixture
def scene(client):
    """Аккаунт организации, доведённый до состояния, из которого верификация
    осмысленна, со всеми связями и документами."""
    company_id = client.post("/api/v1/companies", json=COMPANY).json()["id"]
    person_id = client.post("/api/v1/people", json=PERSON).json()["id"]

    authority = client.post(
        "/api/v1/documents",
        params={"type": "representative_authorization", "entity_type": "company",
                "entity_id": company_id},
        files={"file": ("auth.pdf", PDF, "application/pdf")},
    ).json()["id"]
    role_id = client.post(
        f"/api/v1/people/{person_id}/roles",
        json={
            "company_id": company_id,
            "role": "authorized_representative",
            "valid_from": "2026-01-01",
            "document_id": authority,
        },
    ).json()["id"]
    client.post(
        f"/api/v1/people/{person_id}/roles/{role_id}/check", json={"check_status": "confirmed"}
    )

    # Документы: паспорт представителя, выписка из реестра, подтверждение D-U-N-S
    client.post(
        "/api/v1/documents",
        params={"type": "passport", "name_in_document": "Иван Петров",
                "entity_type": "person", "entity_id": person_id},
        files={"file": ("p.pdf", PDF + b"1", "application/pdf")},
    )
    client.post(
        "/api/v1/documents",
        params={"type": "registry_extract", "name_in_document": 'ООО "Ромашка"',
                "entity_type": "company", "entity_id": company_id},
        files={"file": ("r.pdf", PDF + b"2", "application/pdf")},
    )
    duns_id = client.post(
        "/api/v1/documents",
        params={"type": "duns_confirmation", "entity_type": "company",
                "entity_id": company_id},
        files={"file": ("d.pdf", PDF + b"3", "application/pdf")},
    ).json()["id"]
    client.post(f"/api/v1/documents/{duns_id}/status", json={"status": "verified"})

    phone_id = client.post(
        "/api/v1/phones",
        json={"number": "+79001234567", "country": "RU", "type": "sim",
              "owner_kind": "company", "owner_company_id": company_id},
    ).json()["id"]
    method_id = client.post(
        "/api/v1/payment-methods",
        json={"type": "card", "holder_name": 'ООО "Ромашка"', "owner_kind": "company",
              "owner_company_id": company_id, "last4": "4242"},
    ).json()["id"]

    account_id = client.post(
        "/api/v1/developer-accounts",
        json={
            "email": "dev@example.com",
            "account_type": "organization",
            "country": "RU",
            "company_id": company_id,
            "representative_person_id": person_id,
            "phone_id": phone_id,
            "payment_method_id": method_id,
        },
    ).json()["id"]

    for status in TO_PAYMENT_COMPLETED:
        client.post(
            f"/api/v1/developer-accounts/{account_id}/transitions", json={"status": status}
        )

    return {
        "company_id": company_id,
        "person_id": person_id,
        "account_id": account_id,
        "phone_id": phone_id,
        "method_id": method_id,
    }


def new_case(client, account_id, **overrides):
    return client.post(
        "/api/v1/verification-cases",
        json={"account_id": account_id, "verification_type": "combined", **overrides},
    )


def ready_case(client, account_id):
    """Кейс, доведённый до состояния «можно отправлять»."""
    case_id = new_case(client, account_id).json()["id"]
    client.post(
        f"/api/v1/verification-cases/{case_id}/manual-confirmations",
        json={"codes": ["documents_complete", "documents_readable"]},
    )
    return case_id


# --- создание кейсов §13.1 ------------------------------------------------------ #


def test_case_created_as_first_attempt(client, scene):
    response = new_case(client, scene["account_id"])

    assert response.status_code == 201, response.text
    assert response.json()["attempt_number"] == 1
    assert response.json()["status"] == "draft"


def test_second_attempt_gets_next_number(client, scene):
    """§13.1: один аккаунт может иметь несколько попыток, и они нумеруются."""
    first = new_case(client, scene["account_id"]).json()["id"]
    client.post(f"/api/v1/verification-cases/{first}/cancel", json={})

    assert new_case(client, scene["account_id"]).json()["attempt_number"] == 2


def test_two_open_cases_are_not_allowed(client, scene):
    """Иначе неясно, какая попытка отправлена в Google, и статистика §21.1
    считает две попытки там, где была одна."""
    new_case(client, scene["account_id"])
    response = new_case(client, scene["account_id"])

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERIFICATION_ALREADY_OPEN"


def test_case_copies_participants_from_account(client, scene):
    """Представителя могут сменить между попытками — вопрос «кто подавал
    вторую попытку» должен иметь ответ, не зависящий от текущей карточки."""
    body = new_case(client, scene["account_id"]).json()

    assert body["company_id"] == scene["company_id"]
    assert body["person_id"] == scene["person_id"]
    assert body["payment_method_id"] == scene["method_id"]


# --- checklist §13.4 ------------------------------------------------------------- #


def test_checks_block_until_manual_confirmation(client, scene):
    case_id = new_case(client, scene["account_id"]).json()["id"]
    report = client.post(f"/api/v1/verification-cases/{case_id}/run-checks").json()

    assert report["outcome"] == "BLOCKED"
    assert set(report["manual_pending"]) == {"documents_complete", "documents_readable"}


def test_checks_ready_after_confirmation(client, scene):
    case_id = ready_case(client, scene["account_id"])
    report = client.post(f"/api/v1/verification-cases/{case_id}/run-checks").json()

    assert report["outcome"] == "READY", [
        r["message"] for r in report["results"] if not r["passed"]
    ]
    assert report["case"]["status"] == "ready"


def test_check_results_are_stored(client, scene):
    """Отчёт, пересчитанный завтра, покажет завтрашние данные — а вопрос
    стоит «что показывал checklist в момент отправки»."""
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/run-checks")

    checks = client.get(f"/api/v1/verification-cases/{case_id}").json()["checks"]
    assert len(checks) == 12
    assert all(c["message"] for c in checks)


def test_unknown_manual_code_rejected(client, scene):
    case_id = new_case(client, scene["account_id"]).json()["id"]
    response = client.post(
        f"/api/v1/verification-cases/{case_id}/manual-confirmations",
        json={"codes": ["company_matches_registry"]},
    )

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "unknown_manual_check"


# --- отправка §13.3 --------------------------------------------------------------- #


def test_submit_blocked_by_critical_mismatch(client, scene):
    """§4.5: система блокирует действие, а не предупреждает о нём."""
    case_id = new_case(client, scene["account_id"]).json()["id"]
    response = client.post(f"/api/v1/verification-cases/{case_id}/submit")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VERIFICATION_CHECKLIST_BLOCKED"
    assert response.json()["error"]["details"]


def test_blocked_submit_leaves_no_snapshot(client, scene):
    case_id = new_case(client, scene["account_id"]).json()["id"]
    client.post(f"/api/v1/verification-cases/{case_id}/submit")

    assert client.get(f"/api/v1/verification-cases/{case_id}").json()["has_snapshot"] is False
    assert client.get(f"/api/v1/verification-cases/{case_id}/snapshot").status_code == 404


def test_submit_succeeds_and_freezes_snapshot(client, scene):
    case_id = ready_case(client, scene["account_id"])
    response = client.post(f"/api/v1/verification-cases/{case_id}/submit")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "submitted"
    assert len(response.json()["snapshot_sha256"]) == 64


def test_snapshot_contains_everything_from_the_spec(client, scene):
    """§13.3 перечисляет состав снимка."""
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")

    payload = client.get(f"/api/v1/verification-cases/{case_id}/snapshot").json()["payload"]

    assert payload["company"]["legal_name"] == 'ООО "Ромашка"'
    assert payload["company"]["registration_number"] == "1027700132195"
    assert payload["company"]["duns"] == "123456789"
    assert payload["company"]["addresses"]
    assert payload["representative"]["last_name"] == "Петров"
    assert payload["account"]["type"] == "organization"
    assert payload["payment_profile"]["last4"] == "4242"
    assert payload["documents"]
    assert all(d["versions"][0]["sha256"] for d in payload["documents"])
    assert payload["checklist"]["outcome"] == "READY"


def test_snapshot_does_not_change_when_company_changes(client, scene):
    """§4.3: последующее изменение карточки не должно менять историю старой
    попытки. Это и есть смысл снимка."""
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")
    before = client.get(f"/api/v1/verification-cases/{case_id}/snapshot").json()

    client.patch(
        f"/api/v1/companies/{scene['company_id']}",
        json={**COMPANY, "legal_name": 'ООО "Лютик"'},
    )
    after = client.get(f"/api/v1/verification-cases/{case_id}/snapshot").json()

    assert after["payload"]["company"]["legal_name"] == 'ООО "Ромашка"'
    assert after["sha256"] == before["sha256"]


def test_snapshot_hash_matches_content(client, scene):
    """Хеш позволяет доказать, что запись не подменили."""
    from apps.api.registry.verification import snapshot_hash

    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")
    body = client.get(f"/api/v1/verification-cases/{case_id}/snapshot").json()

    assert snapshot_hash(body["payload"]) == body["sha256"]


def test_submit_rechecks_before_sending(client, scene):
    """Между запуском проверок и нажатием кнопки карточку могли изменить —
    отправка пошла бы с данными, которых checklist не видел."""
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/run-checks")

    client.post(
        f"/api/v1/people/{scene['person_id']}/consent-withdrawal", params={"reason": "передумал"}
    )
    client.patch(
        f"/api/v1/people/{scene['person_id']}",
        json={**PERSON, "legal_basis": "consent", "consent_status": "withdrawn"},
    )

    response = client.post(f"/api/v1/verification-cases/{case_id}/submit")
    assert response.status_code == 422


def test_submit_rejected_for_wrong_account_status(client, scene):
    """Отправлять документы по неоплаченному аккаунту — гарантированный отказ."""
    case_id = ready_case(client, scene["account_id"])
    client.post(
        f"/api/v1/developer-accounts/{scene['account_id']}/transitions",
        json={"status": "verification_pending"},
    )
    client.post(
        f"/api/v1/developer-accounts/{scene['account_id']}/transitions",
        json={"status": "correction_required"},
    )
    client.post(
        f"/api/v1/developer-accounts/{scene['account_id']}/transitions", json={"status": "closed"}
    )

    response = client.post(f"/api/v1/verification-cases/{case_id}/submit")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ACCOUNT_NOT_READY"


def test_submitted_case_cannot_be_cancelled(client, scene):
    """Документы уже у Google, и «отмены» с их стороны не существует."""
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")

    response = client.post(f"/api/v1/verification-cases/{case_id}/cancel", json={})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERIFICATION_CANNOT_CANCEL"


# --- результат §13.5 --------------------------------------------------------------- #


def test_result_recorded(client, scene):
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")

    response = client.post(
        f"/api/v1/verification-cases/{case_id}/result",
        json={"outcome": "approved", "google_response_text": "Verified"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "approved"
    assert response.json()["status"] == "responded"


def test_rejection_requires_classified_reason(client, scene):
    """§13.5: свободный текст ответа нельзя сгруппировать, а §21.1 требует
    статистику по причинам отказов."""
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")

    response = client.post(
        f"/api/v1/verification-cases/{case_id}/result",
        json={"outcome": "rejected", "google_response_text": "Не приняли"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "reason_required"


def test_rejection_with_reason_accepted(client, scene):
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")

    response = client.post(
        f"/api/v1/verification-cases/{case_id}/result",
        json={"outcome": "rejected", "rejection_reason": "unreadable_document"},
    )

    assert response.json()["rejection_reason"] == "unreadable_document"


def test_unknown_reason_lists_allowed_values(client, scene):
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")

    response = client.post(
        f"/api/v1/verification-cases/{case_id}/result",
        json={"outcome": "rejected", "rejection_reason": "не понравилось"},
    )

    assert response.status_code == 400
    assert "unreadable_document" in response.json()["error"]["message"]


def test_result_before_submit_rejected(client, scene):
    case_id = ready_case(client, scene["account_id"])
    response = client.post(
        f"/api/v1/verification-cases/{case_id}/result", json={"outcome": "approved"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERIFICATION_NOT_SUBMITTED"


def test_approved_case_can_be_followed_by_new_attempt(client, scene):
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")
    client.post(
        f"/api/v1/verification-cases/{case_id}/result",
        json={"outcome": "rejected", "rejection_reason": "address_mismatch"},
    )

    assert new_case(client, scene["account_id"]).json()["attempt_number"] == 2


# --- идемпотентность §25.1 ---------------------------------------------------------- #


def test_repeated_create_with_same_key_returns_first_result(client, scene):
    """Двойной клик и ретрай очереди — норма, а не исключение."""
    headers = {"Idempotency-Key": "abc-123"}
    payload = {"account_id": scene["account_id"], "verification_type": "combined"}

    first = client.post("/api/v1/verification-cases", json=payload, headers=headers)
    second = client.post("/api/v1/verification-cases", json=payload, headers=headers)

    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert client.get("/api/v1/verification-cases").json()["page"]["total"] == 1


def test_same_key_with_other_body_is_an_error(client, scene):
    """Вернуть сохранённый ответ значило бы подтвердить операцию, которую
    клиент не выполнял."""
    headers = {"Idempotency-Key": "abc-123"}
    client.post(
        "/api/v1/verification-cases",
        json={"account_id": scene["account_id"], "verification_type": "combined"},
        headers=headers,
    )
    response = client.post(
        "/api/v1/verification-cases",
        json={"account_id": scene["account_id"], "verification_type": "identity"},
        headers=headers,
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_repeated_submit_is_idempotent(client, scene):
    case_id = ready_case(client, scene["account_id"])
    headers = {"Idempotency-Key": "submit-1"}

    first = client.post(f"/api/v1/verification-cases/{case_id}/submit", headers=headers)
    second = client.post(f"/api/v1/verification-cases/{case_id}/submit", headers=headers)

    assert first.status_code == second.status_code == 200
    assert first.json()["snapshot_sha256"] == second.json()["snapshot_sha256"]


def test_submit_without_key_is_still_protected_by_state(client, scene):
    """Ключ — удобство, а не единственная защита: повторная отправка
    отвергается самим состоянием кейса."""
    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")

    response = client.post(f"/api/v1/verification-cases/{case_id}/submit")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERIFICATION_ALREADY_SUBMITTED"


# --- уведомления §23 ---------------------------------------------------------------- #


def test_result_queues_a_notification(client, scene, db):
    """§23: уведомление ставится в очередь в той же транзакции, а не
    отправляется из бизнес-логики — недоступный Telegram не должен ломать
    запись результата."""
    from packages.db.models import Notification

    case_id = ready_case(client, scene["account_id"])
    client.post(f"/api/v1/verification-cases/{case_id}/submit")
    client.post(
        f"/api/v1/verification-cases/{case_id}/result",
        json={"outcome": "rejected", "rejection_reason": "policy_or_high_risk_review"},
    )

    rows = db.query(Notification).all()
    kinds = {r.kind.value for r in rows}

    assert "verification_result" in kinds
    assert all(r.status.value == "pending" for r in rows)


def test_blocking_checklist_queues_a_notification(client, scene, db):
    from packages.db.models import Notification

    case_id = new_case(client, scene["account_id"]).json()["id"]
    client.post(f"/api/v1/verification-cases/{case_id}/run-checks")

    kinds = {r.kind.value for r in db.query(Notification).all()}
    assert "critical_mismatch" in kinds
