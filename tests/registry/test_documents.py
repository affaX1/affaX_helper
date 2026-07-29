"""Документы §19: шифрование, тип по содержимому, версии, журнал доступа."""

from __future__ import annotations

import pytest

PDF = b"%PDF-1.4\n" + b"x" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"y" * 200
EXECUTABLE = b"\x7fELF\x02\x01\x01\x00" + b"z" * 200
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"

COMPANY = {
    "legal_name": 'ООО "Ромашка"',
    "entity_type": "llc",
    "country": "RU",
    "registration_number": "1027700132195",
}


def upload(client, content=PDF, *, name="charter.pdf", mime="application/pdf", **params):
    return client.post(
        "/api/v1/documents",
        params={"type": "certificate_of_incorporation", **params},
        files={"file": (name, content, mime)},
    )


def test_document_uploaded_with_hash_and_type(client):
    response = upload(client)

    assert response.status_code == 201, response.text
    version = response.json()["versions"][0]
    assert len(version["sha256"]) == 64
    assert version["mime_type"] == "application/pdf"
    assert version["size_bytes"] == len(PDF)


def test_file_is_encrypted_on_disk(client, db):
    """§19.3: шифрование на диске. Дамп директории не должен давать паспорта."""
    from pathlib import Path

    from packages.db.models import DocumentVersion

    upload(client, PDF)
    row = db.query(DocumentVersion).one()
    raw = Path(row.storage_path).read_bytes()

    assert row.is_encrypted is True
    assert not raw.startswith(b"%PDF")
    assert b"%PDF" not in raw


def test_mime_detected_by_content_not_extension(client):
    """§19.3: тип определяется по содержимому. Переименованный в .pdf
    исполняемый файл расширению не противоречит."""
    response = upload(client, PNG, name="scan.pdf", mime="application/pdf")

    assert response.status_code == 201
    assert response.json()["versions"][0]["mime_type"] == "image/png"


def test_executable_rejected(client):
    """Запрет исполнения файлов из хранилища начинается с того, что
    исполняемый файл просто не принимается."""
    response = upload(client, EXECUTABLE, name="doc.pdf")

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] in {
        "mime_not_allowed",
        "unknown_file_type",
    }


def test_infected_file_is_not_stored(client, db):
    from packages.db.models import DocumentVersion

    response = upload(client, EICAR, name="virus.pdf")

    assert response.status_code == 400
    assert db.query(DocumentVersion).count() == 0


def test_empty_file_rejected(client):
    assert upload(client, b"").status_code == 400


def test_oversized_file_rejected(client):
    """§19.3: 25 МБ на документ."""
    from packages import storage

    big = b"%PDF-1.4\n" + b"x" * (storage.MAX_DOCUMENT_BYTES + 1)
    assert upload(client, big).status_code == 400


# --- версии §19.2 ------------------------------------------------------------- #


def test_replacement_creates_version_and_keeps_original(client):
    """§19.2: замена файла создаёт новую версию, а не перезаписывает
    оригинал. На старую версию ссылаются snapshot прошлых верификаций."""
    document_id = upload(client).json()["id"]

    response = client.post(
        f"/api/v1/documents/{document_id}/versions",
        files={"file": ("charter-v2.pdf", PDF + b"updated", "application/pdf")},
    )

    versions = response.json()["versions"]
    assert len(versions) == 2
    assert versions[0]["version"] == 1
    assert versions[1]["version"] == 2
    assert versions[0]["sha256"] != versions[1]["sha256"]
    assert response.json()["current_version_id"] == versions[1]["id"]


def test_old_version_file_still_readable(client, db):
    from pathlib import Path

    from packages.db.models import DocumentVersion

    document_id = upload(client).json()["id"]
    client.post(
        f"/api/v1/documents/{document_id}/versions",
        files={"file": ("v2.pdf", PDF + b"updated", "application/pdf")},
    )

    first = db.query(DocumentVersion).order_by(DocumentVersion.version).first()
    assert Path(first.storage_path).is_file()


# --- связи §19.1 -------------------------------------------------------------- #


def test_document_linked_to_company_on_upload(client):
    company_id = client.post("/api/v1/companies", json=COMPANY).json()["id"]
    response = upload(client, entity_type="company", entity_id=company_id)

    assert response.json()["links"] == [{"entity_type": "company", "entity_id": company_id}]


def test_one_document_serves_many_cards(client):
    """§19.1: документ загружается один раз и связывается с чем угодно.
    Копия в каждой карточке означала бы разные хеши у одного файла."""
    company_id = client.post("/api/v1/companies", json=COMPANY).json()["id"]
    document_id = upload(client, entity_type="company", entity_id=company_id).json()["id"]

    response = client.post(
        f"/api/v1/documents/{document_id}/links",
        json={"entity_type": "verification_case", "entity_id": 7},
    )

    assert len(response.json()["links"]) == 2


def test_repeated_link_is_idempotent(client):
    company_id = client.post("/api/v1/companies", json=COMPANY).json()["id"]
    document_id = upload(client).json()["id"]
    payload = {"entity_type": "company", "entity_id": company_id}

    client.post(f"/api/v1/documents/{document_id}/links", json=payload)
    response = client.post(f"/api/v1/documents/{document_id}/links", json=payload)

    assert len(response.json()["links"]) == 1


def test_company_documents_listed(client):
    company_id = client.post("/api/v1/companies", json=COMPANY).json()["id"]
    upload(client, entity_type="company", entity_id=company_id)

    response = client.get(f"/api/v1/companies/{company_id}/documents")

    assert len(response.json()["items"]) == 1


# --- журнал доступа §19.3 ----------------------------------------------------- #


def test_metadata_view_is_logged(client, db):
    from packages.db.models import DocumentAccessLog

    document_id = upload(client).json()["id"]
    client.get(f"/api/v1/documents/{document_id}")

    rows = db.query(DocumentAccessLog).all()
    assert any(r.action.value == "view_metadata" for r in rows)


def test_download_link_requires_reauth(client):
    """§5.3: скачивание документов личности требует повторного
    подтверждения личности."""
    document_id = upload(client, type="passport").json()["id"]
    response = client.post(f"/api/v1/documents/{document_id}/download-link")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "REAUTH_REQUIRED"


def test_download_link_and_file_are_logged(reauthenticated, db):
    from packages.db.models import DocumentAccessLog

    client = reauthenticated
    document_id = upload(client).json()["id"]
    token = client.post(f"/api/v1/documents/{document_id}/download-link").json()["token"]
    response = client.get(f"/api/v1/documents/download/{token}")

    assert response.status_code == 200
    assert response.content == PDF

    actions = {r.action.value for r in db.query(DocumentAccessLog).all()}
    assert {"link_issued", "download"} <= actions


def test_download_response_is_not_cached(reauthenticated):
    """Кэш браузера хранит файл на диске в открытом виде — для паспорта это
    ровно то, чего §19.3 старается избежать."""
    client = reauthenticated
    document_id = upload(client).json()["id"]
    token = client.post(f"/api/v1/documents/{document_id}/download-link").json()["token"]

    response = client.get(f"/api/v1/documents/download/{token}")

    assert response.headers["cache-control"] == "no-store"


def test_tampered_token_rejected(reauthenticated):
    client = reauthenticated
    document_id = upload(client).json()["id"]
    token = client.post(f"/api/v1/documents/{document_id}/download-link").json()["token"]
    parts = token.split(".")
    forged = ".".join([parts[0], parts[1], str(int(parts[2]) + 86400), parts[3]])

    assert client.get(f"/api/v1/documents/download/{forged}").status_code == 400


def test_expired_link_rejected(reauthenticated, db):
    from packages import storage
    from packages.db.models import DocumentVersion

    client = reauthenticated
    document_id = upload(client).json()["id"]
    version_id = db.query(DocumentVersion).one().id
    stale = storage.issue_link_token(document_id, version_id, expires_at=0)

    response = client.get(f"/api/v1/documents/download/{stale}")

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "link_expired"


def test_link_lifetime_is_within_fifteen_minutes():
    from packages import storage

    assert storage.LINK_TTL_SECONDS <= 15 * 60


# --- маскирование номера §9.4 -------------------------------------------------- #


def test_full_document_number_rejected(client):
    response = client.post(
        "/api/v1/documents",
        params={"type": "passport", "number_masked": "4509123456789012"},
        files={"file": ("passport.pdf", PDF, "application/pdf")},
    )

    assert response.status_code == 400
    assert response.json()["error"]["details"][0]["reason"] == "full_number_rejected"


@pytest.mark.parametrize("masked", ["…4567", "** 1234", "4567"])
def test_masked_number_accepted(client, masked):
    response = client.post(
        "/api/v1/documents",
        params={"type": "passport", "number_masked": masked},
        files={"file": ("passport.pdf", PDF, "application/pdf")},
    )

    assert response.status_code == 201
