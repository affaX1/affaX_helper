"""Маршруты реестра: компании, люди, телефоны, платёжные методы, документы.

Все маршруты защищены правами из §5.4a и возвращают ошибки в конверте §25.3.
Доменные исключения переводятся в HTTP здесь и только здесь — сервисы про
HTTP не знают и остаются вызываемыми из бота, воркера и импорта.
"""

from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.context import actor_from
from apps.api.registry import companies, documents, payments, people, phones
from apps.api.v1.deps import current_user, require_recent_reauth, requires
from apps.api.v1.errors import (
    ApiError,
    ChecklistBlocked,
    Conflict,
    ErrorDetail,
    Forbidden,
    NotFound,
    ValidationFailed,
)
from apps.api.v1.pagination import Page, PageParams, page_params
from packages import audit, storage
from packages.db.models import (
    AccessAction,
    CheckStatus,
    CompanyStatus,
    DocumentStatus,
    LinkedEntity,
    PaymentMethodStatus,
    PhoneStatus,
)
from packages.db.session import get_session
from packages.security import Access, Permission
from packages.validation import ValidationError

router = APIRouter(tags=["registry"])
"""Без префикса: его добавляет агрегирующий роутер пакета."""


# --------------------------------------------------------------------------- #
# Перевод доменных ошибок в HTTP
# --------------------------------------------------------------------------- #


def _as_api_error(exc: Exception) -> ApiError:
    if isinstance(exc, ValidationError):
        return ValidationFailed(str(exc), [ErrorDetail(exc.field, exc.reason)])
    if isinstance(exc, storage.RejectedFile):
        return ValidationFailed(str(exc), [ErrorDetail("file", exc.reason)])
    code = getattr(exc, "code", "STATE_CONFLICT")
    return Conflict(code, str(exc))


def _guard(exc: Exception):
    """Превратить доменное исключение в ApiError для проброса наверх."""
    return _as_api_error(exc)


# --------------------------------------------------------------------------- #
# Схемы запросов
# --------------------------------------------------------------------------- #


class AddressBody(BaseModel):
    kind: str
    country: str
    city: str
    street: str
    region: str | None = None
    postal_code: str | None = None
    building: str | None = None
    unit: str | None = None


class CompanyBody(BaseModel):
    legal_name: str = Field(min_length=1, max_length=300)
    entity_type: str
    country: str
    registration_number: str = Field(min_length=1, max_length=64)
    trading_name: str | None = None
    tax_number: str | None = None
    duns: str | None = None
    incorporation_date: date | None = None
    website: str | None = None
    corporate_email: str | None = None
    description: str | None = None
    addresses: list[AddressBody] | None = None


class StatusBody(BaseModel):
    status: str
    reason: str | None = None


class PersonBody(BaseModel):
    first_name: str = Field(min_length=1, max_length=120)
    last_name: str = Field(min_length=1, max_length=120)
    legal_basis: str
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
    addresses: list[AddressBody] | None = None


class RoleBody(BaseModel):
    company_id: int
    role: str
    valid_from: date
    valid_until: date | None = None
    authority_basis: str | None = None
    document_id: int | None = None


class ErasureBody(BaseModel):
    reason: str
    force: bool = False
    """Снять блокировку по действующим полномочиям. Требует осознанного
    решения: анонимизировать действующего представителя значит оставить
    аккаунт без ответственного лица."""


class RoleCheckBody(BaseModel):
    check_status: str
    reason: str | None = None


class PhoneBody(BaseModel):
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


class AssignmentBody(BaseModel):
    person_id: int | None = None
    company_id: int | None = None
    purpose: str | None = None


class ConfirmationBody(BaseModel):
    succeeded: bool
    note: str | None = None


class PaymentMethodBody(BaseModel):
    model_config = {"extra": "allow"}
    """Лишние поля не отбрасываются молча: они проверяются на запрещённые
    §11.2 и приводят к явной ошибке. Отбросить CVV тихо — значит сказать
    вызывающему, что данные сохранены."""

    type: str
    holder_name: str
    owner_kind: str
    card_network: str | None = None
    bank: str | None = None
    issuing_country: str | None = None
    currency: str | None = None
    owner_person_id: int | None = None
    owner_company_id: int | None = None
    last4: str | None = None
    provider_token_ref: str | None = None
    billing_address_country: str | None = None
    billing_address_city: str | None = None
    billing_address_postal_code: str | None = None
    billing_address_street: str | None = None
    added_at: date | None = None
    note: str | None = None


class PaymentBody(BaseModel):
    amount_minor: int
    currency: str
    kind: str
    payment_method_id: int | None = None
    developer_account_id: int | None = None
    paid_at: datetime | None = None
    status: str | None = None
    external_transaction_id: str | None = None
    receipt_document_id: int | None = None
    note: str | None = None


class DocumentLinkBody(BaseModel):
    entity_type: str
    entity_id: int
    note: str | None = None


class DocumentStatusBody(BaseModel):
    status: str
    note: str | None = None


# --------------------------------------------------------------------------- #
# Companies
# --------------------------------------------------------------------------- #


@router.get("/companies")
async def list_companies(
    request: Request,
    query: str | None = None,
    status: str | None = None,
    country: str | None = None,
    page: PageParams = Depends(page_params),
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    rows, total = await companies.list_companies(
        session,
        query=query,
        status=_enum(CompanyStatus, status, "status"),
        country=country,
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[companies.as_dict(c) for c in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    ).as_dict()


@router.post("/companies", status_code=201)
async def create_company(
    request: Request,
    body: CompanyBody,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    data = companies.CompanyInput(
        **body.model_dump(exclude={"addresses"}),
        addresses=[companies.AddressInput(**a.model_dump()) for a in body.addresses or []],
    )
    try:
        company = await companies.create_company(session, data, actor=actor_from(request))
    except (ValidationError, companies.CompanyError) as exc:
        raise _guard(exc) from exc
    return companies.as_dict(company)


@router.get("/companies/{company_id}")
async def get_company(
    company_id: int,
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    company = await companies.get_company(session, company_id)
    if company is None:
        raise NotFound("Компания не найдена")
    return companies.as_dict(company)


@router.patch("/companies/{company_id}")
async def update_company(
    company_id: int,
    body: CompanyBody,
    request: Request,
    reason: str | None = None,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    company = await companies.get_company(session, company_id)
    if company is None:
        raise NotFound("Компания не найдена")

    data = companies.CompanyInput(
        **body.model_dump(exclude={"addresses"}),
        addresses=(
            [companies.AddressInput(**a.model_dump()) for a in body.addresses]
            if body.addresses is not None
            else None
        ),
    )
    try:
        company = await companies.update_company(
            session, company, data, reason=reason, actor=actor_from(request)
        )
    except (ValidationError, companies.CompanyError) as exc:
        raise _guard(exc) from exc
    return companies.as_dict(company)


@router.post("/companies/{company_id}/transitions")
async def change_company_status(
    company_id: int,
    body: StatusBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    company = await companies.get_company(session, company_id)
    if company is None:
        raise NotFound("Компания не найдена")
    try:
        company = await companies.change_status(
            session,
            company,
            _enum(CompanyStatus, body.status, "status"),
            reason=body.reason,
            actor=actor_from(request),
        )
    except companies.CompanyError as exc:
        raise _guard(exc) from exc
    return companies.as_dict(company)


@router.post("/companies/{company_id}/run-checks")
async def run_company_checks(
    company_id: int,
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    company = await companies.get_company(session, company_id)
    if company is None:
        raise NotFound("Компания не найдена")
    return (await companies.run_checks(session, company)).as_dict()


@router.get("/companies/{company_id}/documents")
async def company_documents(
    company_id: int,
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    rows = await documents.list_for_entity(session, LinkedEntity.company, company_id)
    return {"items": [documents.as_dict(d) for d in rows]}


# --------------------------------------------------------------------------- #
# People
# --------------------------------------------------------------------------- #


@router.get("/people")
async def list_people(
    query: str | None = None,
    company_id: int | None = None,
    page: PageParams = Depends(page_params),
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    rows, total = await people.list_people(
        session, query=query, company_id=company_id, limit=page.limit, offset=page.offset
    )
    return Page(
        items=[people.as_dict(p) for p in rows], total=total, limit=page.limit, offset=page.offset
    ).as_dict()


@router.post("/people", status_code=201)
async def create_person(
    body: PersonBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    data = people.PersonInput(
        **body.model_dump(exclude={"addresses"}),
        addresses=[people.PersonAddressInput(**a.model_dump()) for a in body.addresses or []],
    )
    try:
        person = await people.create_person(session, data, actor=actor_from(request))
    except (ValidationError, people.PersonError) as exc:
        raise _guard(exc) from exc
    return people.as_dict(person)


@router.get("/people/{person_id}")
async def get_person(
    person_id: int,
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    person = await people.get_person(session, person_id)
    if person is None:
        raise NotFound("Человек не найден")
    return people.as_dict(person)


@router.patch("/people/{person_id}")
async def update_person(
    person_id: int,
    body: PersonBody,
    request: Request,
    reason: str | None = None,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    person = await people.get_person(session, person_id)
    if person is None:
        raise NotFound("Человек не найден")
    data = people.PersonInput(
        **body.model_dump(exclude={"addresses"}),
        addresses=(
            [people.PersonAddressInput(**a.model_dump()) for a in body.addresses]
            if body.addresses is not None
            else None
        ),
    )
    try:
        person = await people.update_person(
            session, person, data, reason=reason, actor=actor_from(request)
        )
    except (ValidationError, people.PersonError) as exc:
        raise _guard(exc) from exc
    return people.as_dict(person)


@router.post("/people/{person_id}/consent-withdrawal")
async def withdraw_consent(
    person_id: int,
    request: Request,
    reason: str | None = None,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Зафиксировать отзыв согласия на обработку данных (§39.2)."""
    person = await people.get_person(session, person_id)
    if person is None:
        raise NotFound("Человек не найден")
    person = await people.withdraw_consent(
        session, person, reason=reason, actor=actor_from(request)
    )
    return people.as_dict(person)


@router.get("/people/{person_id}/data-export", dependencies=[Depends(require_recent_reauth)])
async def export_person_data(
    person_id: int,
    request: Request,
    access: Access = Depends(requires(Permission.sensitive_read)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Копия хранимых персональных данных по запросу субъекта (§39.2).

    Требует повторного подтверждения личности и права на чувствительные
    данные: выгрузка содержит всё, что система знает о человеке.
    """
    if access is Access.metadata_only:
        raise Forbidden("Роли доступны только метаданные")

    from apps.api import privacy

    payload = await privacy.export_person_data(session, person_id)
    if not payload:
        raise NotFound("Человек не найден")

    await audit.record(
        session,
        "person.data_exported",
        actor=actor_from(request),
        entity_type="person",
        entity_id=person_id,
        reason="Запрос субъекта персональных данных (§39.2)",
    )
    return payload


@router.post("/people/{person_id}/erasure", dependencies=[Depends(require_recent_reauth)])
async def erase_person(
    person_id: int,
    body: ErasureBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Удаление или анонимизация персональных данных (§39.2).

    Audit Log и данные, необходимые налоговой отчётности, сохраняются —
    это прямое исключение из §39.2.
    """
    from apps.api import privacy

    person = await people.get_person(session, person_id)
    if person is None:
        raise NotFound("Человек не найден")
    if not (body.reason or "").strip():
        raise ValidationFailed(
            "Основание обязательно", [ErrorDetail("reason", "required")]
        )

    report = await privacy.erase_person(
        session, person, reason=body.reason, actor=actor_from(request), force=body.force
    )
    if report.blocked_by:
        raise Conflict("ERASURE_BLOCKED", "; ".join(report.blocked_by))

    return {
        "person_id": report.person_id,
        "anonymized_fields": report.anonymized_fields,
        "documents_marked_for_deletion": report.documents_marked,
    }


@router.post("/people/{person_id}/roles", status_code=201)
async def assign_role(
    person_id: int,
    body: RoleBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        role = await people.assign_role(
            session,
            people.RoleInput(person_id=person_id, **body.model_dump()),
            actor=actor_from(request),
        )
    except (ValidationError, people.PersonError) as exc:
        raise _guard(exc) from exc
    return {
        "id": role.id,
        "person_id": role.person_id,
        "company_id": role.company_id,
        "role": role.role.value,
        "check_status": role.check_status.value,
    }


@router.post("/people/{person_id}/roles/{role_id}/check")
async def confirm_role(
    person_id: int,
    role_id: int,
    body: RoleCheckBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    person = await people.get_person(session, person_id)
    if person is None:
        raise NotFound("Человек не найден")
    role = next((r for r in person.company_roles if r.id == role_id), None)
    if role is None:
        raise NotFound("Роль не найдена")

    try:
        role = await people.confirm_role(
            session,
            role,
            _enum(CheckStatus, body.check_status, "check_status"),
            reason=body.reason,
            actor=actor_from(request),
        )
    except people.PersonError as exc:
        raise _guard(exc) from exc
    return {"id": role.id, "check_status": role.check_status.value}


@router.post("/people/{person_id}/run-checks")
async def run_person_checks(
    person_id: int,
    company_id: int | None = None,
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    person = await people.get_person(session, person_id)
    if person is None:
        raise NotFound("Человек не найден")
    return (await people.run_checks(session, person, company_id)).as_dict()


# --------------------------------------------------------------------------- #
# Phones
# --------------------------------------------------------------------------- #


@router.get("/phones")
async def list_phones(
    query: str | None = None,
    status: str | None = None,
    page: PageParams = Depends(page_params),
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    rows, total = await phones.list_phones(
        session,
        query=query,
        status=_enum(PhoneStatus, status, "status"),
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[phones.as_dict(p) for p in rows], total=total, limit=page.limit, offset=page.offset
    ).as_dict()


@router.post("/phones", status_code=201)
async def create_phone(
    body: PhoneBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        phone = await phones.create_phone(
            session, phones.PhoneInput(**body.model_dump()), actor=actor_from(request)
        )
    except (ValidationError, phones.PhoneError) as exc:
        raise _guard(exc) from exc
    return phones.as_dict(phone)


@router.get("/phones/{phone_id}")
async def get_phone(
    phone_id: int,
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    phone = await phones.get_phone(session, phone_id)
    if phone is None:
        raise NotFound("Номер не найден")
    return phones.as_dict(phone)


@router.post("/phones/{phone_id}/assignments", status_code=201)
async def assign_phone(
    phone_id: int,
    body: AssignmentBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        await phones.assign(
            session,
            phones.AssignmentInput(phone_id=phone_id, **body.model_dump()),
            actor=actor_from(request),
        )
    except (ValidationError, phones.PhoneError) as exc:
        raise _guard(exc) from exc
    phone = await phones.get_phone(session, phone_id)
    return phones.as_dict(phone)


@router.post("/phones/{phone_id}/confirmations")
async def record_phone_confirmation(
    phone_id: int,
    body: ConfirmationBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Записать итог подтверждения доступа к номеру.

    Тело содержит только `succeeded` и примечание: поля под сам SMS-код нет,
    поэтому сохранить его невозможно (§10.3).
    """
    phone = await phones.get_phone(session, phone_id)
    if phone is None:
        raise NotFound("Номер не найден")
    phone = await phones.record_confirmation(
        session, phone, succeeded=body.succeeded, note=body.note, actor=actor_from(request)
    )
    return phones.as_dict(phone)


@router.post("/phones/{phone_id}/transitions")
async def change_phone_status(
    phone_id: int,
    body: StatusBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    phone = await phones.get_phone(session, phone_id)
    if phone is None:
        raise NotFound("Номер не найден")
    phone = await phones.change_status(
        session,
        phone,
        _enum(PhoneStatus, body.status, "status"),
        reason=body.reason,
        actor=actor_from(request),
    )
    return phones.as_dict(phone)


# --------------------------------------------------------------------------- #
# Payment methods
# --------------------------------------------------------------------------- #


@router.get("/payment-methods")
async def list_payment_methods(
    company_id: int | None = None,
    person_id: int | None = None,
    status: str | None = None,
    page: PageParams = Depends(page_params),
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    rows, total = await payments.list_methods(
        session,
        owner_company_id=company_id,
        owner_person_id=person_id,
        status=_enum(PaymentMethodStatus, status, "status"),
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[payments.as_dict(m) for m in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    ).as_dict()


@router.post("/payment-methods", status_code=201)
async def create_payment_method(
    body: PaymentMethodBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    raw = body.model_dump()
    known = {f for f in PaymentMethodBody.model_fields}
    data = payments.PaymentMethodInput(**{k: v for k, v in raw.items() if k in known})
    try:
        method = await payments.create_method(
            session, data, raw_payload=raw, actor=actor_from(request)
        )
    except (ValidationError, payments.PaymentError) as exc:
        raise _guard(exc) from exc
    return payments.as_dict(method)


@router.post("/payments", status_code=201)
async def register_payment(
    body: PaymentBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        payment = await payments.register_payment(
            session, payments.PaymentInput(**body.model_dump()), actor=actor_from(request)
        )
    except (ValidationError, payments.PaymentError) as exc:
        raise _guard(exc) from exc
    return payments.payment_as_dict(payment)


# --------------------------------------------------------------------------- #
# Documents
# --------------------------------------------------------------------------- #


@router.post("/documents", status_code=201)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    type: str = Query(...),
    title: str | None = None,
    issuing_country: str | None = None,
    number_masked: str | None = None,
    name_in_document: str | None = None,
    issued_at: date | None = None,
    expires_at: date | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    content = await file.read(storage.MAX_DOCUMENT_BYTES + 1)
    links = (
        [documents.LinkInput(entity_type=entity_type, entity_id=entity_id)]
        if entity_type and entity_id
        else []
    )
    try:
        document = await documents.upload(
            session,
            documents.DocumentInput(
                type=type,
                title=title,
                issuing_country=issuing_country,
                number_masked=number_masked,
                name_in_document=name_in_document,
                issued_at=issued_at,
                expires_at=expires_at,
            ),
            content=content,
            filename=file.filename or "document",
            declared_mime=file.content_type,
            links=links,
            actor=actor_from(request),
        )
    except (ValidationError, storage.RejectedFile, documents.DocumentError) as exc:
        raise _guard(exc) from exc
    return documents.as_dict(document)


@router.get("/documents/{document_id}")
async def get_document(
    document_id: int,
    request: Request,
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    document = await documents.get_document(session, document_id)
    if document is None:
        raise NotFound("Документ не найден")

    # Метаданные документа личности видны и аудитору (§5.4a), но сам просмотр
    # карточки уже событие для журнала (§9.4)
    await documents.log_access(
        session, document, AccessAction.view_metadata, actor=actor_from(request)
    )
    return documents.as_dict(document)


@router.post("/documents/{document_id}/versions", status_code=201)
async def add_document_version(
    document_id: int,
    request: Request,
    file: UploadFile = File(...),
    reason: str | None = None,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    document = await documents.get_document(session, document_id)
    if document is None:
        raise NotFound("Документ не найден")

    content = await file.read(storage.MAX_DOCUMENT_BYTES + 1)
    try:
        await documents.add_version(
            session,
            document,
            content=content,
            filename=file.filename or "document",
            declared_mime=file.content_type,
            reason=reason,
            actor=actor_from(request),
        )
    except (ValidationError, storage.RejectedFile) as exc:
        raise _guard(exc) from exc
    return documents.as_dict(document)


@router.post("/documents/{document_id}/links", status_code=201)
async def link_document(
    document_id: int,
    body: DocumentLinkBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    document = await documents.get_document(session, document_id)
    if document is None:
        raise NotFound("Документ не найден")
    try:
        await documents.attach(
            session,
            document,
            documents.LinkInput(**body.model_dump()),
            actor=actor_from(request),
        )
    except ValidationError as exc:
        raise _guard(exc) from exc
    return documents.as_dict(document)


@router.post("/documents/{document_id}/status")
async def set_document_status(
    document_id: int,
    body: DocumentStatusBody,
    request: Request,
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    document = await documents.get_document(session, document_id)
    if document is None:
        raise NotFound("Документ не найден")
    document = await documents.set_status(
        session,
        document,
        _enum(DocumentStatus, body.status, "status"),
        note=body.note,
        actor=actor_from(request),
    )
    return documents.as_dict(document)


@router.post("/documents/{document_id}/download-link", dependencies=[Depends(require_recent_reauth)])
async def create_download_link(
    document_id: int,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.sensitive_read)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Временная ссылка на файл (§19.3): не дольше 15 минут, с повторным
    подтверждением личности и записью в журнал."""
    if access is Access.metadata_only:
        # Аудитор видит карточку, но не содержимое: §5.4a «только просмотр
        # метаданных». Отказ здесь, а не при скачивании, — чтобы ссылка,
        # которую нельзя использовать, вообще не создавалась
        raise Forbidden("Роли доступны только метаданные документа")

    document = await documents.get_document(session, document_id)
    if document is None:
        raise NotFound("Документ не найден")
    try:
        token = await documents.issue_download_link(session, document, actor=actor_from(request))
    except documents.DocumentError as exc:
        raise ChecklistBlocked(exc.code, str(exc)) from exc

    return {"token": token, "expires_in": storage.LINK_TTL_SECONDS}


@router.get("/documents/download/{token}")
async def download_document(
    token: str,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.sensitive_read)),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Скачивание по временной ссылке.

    Вход всё равно обязателен: подписанный токен подтверждает, что ссылку
    выдали, но не то, что её предъявил тот же человек. Пересланная ссылка не
    должна работать в чужой сессии.
    """
    try:
        document_id, version_id = storage.verify_link_token(token)
    except storage.RejectedFile as exc:
        raise _guard(exc) from exc

    document = await documents.get_document(session, document_id)
    version = await documents.get_version(session, version_id)
    if document is None or version is None or version.document_id != document.id:
        raise NotFound("Документ не найден")

    content = await documents.read_file(session, document, version, actor=actor_from(request))
    return Response(
        content=content,
        media_type=version.mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{version.version}-{version.filename}"',
            # Кэш браузера хранит файл на диске в открытом виде; для паспорта
            # это ровно то, чего §19.3 старается избежать
            "Cache-Control": "no-store",
        },
    )


def _enum(enum_class, value, field: str):
    """Строка запроса в значение перечисления, либо понятная ошибка."""
    if value is None or value == "":
        return None
    try:
        return enum_class(value)
    except ValueError as exc:
        allowed = ", ".join(item.value for item in enum_class)
        raise ValidationFailed(
            f"Недопустимое значение «{value}». Допустимые: {allowed}",
            [ErrorDetail(field, "unknown_value")],
        ) from exc
