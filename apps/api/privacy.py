"""Права субъектов персональных данных (ТЗ §39.2).

Три обязанности: выдать копию хранимых данных, удалить или анонимизировать
их при отсутствии основания и зафиксировать отзыв согласия.

Граница у второй обязанности жёсткая и прописана в §39.2: из Audit Log и из
данных, необходимых налоговой отчётности, не удаляется ничего. Поэтому здесь
не «удаление», а анонимизация: карточка человека остаётся связующим звеном
для прошлых верификаций, но перестаёт содержать персональные данные.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from packages import audit
from packages.audit import ActorContext
from packages.db.models import (
    ConsentStatus,
    Document,
    DocumentLink,
    LinkedEntity,
    Person,
    PersonCompanyRole,
    RecordStatus,
    VerificationCase,
)

ANONYMIZED = "УДАЛЕНО ПО ЗАПРОСУ СУБЪЕКТА"


@dataclass
class ErasureReport:
    person_id: int
    anonymized_fields: list[str]
    documents_marked: int
    blocked_by: list[str]
    """Причины, по которым часть данных сохранена. Пустой список означает,
    что сохранено только то, что требует §39.2 (журнал и отчётность)."""


async def export_person_data(session: AsyncSession, person_id: int) -> dict:
    """Копия хранимых персональных данных (§39.2).

    Выдаётся то, что действительно хранится, включая перечень документов с
    хешами — но не сами файлы: их выдача идёт через обычный механизм §19.3 с
    повторной аутентификацией и записью в журнал.
    """
    person = await session.scalar(
        select(Person)
        .options(selectinload(Person.addresses), selectinload(Person.company_roles))
        .where(Person.id == person_id)
    )
    if person is None:
        return {}

    documents = await session.scalars(
        select(Document)
        .options(selectinload(Document.versions))
        .join(DocumentLink, DocumentLink.document_id == Document.id)
        .where(
            DocumentLink.entity_type == LinkedEntity.person,
            DocumentLink.entity_id == person.id,
        )
    )
    cases = await session.scalars(
        select(VerificationCase).where(VerificationCase.person_id == person.id)
    )

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "person": {
            "id": person.id,
            "first_name": person.first_name,
            "last_name": person.last_name,
            "middle_names": person.middle_names,
            "birth_date": person.birth_date.isoformat() if person.birth_date else None,
            "citizenship": person.citizenship,
            "residence_country": person.residence_country,
            "email": person.email,
            "telegram": person.telegram,
            "position": person.position,
            "legal_basis": person.legal_basis.value,
            "legal_basis_note": person.legal_basis_note,
            "consent_status": person.consent_status.value,
            "consent_date": person.consent_date.isoformat() if person.consent_date else None,
            "status": person.status.value,
        },
        "addresses": [
            {
                "kind": a.kind.value,
                "country": a.country,
                "region": a.region,
                "city": a.city,
                "postal_code": a.postal_code,
                "street": a.street,
                "building": a.building,
                "unit": a.unit,
            }
            for a in person.addresses
        ],
        "company_roles": [
            {
                "company_id": r.company_id,
                "role": r.role.value,
                "valid_from": r.valid_from.isoformat(),
                "valid_until": r.valid_until.isoformat() if r.valid_until else None,
                "check_status": r.check_status.value,
            }
            for r in person.company_roles
        ],
        "documents": [
            {
                "id": d.id,
                "type": d.type.value,
                "number_masked": d.number_masked,
                "issued_at": d.issued_at.isoformat() if d.issued_at else None,
                "expires_at": d.expires_at.isoformat() if d.expires_at else None,
                "retention_until": (
                    d.retention_until.isoformat() if d.retention_until else None
                ),
                "versions": [{"version": v.version, "sha256": v.sha256} for v in d.versions],
            }
            for d in documents
        ],
        "verification_cases": [
            {
                "id": c.id,
                "attempt_number": c.attempt_number,
                "outcome": c.outcome.value,
                "submitted_at": c.submitted_at.isoformat() if c.submitted_at else None,
            }
            for c in cases
        ],
        "note": (
            "Файлы документов в выгрузку не входят: они выдаются отдельно, с "
            "повторным подтверждением личности и записью в журнал (§19.3)."
        ),
    }


async def erase_person(
    session: AsyncSession,
    person: Person,
    *,
    reason: str,
    actor: ActorContext | None = None,
    force: bool = False,
) -> ErasureReport:
    """Анонимизировать персональные данные (§39.2).

    Не удаление строки: на карточку ссылаются прошлые Verification Cases,
    а их snapshot по §4.3 неизменяем. Удаление человека либо оборвало бы
    ссылки, либо потребовало бы править snapshot — то есть уничтожить
    доказательную историю, чего §39.2 прямо не требует и §4.2 запрещает.

    Активные полномочия блокируют анонимизацию: человек, представляющий
    компанию прямо сейчас, не может быть анонимизирован без снятия роли —
    иначе аккаунт остался бы без ответственного представителя.
    """
    blocked: list[str] = []

    active_roles = [
        role
        for role in await session.scalars(
            select(PersonCompanyRole).where(PersonCompanyRole.person_id == person.id)
        )
        if role.valid_until is None or role.valid_until >= datetime.now(UTC).date()
    ]
    if active_roles and not force:
        blocked.append(
            f"Действуют полномочия в компаниях: "
            f"{', '.join(str(r.company_id) for r in active_roles)}"
        )

    open_cases = list(
        await session.scalars(
            select(VerificationCase).where(
                VerificationCase.person_id == person.id,
                VerificationCase.status == "submitted",
            )
        )
    )
    if open_cases and not force:
        blocked.append(
            f"Есть отправленные верификации без ответа: "
            f"{', '.join(f'#{c.attempt_number}' for c in open_cases)}"
        )

    if blocked:
        return ErasureReport(person.id, [], 0, blocked)

    anonymized = []
    for field, value in (
        ("first_name", ANONYMIZED),
        ("last_name", ANONYMIZED),
        ("middle_names", None),
        ("birth_date", None),
        ("email", None),
        ("telegram", None),
        ("position", None),
        ("note", None),
        ("citizenship", None),
        ("residence_country", None),
    ):
        if getattr(person, field) not in (None, ANONYMIZED):
            setattr(person, field, value)
            anonymized.append(field)

    person.addresses.clear()
    person.status = RecordStatus.archived
    person.consent_status = ConsentStatus.withdrawn
    person.consent_withdrawn_at = datetime.now(UTC)

    # Документы личности помечаются к удалению сегодняшней датой: сам файл
    # стирает сборщик мусора по retention, а здесь фиксируется основание
    documents = list(
        await session.scalars(
            select(Document)
            .join(DocumentLink, DocumentLink.document_id == Document.id)
            .where(
                DocumentLink.entity_type == LinkedEntity.person,
                DocumentLink.entity_id == person.id,
            )
        )
    )
    today = datetime.now(UTC).date()
    for document in documents:
        if document.is_identity_document:
            document.retention_until = today
            document.check_note = (
                f"Запрошено удаление субъектом данных {today:%d.%m.%Y}: {reason}"
            )

    await session.flush()

    # В журнал уходит факт и основание, но не сами удалённые значения:
    # иначе анонимизация означала бы перенос персональных данных из карточки
    # в неудаляемый журнал
    await audit.record(
        session,
        "person.erased",
        actor=actor,
        entity_type="person",
        entity_id=person.id,
        new_values={"anonymized_fields": anonymized, "documents_marked": len(documents)},
        reason=reason,
    )
    return ErasureReport(person.id, anonymized, len(documents), [])
