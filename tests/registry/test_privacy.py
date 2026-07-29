"""Права субъектов персональных данных §39.2 и хранилище секретов §27.1."""

from __future__ import annotations

import pytest

PERSON = {
    "first_name": "Иван",
    "last_name": "Петров",
    "legal_basis": "consent",
    "consent_status": "granted",
    "email": "ivan@example.com",
    "birth_date": "1980-05-01",
}
COMPANY = {
    "legal_name": 'ООО "Ромашка"',
    "entity_type": "llc",
    "country": "RU",
    "registration_number": "1027700132195",
}
PDF = b"%PDF-1.4\n" + b"x" * 200


@pytest.fixture
def person_id(reauthenticated):
    return reauthenticated.post("/api/v1/people", json=PERSON).json()["id"]


def test_data_export_contains_stored_data(reauthenticated, person_id):
    """§39.2: копия хранимых персональных данных по запросу субъекта."""
    body = reauthenticated.get(f"/api/v1/people/{person_id}/data-export").json()

    assert body["person"]["last_name"] == "Петров"
    assert body["person"]["email"] == "ivan@example.com"
    assert body["person"]["birth_date"] == "1980-05-01"
    assert "documents" in body
    assert "verification_cases" in body


def test_data_export_does_not_include_files(reauthenticated, person_id):
    """Файлы выдаются отдельно, с повторным подтверждением и записью в
    журнал (§19.3) — выгрузка не должна быть обходом этого пути."""
    reauthenticated.post(
        "/api/v1/documents",
        params={"type": "passport", "entity_type": "person", "entity_id": person_id},
        files={"file": ("p.pdf", PDF, "application/pdf")},
    )
    body = reauthenticated.get(f"/api/v1/people/{person_id}/data-export").json()

    assert body["documents"]
    assert "content" not in str(body["documents"])
    assert "storage_path" not in str(body["documents"])


def test_data_export_requires_reauth(client):
    """§5.3: экспорт чувствительных данных — после повторного подтверждения."""
    # Без фикстуры reauthenticated: она снимает как раз ту проверку, которую
    # этот тест и проверяет
    person_id = client.post("/api/v1/people", json=PERSON).json()["id"]

    response = client.get(f"/api/v1/people/{person_id}/data-export")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "REAUTH_REQUIRED"


def test_data_export_is_logged(reauthenticated, person_id, db):
    from packages.db.models import AuditEvent

    reauthenticated.get(f"/api/v1/people/{person_id}/data-export")

    events = db.query(AuditEvent).filter(AuditEvent.event_type == "person.data_exported").all()
    assert len(events) == 1


# --- удаление и анонимизация ------------------------------------------------------ #


def test_erasure_anonymizes_but_keeps_the_record(reauthenticated, person_id, db):
    """Не удаление строки: на карточку ссылаются прошлые Verification Cases,
    а их snapshot по §4.3 неизменяем."""
    from packages.db.models import Person

    response = reauthenticated.post(
        f"/api/v1/people/{person_id}/erasure", json={"reason": "запрос субъекта"}
    )

    assert response.status_code == 200
    assert "last_name" in response.json()["anonymized_fields"]

    person = db.query(Person).filter(Person.id == person_id).one()
    assert person.last_name != "Петров"
    assert person.email is None
    assert person.birth_date is None
    assert person.status.value == "archived"


def test_erasure_requires_reason(reauthenticated, person_id):
    response = reauthenticated.post(f"/api/v1/people/{person_id}/erasure", json={"reason": " "})

    assert response.status_code == 400


def test_erasure_blocked_by_active_authority(reauthenticated, person_id):
    """Анонимизировать действующего представителя нельзя: аккаунт остался бы
    без ответственного лица."""
    company_id = reauthenticated.post("/api/v1/companies", json=COMPANY).json()["id"]
    reauthenticated.post(
        f"/api/v1/people/{person_id}/roles",
        json={"company_id": company_id, "role": "director", "valid_from": "2026-01-01"},
    )

    response = reauthenticated.post(
        f"/api/v1/people/{person_id}/erasure", json={"reason": "запрос субъекта"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ERASURE_BLOCKED"


def test_erasure_can_be_forced(reauthenticated, person_id):
    company_id = reauthenticated.post("/api/v1/companies", json=COMPANY).json()["id"]
    reauthenticated.post(
        f"/api/v1/people/{person_id}/roles",
        json={"company_id": company_id, "role": "director", "valid_from": "2026-01-01"},
    )

    response = reauthenticated.post(
        f"/api/v1/people/{person_id}/erasure",
        json={"reason": "решение юриста", "force": True},
    )

    assert response.status_code == 200


def test_audit_log_survives_erasure(reauthenticated, person_id, db):
    """§39.2 прямо исключает Audit Log из удаления."""
    from packages.db.models import AuditEvent

    before = db.query(AuditEvent).count()
    reauthenticated.post(
        f"/api/v1/people/{person_id}/erasure", json={"reason": "запрос субъекта"}
    )
    db.expire_all()

    assert db.query(AuditEvent).count() > before


def test_erased_values_do_not_leak_into_the_journal(reauthenticated, person_id, db):
    """Иначе анонимизация означала бы перенос персональных данных из карточки
    в неудаляемый журнал."""
    from packages.db.models import AuditEvent

    reauthenticated.post(
        f"/api/v1/people/{person_id}/erasure", json={"reason": "запрос субъекта"}
    )
    db.expire_all()

    events = db.query(AuditEvent).filter(AuditEvent.event_type == "person.erased").all()
    assert events
    assert "Петров" not in str([e.new_values for e in events])


def test_identity_documents_marked_for_deletion(reauthenticated, person_id, db):
    from packages.db.models import Document

    reauthenticated.post(
        "/api/v1/documents",
        params={"type": "passport", "entity_type": "person", "entity_id": person_id},
        files={"file": ("p.pdf", PDF, "application/pdf")},
    )
    reauthenticated.post(
        f"/api/v1/people/{person_id}/erasure", json={"reason": "запрос субъекта"}
    )
    db.expire_all()

    document = db.query(Document).one()
    assert document.retention_until is not None


# --- хранилище секретов §27.1 ------------------------------------------------------ #


async def test_vault_round_trip(tmp_path, monkeypatch):
    from packages.core import crypto
    from packages.core import settings as core_settings
    from packages.security import get_vault, make_ref

    monkeypatch.setenv("SECRET_KEY_MASTER", "3Zx0lB4tGm9pQr7sVw2yA1cD8eF6hJ5kLn0oPq3RtUw=")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
    core_settings.get_settings.cache_clear()
    crypto._fernet.cache_clear()
    get_vault.cache_clear()

    vault = get_vault()
    ref = make_ref("accounts", 12, "totp")
    await vault.write(ref, {"seed": "JBSWY3DP"})

    assert (await vault.read(ref))["seed"] == "JBSWY3DP"

    core_settings.get_settings.cache_clear()
    crypto._fernet.cache_clear()
    get_vault.cache_clear()


async def test_vault_file_is_encrypted(tmp_path, monkeypatch):
    from packages.core import crypto
    from packages.core import settings as core_settings
    from packages.security import get_vault, make_ref

    monkeypatch.setenv("SECRET_KEY_MASTER", "3Zx0lB4tGm9pQr7sVw2yA1cD8eF6hJ5kLn0oPq3RtUw=")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
    core_settings.get_settings.cache_clear()
    crypto._fernet.cache_clear()
    get_vault.cache_clear()

    vault = get_vault()
    await vault.write(make_ref("a", "b"), {"seed": "JBSWY3DP"})
    stored = (tmp_path / "vault" / "a" / "b.secret").read_bytes()

    assert b"JBSWY3DP" not in stored

    core_settings.get_settings.cache_clear()
    crypto._fernet.cache_clear()
    get_vault.cache_clear()


async def test_vault_rejects_path_traversal(tmp_path, monkeypatch):
    """«..» в ссылке не должен выводить за пределы каталога хранилища."""
    from packages.core import crypto
    from packages.core import settings as core_settings
    from packages.security import VaultError, get_vault

    monkeypatch.setenv("SECRET_KEY_MASTER", "3Zx0lB4tGm9pQr7sVw2yA1cD8eF6hJ5kLn0oPq3RtUw=")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
    core_settings.get_settings.cache_clear()
    crypto._fernet.cache_clear()
    get_vault.cache_clear()

    vault = get_vault()
    await vault.write("vault://../../escaped", {"x": 1})
    assert not (tmp_path.parent / "escaped.secret").exists()

    with pytest.raises(VaultError):
        await vault.read("не-ссылка")

    core_settings.get_settings.cache_clear()
    crypto._fernet.cache_clear()
    get_vault.cache_clear()


def test_local_vault_is_not_external():
    """Локальный файл внешним хранилищем не является, и скрывать это нельзя:
    §27.1 требует именно отдельного Secret Vault."""
    from packages.security import get_vault

    assert get_vault().is_external is False
