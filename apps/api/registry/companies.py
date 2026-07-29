"""Операции над компаниями (ТЗ §8)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from packages import audit, validation
from packages.audit import ActorContext
from packages.db.models import (
    AddressKind,
    Company,
    CompanyAddress,
    CompanyStatus,
    Document,
    DocumentLink,
    EntityType,
    LinkedEntity,
)
from packages.validation import ValidationError

# Переходы статусов компании (§8.3). Свободная смена статуса запрещена по той
# же причине, что и у Developer Account (§12.5): статус — это утверждение о
# проделанной работе, и «closed → active» одним PATCH означало бы, что
# утверждение ничего не стоит.
ALLOWED_TRANSITIONS: dict[CompanyStatus, set[CompanyStatus]] = {
    CompanyStatus.draft: {CompanyStatus.data_collection, CompanyStatus.closed},
    CompanyStatus.data_collection: {CompanyStatus.ready_for_review, CompanyStatus.closed},
    CompanyStatus.ready_for_review: {
        CompanyStatus.verified_internally,
        CompanyStatus.data_collection,
        CompanyStatus.closed,
    },
    CompanyStatus.verified_internally: {CompanyStatus.active, CompanyStatus.data_collection},
    CompanyStatus.active: {CompanyStatus.suspended, CompanyStatus.closed},
    CompanyStatus.suspended: {CompanyStatus.active, CompanyStatus.closed},
    CompanyStatus.closed: set(),
}


class CompanyError(ValueError):
    """Нарушение правила предметной области, не отдельного поля."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass
class AddressInput:
    kind: str
    country: str
    city: str
    street: str
    region: str | None = None
    postal_code: str | None = None
    building: str | None = None
    unit: str | None = None


@dataclass
class CompanyInput:
    legal_name: str
    entity_type: str
    country: str
    registration_number: str
    trading_name: str | None = None
    tax_number: str | None = None
    duns: str | None = None
    incorporation_date: date | None = None
    website: str | None = None
    corporate_email: str | None = None
    description: str | None = None
    addresses: list[AddressInput] | None = None


async def create_company(
    session: AsyncSession, data: CompanyInput, *, actor: ActorContext | None = None
) -> Company:
    """Создать компанию.

    Дубликат отвергается до вставки, а не ловится по нарушению уникального
    ключа: ограничение в базе покрывает только пару «страна + номер», а по
    §8.5 повторной считается и компания с тем же названием в той же стране.
    """
    fields = _normalize(data)
    await _reject_duplicate(session, fields["country"], fields["registration_number"],
                            fields["legal_name"])

    company = Company(**fields, status=CompanyStatus.draft)
    # Адреса присваиваются до вставки: обращение к коллекции у уже
    # сохранённого объекта — это ленивая загрузка, а в асинхронной сессии
    # она падает MissingGreenlet. Присваивание коллекцию инициализирует,
    # каскад сохраняет её вместе с компанией
    company.addresses = [_build_address(address) for address in data.addresses or []]
    session.add(company)
    await session.flush()

    await audit.record(
        session,
        "company.created",
        actor=actor,
        entity_type="company",
        entity_id=company.id,
        new_values={**fields, "status": CompanyStatus.draft.value},
    )
    return company


async def update_company(
    session: AsyncSession,
    company: Company,
    data: CompanyInput,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> Company:
    """Изменить компанию, сохранив прежние значения в журнале (§4.2)."""
    fields = _normalize(data)
    await _reject_duplicate(
        session,
        fields["country"],
        fields["registration_number"],
        fields["legal_name"],
        exclude_id=company.id,
    )

    before = {key: _plain(getattr(company, key)) for key in fields}
    for key, value in fields.items():
        setattr(company, key, value)
    after = {key: _plain(value) for key, value in fields.items()}

    if data.addresses is not None:
        await _replace_addresses(session, company, data.addresses)

    old_values, new_values = audit.diff(before, after)
    if old_values or data.addresses is not None:
        await audit.record(
            session,
            "company.updated",
            actor=actor,
            entity_type="company",
            entity_id=company.id,
            old_values=old_values,
            new_values=new_values,
            reason=reason,
        )
    await session.flush()
    return company


async def change_status(
    session: AsyncSession,
    company: Company,
    target: CompanyStatus,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> Company:
    """Перевести компанию в другой статус по разрешённому переходу."""
    if target is company.status:
        return company
    if target not in ALLOWED_TRANSITIONS[company.status]:
        raise CompanyError(
            "COMPANY_TRANSITION_NOT_ALLOWED",
            f"Переход {company.status.value} → {target.value} не разрешён",
        )

    previous = company.status
    company.status = target
    await audit.record(
        session,
        "company.status_changed",
        actor=actor,
        entity_type="company",
        entity_id=company.id,
        old_values={"status": previous.value},
        new_values={"status": target.value},
        reason=reason,
    )
    await session.flush()
    return company


async def find_duplicates(
    session: AsyncSession,
    country: str,
    registration_number: str | None,
    legal_name: str | None,
    *,
    exclude_id: int | None = None,
) -> list[Company]:
    """Похожие компании в той же стране (§8.5, §34).

    Сравнение по названию — регистронезависимое: «ООО Ромашка» и
    «ООО РОМАШКА» заведены одной и той же компанией, и различать их значит
    получить в статистике §21 два юридических лица вместо одного.
    """
    conditions = []
    if registration_number:
        conditions.append(Company.registration_number == registration_number)
    if legal_name:
        conditions.append(Company.legal_name_key == validation.comparison_key(legal_name))
    if not conditions:
        return []

    query = select(Company).where(Company.country == country, or_(*conditions))
    if exclude_id is not None:
        query = query.where(Company.id != exclude_id)
    return list(await session.scalars(query))


async def get_company(session: AsyncSession, company_id: int) -> Company | None:
    return await session.scalar(
        select(Company)
        .options(selectinload(Company.addresses), selectinload(Company.roles))
        .where(Company.id == company_id)
    )


async def list_companies(
    session: AsyncSession,
    *,
    query: str | None = None,
    status: CompanyStatus | None = None,
    country: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Company], int]:
    """Страница списка и общее количество (§25.1)."""
    conditions = []
    if status is not None:
        conditions.append(Company.status == status)
    if country:
        conditions.append(Company.country == country.upper())
    if query:
        pattern = f"%{query.strip().lower()}%"
        conditions.append(
            or_(
                func.lower(Company.legal_name).like(pattern),
                func.lower(Company.trading_name).like(pattern),
                func.lower(Company.registration_number).like(pattern),
                Company.duns.like(f"%{query.strip()}%"),
            )
        )

    total = await session.scalar(select(func.count(Company.id)).where(*conditions)) or 0
    rows = await session.scalars(
        select(Company)
        .where(*conditions)
        .options(selectinload(Company.addresses))
        .order_by(Company.legal_name)
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total


async def run_checks(session: AsyncSession, company: Company) -> validation.CheckReport:
    """Автоматические проверки §8.5 с данными из базы."""
    documents = await _company_documents(session, company.id)
    duplicates = await find_duplicates(
        session,
        company.country,
        company.registration_number,
        company.legal_name,
        exclude_id=company.id,
    )
    return validation.check_company(company, documents=documents, duplicates=duplicates)


async def _company_documents(session: AsyncSession, company_id: int) -> list[Document]:
    return list(
        await session.scalars(
            select(Document)
            .join(DocumentLink, DocumentLink.document_id == Document.id)
            .where(
                DocumentLink.entity_type == LinkedEntity.company,
                DocumentLink.entity_id == company_id,
            )
        )
    )


# --- вспомогательное --------------------------------------------------------- #


def _normalize(data: CompanyInput) -> dict:
    try:
        entity_type = EntityType(data.entity_type)
    except ValueError as exc:
        raise ValidationError(
            "entity_type", "unknown_entity_type", f"Неизвестная форма: «{data.entity_type}»"
        ) from exc

    legal_name = validation.normalize_name(data.legal_name, "legal_name")
    return {
        "legal_name": legal_name,
        "legal_name_key": validation.comparison_key(legal_name),
        "trading_name": (
            validation.normalize_name(data.trading_name, "trading_name")
            if data.trading_name
            else None
        ),
        "entity_type": entity_type,
        "country": validation.normalize_country(data.country) or _required("country"),
        "registration_number": validation.normalize_registration_number(
            data.registration_number
        ),
        "tax_number": (data.tax_number or "").strip() or None,
        "duns": validation.normalize_duns(data.duns),
        "incorporation_date": data.incorporation_date,
        "website": validation.normalize_website(data.website),
        "corporate_email": validation.normalize_email(data.corporate_email, "corporate_email"),
        "description": (data.description or "").strip() or None,
    }


def _required(field: str):
    raise ValidationError(field, "required", "Поле обязательно")


async def _reject_duplicate(
    session: AsyncSession,
    country: str,
    registration_number: str,
    legal_name: str,
    *,
    exclude_id: int | None = None,
) -> None:
    existing = await find_duplicates(
        session, country, registration_number, legal_name, exclude_id=exclude_id
    )
    if existing:
        first = existing[0]
        raise CompanyError(
            "COMPANY_DUPLICATE",
            f"Компания уже заведена: #{first.id} «{first.legal_name}» "
            f"({first.country}, {first.registration_number})",
        )


def _build_address(data: AddressInput) -> CompanyAddress:
    try:
        kind = AddressKind(data.kind)
    except ValueError as exc:
        raise ValidationError(
            "addresses.kind", "unknown_address_kind", f"Неизвестный тип адреса: «{data.kind}»"
        ) from exc

    return CompanyAddress(
        kind=kind,
        country=validation.normalize_country(data.country, "addresses.country") or "",
        region=(data.region or "").strip() or None,
        city=validation.normalize_name(data.city, "addresses.city"),
        postal_code=(data.postal_code or "").strip() or None,
        street=validation.normalize_name(data.street, "addresses.street"),
        building=(data.building or "").strip() or None,
        unit=(data.unit or "").strip() or None,
    )


async def _replace_addresses(
    session: AsyncSession, company: Company, addresses: list[AddressInput]
) -> None:
    """Адреса заменяются целиком.

    Точечная правка потребовала бы идентификаторов адресов в форме; при этом
    прежние значения не теряются — они уходят в Audit Log вместе с событием
    изменения компании.

    Удаление и вставка разделены явным flush: без него SQLAlchemy вставляет
    новый адрес раньше, чем удаляет старый, и упирается в уникальный ключ
    «одна компания — один адрес каждого типа».
    """
    company.addresses.clear()
    await session.flush()
    company.addresses.extend(_build_address(address) for address in addresses)


def _plain(value):
    """Значение в виде, пригодном для JSON-поля журнала."""
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, date):
        return value.isoformat()
    return value


def as_dict(company: Company, *, with_addresses: bool = True) -> dict:
    """Представление для API."""
    payload = {
        "id": company.id,
        "legal_name": company.legal_name,
        "trading_name": company.trading_name,
        "entity_type": company.entity_type.value,
        "country": company.country,
        "registration_number": company.registration_number,
        "tax_number": company.tax_number,
        "duns": company.duns,
        "incorporation_date": _plain(company.incorporation_date),
        "website": company.website,
        "corporate_email": company.corporate_email,
        "status": company.status.value,
        "description": company.description,
    }
    if with_addresses:
        payload["addresses"] = [
            {**asdict(AddressInput(
                kind=a.kind.value,
                country=a.country,
                city=a.city,
                street=a.street,
                region=a.region,
                postal_code=a.postal_code,
                building=a.building,
                unit=a.unit,
            )), "id": a.id}
            for a in company.addresses
        ]
    return payload
