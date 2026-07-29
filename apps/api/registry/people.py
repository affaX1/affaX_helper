"""Операции над людьми и их полномочиями в компаниях (ТЗ §9, §39)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from packages import audit, validation
from packages.audit import ActorContext
from packages.db.models import (
    AddressKind,
    CheckStatus,
    Company,
    CompanyRole,
    ConsentStatus,
    Document,
    DocumentLink,
    LegalBasis,
    LinkedEntity,
    Person,
    PersonAddress,
    PersonCompanyRole,
    RecordStatus,
)
from packages.validation import ValidationError


class PersonError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass
class PersonAddressInput:
    kind: str
    country: str
    city: str
    street: str
    region: str | None = None
    postal_code: str | None = None
    building: str | None = None
    unit: str | None = None


@dataclass
class PersonInput:
    first_name: str
    last_name: str
    legal_basis: str
    """§39.1: без основания карточка не создаётся. Поле обязательное здесь,
    а не «желательное» — это и есть требуемая блокировка."""
    middle_names: str | None = None
    birth_date: date | None = None
    citizenship: str | None = None
    residence_country: str | None = None
    email: str | None = None
    telegram: str | None = None
    position: str | None = None
    note: str | None = None
    legal_basis_note: str | None = None
    consent_status: str | None = None
    addresses: list[PersonAddressInput] | None = None


@dataclass
class RoleInput:
    person_id: int
    company_id: int
    role: str
    valid_from: date
    valid_until: date | None = None
    authority_basis: str | None = None
    document_id: int | None = None


async def create_person(
    session: AsyncSession, data: PersonInput, *, actor: ActorContext | None = None
) -> Person:
    fields = _normalize(data)
    person = Person(**fields, status=RecordStatus.draft)
    if person.consent_status is ConsentStatus.granted:
        person.consent_date = datetime.now(UTC)

    # Коллекции присваиваются до вставки: у сохранённого объекта обращение
    # к ним означало бы ленивую загрузку, недопустимую в асинхронной сессии.
    # `company_roles` пуст по определению — роли назначаются отдельным
    # действием, — но инициализировать его всё равно нужно, иначе первое же
    # чтение в `as_dict` уйдёт в базу
    person.addresses = [_build_address(a) for a in data.addresses or []]
    person.company_roles = []
    session.add(person)
    await session.flush()

    # В журнал уходят только служебные поля: имя, дата рождения и адрес — это
    # те самые персональные данные, минимизировать которые требует §4.4, и
    # дублировать их ещё и в неудаляемом журнале незачем
    await audit.record(
        session,
        "person.created",
        actor=actor,
        entity_type="person",
        entity_id=person.id,
        new_values={
            "legal_basis": person.legal_basis.value,
            "consent_status": person.consent_status.value,
            "status": person.status.value,
        },
    )
    return person


async def update_person(
    session: AsyncSession,
    person: Person,
    data: PersonInput,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> Person:
    fields = _normalize(data)
    tracked = ("legal_basis", "consent_status", "citizenship", "residence_country")
    before = {key: _plain(getattr(person, key)) for key in tracked}

    for key, value in fields.items():
        setattr(person, key, value)
    if data.addresses is not None:
        person.addresses = [_build_address(a) for a in data.addresses]

    after = {key: _plain(getattr(person, key)) for key in tracked}
    old_values, new_values = audit.diff(before, after)
    await audit.record(
        session,
        "person.updated",
        actor=actor,
        entity_type="person",
        entity_id=person.id,
        old_values=old_values,
        new_values=new_values,
        reason=reason,
    )
    await session.flush()
    return person


async def withdraw_consent(
    session: AsyncSession,
    person: Person,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> Person:
    """Зафиксировать отзыв согласия (§39.2).

    Данные не удаляются: они нужны Audit Log и прошлым snapshot верификаций,
    которые по §4.3 неизменяемы. Отзыв прекращает использование в новых
    верификациях — это проверяет `check_representative`.
    """
    person.consent_status = ConsentStatus.withdrawn
    person.consent_withdrawn_at = datetime.now(UTC)
    await audit.record(
        session,
        "person.consent_withdrawn",
        actor=actor,
        entity_type="person",
        entity_id=person.id,
        new_values={"consent_status": ConsentStatus.withdrawn.value},
        reason=reason,
    )
    await session.flush()
    return person


async def assign_role(
    session: AsyncSession, data: RoleInput, *, actor: ActorContext | None = None
) -> PersonCompanyRole:
    """Связать человека с компанией (§9.3)."""
    try:
        role_value = CompanyRole(data.role)
    except ValueError as exc:
        raise ValidationError("role", "unknown_role", f"Неизвестная роль: «{data.role}»") from exc

    if data.valid_until and data.valid_until < data.valid_from:
        raise ValidationError(
            "valid_until", "invalid_period", "Дата окончания раньше даты начала"
        )

    person = await session.get(Person, data.person_id)
    company = await session.get(Company, data.company_id)
    if person is None:
        raise PersonError("PERSON_NOT_FOUND", "Человек не найден")
    if company is None:
        raise PersonError("COMPANY_NOT_FOUND", "Компания не найдена")

    existing = await session.scalar(
        select(PersonCompanyRole).where(
            PersonCompanyRole.person_id == data.person_id,
            PersonCompanyRole.company_id == data.company_id,
            PersonCompanyRole.role == role_value,
            PersonCompanyRole.valid_from == data.valid_from,
        )
    )
    if existing is not None:
        raise PersonError("ROLE_DUPLICATE", "Такая роль уже назначена с этой же даты")

    role = PersonCompanyRole(
        person_id=data.person_id,
        company_id=data.company_id,
        role=role_value,
        valid_from=data.valid_from,
        valid_until=data.valid_until,
        authority_basis=(data.authority_basis or "").strip() or None,
        document_id=data.document_id,
        check_status=CheckStatus.pending,
    )
    session.add(role)
    await session.flush()

    await audit.record(
        session,
        "person.role_assigned",
        actor=actor,
        entity_type="person_company_role",
        entity_id=role.id,
        new_values={
            "role": role_value.value,
            "valid_from": data.valid_from.isoformat(),
            "valid_until": data.valid_until.isoformat() if data.valid_until else None,
        },
        links={"person_id": data.person_id, "company_id": data.company_id},
    )
    return role


async def confirm_role(
    session: AsyncSession,
    role: PersonCompanyRole,
    status: CheckStatus,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> PersonCompanyRole:
    """Отметить результат проверки полномочий.

    Подтверждать полномочия без документа-основания нельзя: именно на это
    подтверждение опирается критическая проверка §13.4, и подтверждение
    «на словах» сделало бы её бессмысленной.
    """
    if status is CheckStatus.confirmed and role.document_id is None:
        raise PersonError(
            "AUTHORITY_DOCUMENT_REQUIRED",
            "Подтвердить полномочия можно только при наличии документа-основания",
        )

    previous = role.check_status
    role.check_status = status
    await audit.record(
        session,
        "person.role_check_changed",
        actor=actor,
        entity_type="person_company_role",
        entity_id=role.id,
        old_values={"check_status": previous.value},
        new_values={"check_status": status.value},
        reason=reason,
        links={"person_id": role.person_id, "company_id": role.company_id},
    )
    await session.flush()
    return role


async def get_person(session: AsyncSession, person_id: int) -> Person | None:
    return await session.scalar(
        select(Person)
        .options(selectinload(Person.addresses), selectinload(Person.company_roles))
        .where(Person.id == person_id)
    )


async def list_people(
    session: AsyncSession,
    *,
    query: str | None = None,
    company_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Person], int]:
    conditions = []
    if query:
        pattern = f"%{query.strip().lower()}%"
        conditions.append(
            or_(
                func.lower(Person.last_name).like(pattern),
                func.lower(Person.first_name).like(pattern),
                func.lower(Person.email).like(pattern),
            )
        )

    base = select(Person)
    counter = select(func.count(func.distinct(Person.id)))
    if company_id is not None:
        join_on = PersonCompanyRole.person_id == Person.id
        base = base.join(PersonCompanyRole, join_on).where(
            PersonCompanyRole.company_id == company_id
        )
        counter = counter.join(PersonCompanyRole, join_on).where(
            PersonCompanyRole.company_id == company_id
        )

    total = await session.scalar(counter.where(*conditions)) or 0
    rows = await session.scalars(
        base.where(*conditions)
        .options(selectinload(Person.company_roles))
        .order_by(Person.last_name, Person.first_name)
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total


async def run_checks(
    session: AsyncSession, person: Person, company_id: int | None = None
) -> validation.CheckReport:
    role = None
    if company_id is not None:
        role = await session.scalar(
            select(PersonCompanyRole).where(
                PersonCompanyRole.person_id == person.id,
                PersonCompanyRole.company_id == company_id,
            )
        )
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
    return validation.check_representative(person, role, documents=documents)


# --- вспомогательное --------------------------------------------------------- #


def _normalize(data: PersonInput) -> dict:
    if not (data.legal_basis or "").strip():
        raise ValidationError(
            "legal_basis",
            "legal_basis_required",
            "Без правового основания обработки данных карточку создать нельзя (§39.1)",
        )
    try:
        basis = LegalBasis(data.legal_basis)
    except ValueError as exc:
        raise ValidationError(
            "legal_basis", "unknown_legal_basis", f"Неизвестное основание: «{data.legal_basis}»"
        ) from exc

    consent = ConsentStatus(data.consent_status) if data.consent_status else ConsentStatus.pending

    return {
        "first_name": validation.normalize_name(data.first_name, "first_name"),
        "last_name": validation.normalize_name(data.last_name, "last_name"),
        "middle_names": (
            validation.normalize_name(data.middle_names, "middle_names")
            if data.middle_names
            else None
        ),
        "birth_date": data.birth_date,
        "citizenship": validation.normalize_country(data.citizenship, "citizenship"),
        "residence_country": validation.normalize_country(
            data.residence_country, "residence_country"
        ),
        "email": validation.normalize_email(data.email),
        "telegram": (data.telegram or "").strip().lstrip("@") or None,
        "position": (data.position or "").strip() or None,
        "note": (data.note or "").strip() or None,
        "legal_basis": basis,
        "legal_basis_note": (data.legal_basis_note or "").strip() or None,
        "consent_status": consent,
    }


def _build_address(data: PersonAddressInput) -> PersonAddress:
    try:
        kind = AddressKind(data.kind)
    except ValueError as exc:
        raise ValidationError(
            "addresses.kind", "unknown_address_kind", f"Неизвестный тип адреса: «{data.kind}»"
        ) from exc
    return PersonAddress(
        kind=kind,
        country=validation.normalize_country(data.country, "addresses.country") or "",
        region=(data.region or "").strip() or None,
        city=validation.normalize_name(data.city, "addresses.city"),
        postal_code=(data.postal_code or "").strip() or None,
        street=validation.normalize_name(data.street, "addresses.street"),
        building=(data.building or "").strip() or None,
        unit=(data.unit or "").strip() or None,
    )


def _plain(value):
    return value.value if hasattr(value, "value") else value


def as_dict(person: Person, *, with_roles: bool = True) -> dict:
    payload = {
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
        "consent_status": person.consent_status.value,
        "status": person.status.value,
    }
    if with_roles:
        payload["roles"] = [
            {
                "id": r.id,
                "company_id": r.company_id,
                "role": r.role.value,
                "valid_from": r.valid_from.isoformat(),
                "valid_until": r.valid_until.isoformat() if r.valid_until else None,
                "check_status": r.check_status.value,
                "document_id": r.document_id,
            }
            for r in person.company_roles
        ]
    return payload
