"""Операции над телефонными номерами (ТЗ §10).

SMS-коды здесь не появляются ни в каком виде (§10.3). Фиксируется только факт
успешного или неуспешного подтверждения — этого достаточно, чтобы объяснить
исход верификации, и недостаточно, чтобы кому-то войти в чужой аккаунт.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from packages import audit, validation
from packages.audit import ActorContext
from packages.db.models import OwnerKind, Phone, PhoneAssignment, PhoneStatus, PhoneType
from packages.validation import ValidationError


class PhoneError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass
class PhoneInput:
    number: str
    country: str
    type: str
    carrier: str | None = None
    purpose: str | None = None
    owner_kind: str | None = None
    owner_person_id: int | None = None
    owner_company_id: int | None = None
    activated_at: date | None = None
    note: str | None = None


@dataclass
class AssignmentInput:
    phone_id: int
    person_id: int | None = None
    company_id: int | None = None
    purpose: str | None = None


async def create_phone(
    session: AsyncSession, data: PhoneInput, *, actor: ActorContext | None = None
) -> Phone:
    fields = _normalize(data)

    existing = await session.scalar(
        select(Phone).where(Phone.number_e164 == fields["number_e164"])
    )
    if existing is not None:
        raise PhoneError(
            "PHONE_DUPLICATE",
            f"Номер уже заведён: #{existing.id}, статус {existing.status.value}",
        )

    phone = Phone(**fields, status=PhoneStatus.available)
    # История назначений у нового номера пуста, но коллекцию нужно
    # инициализировать явно: иначе первое же чтение в `as_dict` уйдёт в базу
    # ленивой загрузкой, недопустимой в асинхронной сессии
    phone.assignments = []
    session.add(phone)
    await session.flush()

    await audit.record(
        session,
        "phone.created",
        actor=actor,
        entity_type="phone",
        entity_id=phone.id,
        new_values={"number_e164": phone.number_e164, "status": phone.status.value},
    )
    return phone


async def assign(
    session: AsyncSession, data: AssignmentInput, *, actor: ActorContext | None = None
) -> PhoneAssignment:
    """Назначить номер человеку или компании.

    Прежнее назначение закрывается датой, а не удаляется (§10.3): история
    объясняет, кому номер принадлежал в момент прошлой верификации, а без неё
    отказ Google годичной давности разобрать нечем.
    """
    if (data.person_id is None) == (data.company_id is None):
        raise ValidationError(
            "person_id",
            "exactly_one_owner",
            "Укажите либо человека, либо компанию — ровно одно из двух",
        )

    # Именно get_phone, а не session.get: ниже перебирается история
    # назначений, и без предзагрузки это ленивый запрос из асинхронной сессии
    phone = await get_phone(session, data.phone_id)
    if phone is None:
        raise PhoneError("PHONE_NOT_FOUND", "Номер не найден")
    if phone.status in {PhoneStatus.retired, PhoneStatus.access_lost}:
        raise PhoneError(
            "PHONE_NOT_ASSIGNABLE",
            f"Номер в статусе {phone.status.value} нельзя назначить",
        )

    now = datetime.now(UTC)
    for previous in phone.assignments:
        if previous.released_at is None:
            previous.released_at = now

    assignment = PhoneAssignment(
        phone_id=phone.id,
        person_id=data.person_id,
        company_id=data.company_id,
        purpose=(data.purpose or "").strip() or None,
        assigned_at=now,
    )
    session.add(assignment)

    phone.status = PhoneStatus.assigned
    phone.owner_kind = OwnerKind.person if data.person_id else OwnerKind.company
    phone.owner_person_id = data.person_id
    phone.owner_company_id = data.company_id
    await session.flush()

    await audit.record(
        session,
        "phone.assigned",
        actor=actor,
        entity_type="phone",
        entity_id=phone.id,
        new_values={"owner_kind": phone.owner_kind.value},
        links={"person_id": data.person_id, "company_id": data.company_id},
    )
    return assignment


async def record_confirmation(
    session: AsyncSession,
    phone: Phone,
    *,
    succeeded: bool,
    note: str | None = None,
    actor: ActorContext | None = None,
) -> Phone:
    """Записать итог подтверждения доступа к номеру.

    Принимается только булев результат: параметра под код подтверждения у
    функции нет, поэтому сохранить его невозможно даже по ошибке (§10.3).
    """
    now = datetime.now(UTC)
    current = next((a for a in phone.assignments if a.released_at is None), None)
    if current is not None:
        current.confirmation_succeeded = succeeded
        current.confirmed_at = now
        if note:
            current.note = note.strip()[:2000]

    phone.status = PhoneStatus.verified if succeeded else PhoneStatus.verification_pending
    if succeeded:
        phone.access_confirmed_at = now

    await audit.record(
        session,
        "phone.confirmation_recorded",
        actor=actor,
        entity_type="phone",
        entity_id=phone.id,
        new_values={"succeeded": succeeded, "status": phone.status.value},
    )
    await session.flush()
    return phone


async def change_status(
    session: AsyncSession,
    phone: Phone,
    target: PhoneStatus,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> Phone:
    previous = phone.status
    phone.status = target
    if target in {PhoneStatus.retired, PhoneStatus.access_lost}:
        now = datetime.now(UTC)
        for assignment in phone.assignments:
            if assignment.released_at is None:
                assignment.released_at = now

    await audit.record(
        session,
        "phone.status_changed",
        actor=actor,
        entity_type="phone",
        entity_id=phone.id,
        old_values={"status": previous.value},
        new_values={"status": target.value},
        reason=reason,
    )
    await session.flush()
    return phone


async def get_phone(session: AsyncSession, phone_id: int) -> Phone | None:
    return await session.scalar(
        select(Phone).options(selectinload(Phone.assignments)).where(Phone.id == phone_id)
    )


async def list_phones(
    session: AsyncSession,
    *,
    query: str | None = None,
    status: PhoneStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Phone], int]:
    conditions = []
    if status is not None:
        conditions.append(Phone.status == status)
    if query:
        digits = "".join(ch for ch in query if ch.isdigit())
        pattern = f"%{query.strip().lower()}%"
        conditions.append(
            or_(
                Phone.number_e164.like(f"%{digits}%") if digits else Phone.id.is_(None),
                func.lower(Phone.carrier).like(pattern),
                func.lower(Phone.purpose).like(pattern),
            )
        )

    total = await session.scalar(select(func.count(Phone.id)).where(*conditions)) or 0
    rows = await session.scalars(
        select(Phone)
        .where(*conditions)
        .options(selectinload(Phone.assignments))
        .order_by(Phone.number_e164)
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total


def _normalize(data: PhoneInput) -> dict:
    try:
        phone_type = PhoneType(data.type)
    except ValueError as exc:
        raise ValidationError("type", "unknown_phone_type", f"Неизвестный тип: «{data.type}»") from exc

    owner_kind = None
    if data.owner_kind:
        try:
            owner_kind = OwnerKind(data.owner_kind)
        except ValueError as exc:
            raise ValidationError(
                "owner_kind", "unknown_owner_kind", f"Неизвестный владелец: «{data.owner_kind}»"
            ) from exc

    return {
        "number_e164": validation.normalize_phone(data.number),
        "country": validation.normalize_country(data.country) or "",
        "type": phone_type,
        "carrier": (data.carrier or "").strip() or None,
        "purpose": (data.purpose or "").strip() or None,
        "owner_kind": owner_kind,
        "owner_person_id": data.owner_person_id,
        "owner_company_id": data.owner_company_id,
        "activated_at": data.activated_at,
        "note": (data.note or "").strip() or None,
    }


def as_dict(phone: Phone, *, with_history: bool = True) -> dict:
    payload = {
        "id": phone.id,
        "number_e164": phone.number_e164,
        "country": phone.country,
        "carrier": phone.carrier,
        "type": phone.type.value,
        "purpose": phone.purpose,
        "owner_kind": phone.owner_kind.value if phone.owner_kind else None,
        "owner_person_id": phone.owner_person_id,
        "owner_company_id": phone.owner_company_id,
        "status": phone.status.value,
        "activated_at": phone.activated_at.isoformat() if phone.activated_at else None,
        "access_confirmed_at": (
            phone.access_confirmed_at.isoformat() if phone.access_confirmed_at else None
        ),
        "note": phone.note,
    }
    if with_history:
        payload["assignments"] = [
            {
                "id": a.id,
                "person_id": a.person_id,
                "company_id": a.company_id,
                "purpose": a.purpose,
                "assigned_at": a.assigned_at.isoformat(),
                "released_at": a.released_at.isoformat() if a.released_at else None,
                "confirmation_succeeded": a.confirmation_succeeded,
            }
            for a in phone.assignments
        ]
    return payload
