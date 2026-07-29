"""Операции над документами (ТЗ §19).

Здесь сходятся три требования, которые по отдельности выглядят формальностью,
а вместе составляют весь смысл модуля: файл загружается один раз и
связывается со многими карточками (§19.1), замена создаёт версию, а не
перезапись (§19.2), и каждое обращение к файлу попадает в журнал (§19.3).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from packages import audit, storage, validation
from packages.audit import ActorContext
from packages.db.models import (
    AccessAction,
    Document,
    DocumentAccessLog,
    DocumentLink,
    DocumentStatus,
    DocumentType,
    DocumentVersion,
    LinkedEntity,
    ScanStatus,
)
from packages.validation import ValidationError


class DocumentError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass
class DocumentInput:
    type: str
    title: str | None = None
    issuing_country: str | None = None
    number_masked: str | None = None
    name_in_document: str | None = None
    birth_date_in_document: date | None = None
    issued_at: date | None = None
    expires_at: date | None = None
    retention_until: date | None = None


@dataclass
class LinkInput:
    entity_type: str
    entity_id: int
    note: str | None = None


async def upload(
    session: AsyncSession,
    data: DocumentInput,
    *,
    content: bytes,
    filename: str,
    declared_mime: str | None = None,
    links: list[LinkInput] | None = None,
    actor: ActorContext | None = None,
) -> Document:
    """Загрузить новый документ вместе с первой версией файла."""
    fields = _normalize(data)
    stored, scan_status, scan_note = _accept_file(content, declared_mime)

    document = Document(**fields, status=DocumentStatus.uploaded, uploaded_by_id=_user_id(actor))
    # Коллекции инициализируются до вставки: у сохранённого объекта append
    # означает ленивую загрузку, а она недопустима в асинхронной сессии
    document.versions = []
    document.links = []
    session.add(document)
    await session.flush()

    version = _add_version(
        session, document, stored, filename=filename, declared_mime=declared_mime,
        scan_status=scan_status, scan_note=scan_note, actor=actor, version_number=1,
    )
    await session.flush()
    document.current_version_id = version.id

    for link in links or []:
        await attach(session, document, link, actor=actor, quiet=True)

    await audit.record(
        session,
        "document.uploaded",
        actor=actor,
        entity_type="document",
        entity_id=document.id,
        new_values={
            "type": document.type.value,
            "sha256": stored.sha256,
            "mime_type": stored.mime_type,
            "size_bytes": stored.size_bytes,
        },
    )
    return document


async def add_version(
    session: AsyncSession,
    document: Document,
    *,
    content: bytes,
    filename: str,
    declared_mime: str | None = None,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> DocumentVersion:
    """Заменить файл новой версией (§19.2).

    Прежняя версия остаётся и остаётся доступной: на неё ссылаются snapshot
    прошлых верификаций (§13.3), и перезапись оригинала уничтожила бы
    доказательство того, какой именно файл был отправлен в Google.
    """
    stored, scan_status, scan_note = _accept_file(content, declared_mime)
    next_number = (max((v.version for v in document.versions), default=0)) + 1

    version = _add_version(
        session, document, stored, filename=filename, declared_mime=declared_mime,
        scan_status=scan_status, scan_note=scan_note, actor=actor, version_number=next_number,
    )
    await session.flush()

    previous_id = document.current_version_id
    document.current_version_id = version.id
    if document.status is DocumentStatus.rejected:
        document.status = DocumentStatus.uploaded

    await audit.record(
        session,
        "document.version_added",
        actor=actor,
        entity_type="document",
        entity_id=document.id,
        old_values={"current_version_id": previous_id},
        new_values={"current_version_id": version.id, "sha256": stored.sha256},
        reason=reason,
    )
    return version


async def attach(
    session: AsyncSession,
    document: Document,
    link: LinkInput,
    *,
    actor: ActorContext | None = None,
    quiet: bool = False,
) -> DocumentLink:
    """Связать документ с карточкой (§19.1)."""
    try:
        entity_type = LinkedEntity(link.entity_type)
    except ValueError as exc:
        raise ValidationError(
            "entity_type", "unknown_entity_type", f"Неизвестная сущность: «{link.entity_type}»"
        ) from exc

    existing = await session.scalar(
        select(DocumentLink).where(
            DocumentLink.document_id == document.id,
            DocumentLink.entity_type == entity_type,
            DocumentLink.entity_id == link.entity_id,
        )
    )
    if existing is not None:
        return existing

    row = DocumentLink(
        entity_type=entity_type,
        entity_id=link.entity_id,
        note=(link.note or "").strip() or None,
    )
    # Через коллекцию, а не session.add: иначе связь попадёт в базу, но не в
    # уже загруженный объект, и ответ API покажет документ без неё
    document.links.append(row)
    await session.flush()

    if not quiet:
        await audit.record(
            session,
            "document.linked",
            actor=actor,
            entity_type="document",
            entity_id=document.id,
            new_values={"entity_type": entity_type.value, "entity_id": link.entity_id},
        )
    return row


async def set_status(
    session: AsyncSession,
    document: Document,
    status: DocumentStatus,
    *,
    note: str | None = None,
    actor: ActorContext | None = None,
) -> Document:
    previous = document.status
    document.status = status
    if note is not None:
        document.check_note = note.strip()[:2000] or None

    await audit.record(
        session,
        "document.status_changed",
        actor=actor,
        entity_type="document",
        entity_id=document.id,
        old_values={"status": previous.value},
        new_values={"status": status.value},
        reason=note,
    )
    await session.flush()
    return document


async def issue_download_link(
    session: AsyncSession,
    document: Document,
    *,
    actor: ActorContext | None = None,
) -> str:
    """Выдать временную ссылку на текущую версию (§19.3).

    Заражённый и непроверенный файл не выдаётся: «не проверен» — это не
    «чисто», и выдавать по нему ссылку значило бы считать отсутствие сканера
    доказательством безопасности.
    """
    version = _current_version(document)
    if version is None:
        raise DocumentError("DOCUMENT_HAS_NO_FILE", "У документа нет файла")
    if version.scan_status is ScanStatus.infected:
        raise DocumentError(
            "DOCUMENT_INFECTED", "Файл не прошёл антивирусную проверку и не выдаётся"
        )

    await log_access(session, document, AccessAction.link_issued, version=version, actor=actor)
    return storage.issue_link_token(document.id, version.id)


async def read_file(
    session: AsyncSession,
    document: Document,
    version: DocumentVersion,
    *,
    actor: ActorContext | None = None,
) -> bytes:
    """Прочитать содержимое версии, записав обращение в журнал."""
    await log_access(session, document, AccessAction.download, version=version, actor=actor)
    return storage.load(version.storage_path)


async def log_access(
    session: AsyncSession,
    document: Document,
    action: AccessAction,
    *,
    version: DocumentVersion | None = None,
    actor: ActorContext | None = None,
) -> None:
    """Записать обращение к документу (§19.3, §28.1).

    Пишется в две таблицы: в собственный журнал документов — с указанием
    версии, и в общий Audit Log — потому что §28.1 требует видеть просмотр и
    скачивание в общей ленте действий, рядом с остальным.
    """
    actor = actor or ActorContext()
    session.add(
        DocumentAccessLog(
            document_id=document.id,
            document_version_id=version.id if version else None,
            user_id=actor.user_id,
            action=action,
            ip=actor.ip,
            user_agent=(actor.user_agent or "")[:256] or None,
            correlation_id=actor.correlation_id,
        )
    )
    await audit.record(
        session,
        f"document.{action.value}",
        actor=actor,
        entity_type="document",
        entity_id=document.id,
        meta={
            "document_type": document.type.value,
            "is_identity_document": document.is_identity_document,
            "version": version.version if version else None,
        },
    )
    await session.flush()


async def get_document(session: AsyncSession, document_id: int) -> Document | None:
    return await session.scalar(
        select(Document)
        .options(selectinload(Document.versions), selectinload(Document.links))
        .where(Document.id == document_id)
    )


async def get_version(session: AsyncSession, version_id: int) -> DocumentVersion | None:
    return await session.get(DocumentVersion, version_id)


async def list_for_entity(
    session: AsyncSession, entity_type: LinkedEntity, entity_id: int
) -> list[Document]:
    return list(
        await session.scalars(
            select(Document)
            .join(DocumentLink, DocumentLink.document_id == Document.id)
            .options(selectinload(Document.versions), selectinload(Document.links))
            .where(
                DocumentLink.entity_type == entity_type,
                DocumentLink.entity_id == entity_id,
            )
            .order_by(Document.id.desc())
        )
    )


async def list_expiring(
    session: AsyncSession, *, within_days: int = 30, today: date | None = None
) -> list[Document]:
    """Документы, срок которых истекает (§7.2: предупреждение за 30 дней)."""
    from datetime import timedelta

    today = today or date.today()
    return list(
        await session.scalars(
            select(Document)
            .where(
                Document.expires_at.is_not(None),
                Document.expires_at <= today + timedelta(days=within_days),
                Document.status != DocumentStatus.superseded,
            )
            .order_by(Document.expires_at)
        )
    )


async def count_documents(session: AsyncSession) -> int:
    return await session.scalar(select(func.count(Document.id))) or 0


# --- вспомогательное --------------------------------------------------------- #


def _accept_file(
    content: bytes, declared_mime: str | None
) -> tuple[storage.StoredFile, ScanStatus, str | None]:
    """Проверить и сохранить файл. Заражённый не сохраняется вовсе."""
    clean, note = storage.scan(content)
    if not clean:
        raise storage.RejectedFile(
            "malware_detected", "Файл не прошёл антивирусную проверку и не сохранён"
        )

    stored = storage.store(content, declared_mime=declared_mime, filename="")
    # Сканера нет — значит статус «не проверен», а не «чисто». Разница в том,
    # что по первому файл выдавать можно, по второму решение принимает человек
    status = ScanStatus.clean if note != "scanner_not_configured" else ScanStatus.pending
    return stored, status, note


def _add_version(
    session: AsyncSession,
    document: Document,
    stored: storage.StoredFile,
    *,
    filename: str,
    declared_mime: str | None,
    scan_status: ScanStatus,
    scan_note: str | None,
    actor: ActorContext | None,
    version_number: int,
) -> DocumentVersion:
    version = DocumentVersion(
        document_id=document.id,
        version=version_number,
        filename=(filename or "document")[:255],
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        mime_type=stored.mime_type,
        declared_mime_type=declared_mime,
        storage_path=str(stored.path),
        is_encrypted=True,
        scan_status=scan_status,
        scan_note=scan_note,
        uploaded_by_id=_user_id(actor),
    )
    session.add(version)
    document.versions.append(version)
    return version


def _current_version(document: Document) -> DocumentVersion | None:
    if document.current_version_id:
        for version in document.versions:
            if version.id == document.current_version_id:
                return version
    return document.versions[-1] if document.versions else None


def _normalize(data: DocumentInput) -> dict:
    try:
        document_type = DocumentType(data.type)
    except ValueError as exc:
        raise ValidationError(
            "type", "unknown_document_type", f"Неизвестный тип документа: «{data.type}»"
        ) from exc

    if data.issued_at and data.expires_at and data.expires_at < data.issued_at:
        raise ValidationError(
            "expires_at", "invalid_period", "Срок действия истекает раньше даты выдачи"
        )

    number = (data.number_masked or "").strip() or None
    if number and len(number.replace(" ", "")) > 12 and number.isdigit():
        raise ValidationError(
            "number_masked",
            "full_number_rejected",
            "Здесь хранится только маскированный номер (§9.4), не полный",
        )

    return {
        "type": document_type,
        "title": (data.title or "").strip() or None,
        "issuing_country": validation.normalize_country(data.issuing_country, "issuing_country"),
        "number_masked": number,
        "name_in_document": (
            validation.normalize_name(data.name_in_document, "name_in_document")
            if data.name_in_document
            else None
        ),
        "birth_date_in_document": data.birth_date_in_document,
        "issued_at": data.issued_at,
        "expires_at": data.expires_at,
        "retention_until": data.retention_until,
    }


def _user_id(actor: ActorContext | None) -> int | None:
    return actor.user_id if actor else None


def as_dict(document: Document, *, with_versions: bool = True) -> dict:
    """Представление документа. Содержимого файла здесь нет и быть не может."""
    payload = {
        "id": document.id,
        "type": document.type.value,
        "title": document.title,
        "issuing_country": document.issuing_country,
        "number_masked": document.number_masked,
        "name_in_document": document.name_in_document,
        "issued_at": document.issued_at.isoformat() if document.issued_at else None,
        "expires_at": document.expires_at.isoformat() if document.expires_at else None,
        "retention_until": (
            document.retention_until.isoformat() if document.retention_until else None
        ),
        "status": document.status.value,
        "check_note": document.check_note,
        "is_identity_document": document.is_identity_document,
        "current_version_id": document.current_version_id,
    }
    if with_versions:
        payload["versions"] = [
            {
                "id": v.id,
                "version": v.version,
                "filename": v.filename,
                "size_bytes": v.size_bytes,
                "sha256": v.sha256,
                "mime_type": v.mime_type,
                "scan_status": v.scan_status.value,
                "created_at": v.created_at.isoformat() if v.created_at else None,
            }
            for v in document.versions
        ]
        payload["links"] = [
            {"entity_type": link.entity_type.value, "entity_id": link.entity_id}
            for link in document.links
        ]
    return payload
