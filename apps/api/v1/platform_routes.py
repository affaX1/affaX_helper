"""Маршруты Applications §14–§16, Publishing §17, Expenses §20, Analytics §21."""

from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api import analytics
from apps.api.context import actor_from
from apps.api.registry import applications, publishing
from apps.api.v1 import idempotency
from apps.api.v1.deps import current_user, requires
from apps.api.v1.errors import (
    ChecklistBlocked,
    Conflict,
    ErrorDetail,
    Forbidden,
    NotFound,
    ValidationFailed,
)
from apps.api.v1.pagination import Page, PageParams, page_params
from packages import audit, validation
from packages.db.models import (
    ApplicationStatus,
    Expense,
    PolicyIssue,
    PolicyIssueStatus,
    PublishingStatus,
    QaStatus,
    Track,
)
from packages.db.session import get_session
from packages.security import Access, Permission
from packages.statemachine import PublishingTransitionNotAllowed
from packages.validation import ValidationError

router = APIRouter(tags=["platform"])


# --------------------------------------------------------------------------- #
# Схемы
# --------------------------------------------------------------------------- #


class ApplicationBody(BaseModel):
    internal_name: str
    package_name: str
    store_title: str | None = None
    project_id: int | None = None
    category: str | None = None
    subcategory: str | None = None
    target_audience: str | None = None
    content_rating: str | None = None
    has_ads: bool = False
    has_in_app_purchases: bool = False
    has_user_accounts: bool = False
    collects_personal_data: bool = False
    privacy_policy_url: str | None = None
    terms_url: str | None = None
    data_safety_status: str | None = None
    developer_account_id: int | None = None
    company_id: int | None = None
    responsible_developer_id: int | None = None


class StatusBody(BaseModel):
    status: str
    reason: str | None = None


class VersionBody(BaseModel):
    version_name: str
    version_code: int | None = None
    changelog: str | None = None
    commit_hash: str | None = None
    flutter_version: str | None = None
    dart_version: str | None = None
    agp_version: str | None = None
    target_sdk: int | None = None
    min_sdk: int | None = None
    permissions: list[str] | None = None


class QaBody(BaseModel):
    qa_status: str


class LocalizationBody(BaseModel):
    locale: str
    title: str
    short_description: str
    full_description: str
    release_notes: str | None = None
    privacy_policy_url: str | None = None


class DeclarationBody(BaseModel):
    kind: str
    state: str
    payload: dict | None = None
    note: str | None = None


class AssetBody(BaseModel):
    kind: str
    locale: str | None = None
    artifact_id: int | None = None
    url: str | None = None
    position: int = 0


class SigningKeyBody(BaseModel):
    package_name: str
    alias: str
    source: str
    application_id: int | None = None
    keystore_id: int | None = None
    company_id: int | None = None
    created_on: date | None = None
    valid_until: date | None = None
    sha1_fingerprint: str | None = None
    sha256_fingerprint: str | None = None
    vault_ref: str | None = None
    note: str | None = None


class PublishingBody(BaseModel):
    application_id: int
    application_version_id: int
    developer_account_id: int
    track: str
    build_artifact_id: int | None = None
    signing_key_id: int | None = None
    countries: list[str] | None = None
    staged_rollout_percent: int | None = None
    responsible_id: int | None = None
    console_url: str | None = None
    comment: str | None = None


class ManualBody(BaseModel):
    codes: list[str]


class PublishingResultBody(BaseModel):
    outcome: str
    google_message: str | None = None
    policy_category: str | None = None
    comment: str | None = None
    responded_at: datetime | None = None


class PolicyIssueBody(BaseModel):
    category: str
    summary: str
    details: str | None = None
    responsible_id: int | None = None


class PolicyIssueResolveBody(BaseModel):
    status: str
    resolution: str | None = None


class ExpenseBody(BaseModel):
    amount_minor: int
    currency: str
    spent_on: date
    category: str
    company_id: int | None = None
    developer_account_id: int | None = None
    application_id: int | None = None
    vendor: str | None = None
    payment_method_id: int | None = None
    receipt_document_id: int | None = None
    note: str | None = None


EXPENSE_CATEGORIES = (
    "registration_fee",
    "legal_documents",
    "duns",
    "development",
    "design",
    "localization",
    "testing",
    "infrastructure",
    "support",
    "other",
)
"""§20.2. Список закрытый: свободная категория превращает отчёт §21.4 в
набор синонимов одного и того же расхода."""


def _guard(exc: Exception):
    if isinstance(exc, ValidationError):
        return ValidationFailed(str(exc), [ErrorDetail(exc.field, exc.reason)])
    if isinstance(exc, PublishingTransitionNotAllowed):
        return Conflict(exc.code, str(exc))
    if isinstance(exc, publishing.PublishingError) and exc.code == "PUBLISHING_CHECKLIST_BLOCKED":
        return ChecklistBlocked(
            exc.code, str(exc), [ErrorDetail(d["field"], d["reason"]) for d in exc.details]
        )
    return Conflict(getattr(exc, "code", "STATE_CONFLICT"), str(exc))


def _enum(enum_class, value, field: str):
    if not value:
        return None
    try:
        return enum_class(value)
    except ValueError as exc:
        allowed = ", ".join(item.value for item in enum_class)
        raise ValidationFailed(
            f"Недопустимое значение «{value}». Допустимые: {allowed}",
            [ErrorDetail(field, "unknown_value")],
        ) from exc


# --------------------------------------------------------------------------- #
# Applications §14
# --------------------------------------------------------------------------- #


@router.get("/applications")
async def list_applications(
    request: Request,
    query: str | None = None,
    status: str | None = None,
    developer_account_id: int | None = None,
    page: PageParams = Depends(page_params),
    access: Access = Depends(requires(Permission.applications_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = request.state.user
    rows, total = await applications.list_applications(
        session,
        query=query,
        status=_enum(ApplicationStatus, status, "status"),
        developer_account_id=developer_account_id,
        # §5.4a: разработчик видит только свои приложения
        responsible_developer_id=user.id if access is Access.own else None,
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[applications.as_dict(a, with_details=False) for a in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    ).as_dict()


@router.post("/applications", status_code=201)
async def create_application(
    body: ApplicationBody,
    request: Request,
    access: Access = Depends(requires(Permission.applications_build)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        application = await applications.create_application(
            session, applications.ApplicationInput(**body.model_dump()), actor=actor_from(request)
        )
    except (ValidationError, applications.ApplicationError) as exc:
        raise _guard(exc) from exc
    return applications.as_dict(application)


async def _load_application(session: AsyncSession, application_id: int, access: Access, user):
    application = await applications.get_application(session, application_id)
    if application is None:
        raise NotFound("Приложение не найдено")
    if access is Access.own and application.responsible_developer_id != user.id:
        # 404, а не 403: существование чужой карточки — тоже информация
        raise NotFound("Приложение не найдено")
    return application


@router.get("/applications/{application_id}")
async def get_application(
    application_id: int,
    request: Request,
    access: Access = Depends(requires(Permission.applications_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    application = await _load_application(session, application_id, access, request.state.user)
    return applications.as_dict(application)


@router.patch("/applications/{application_id}")
async def update_application(
    application_id: int,
    body: ApplicationBody,
    request: Request,
    reason: str | None = None,
    access: Access = Depends(requires(Permission.applications_build)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    application = await _load_application(session, application_id, access, request.state.user)
    try:
        application = await applications.update_application(
            session,
            application,
            applications.ApplicationInput(**body.model_dump()),
            reason=reason,
            actor=actor_from(request),
        )
    except (ValidationError, applications.ApplicationError) as exc:
        raise _guard(exc) from exc
    return applications.as_dict(application)


@router.post("/applications/{application_id}/transitions")
async def change_application_status(
    application_id: int,
    body: StatusBody,
    request: Request,
    access: Access = Depends(requires(Permission.applications_build)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    application = await _load_application(session, application_id, access, request.state.user)
    try:
        application = await applications.change_status(
            session,
            application,
            _enum(ApplicationStatus, body.status, "status"),
            reason=body.reason,
            actor=actor_from(request),
        )
    except applications.ApplicationError as exc:
        raise _guard(exc) from exc
    return applications.as_dict(application)


@router.post("/applications/{application_id}/versions", status_code=201)
async def add_version(
    application_id: int,
    body: VersionBody,
    request: Request,
    access: Access = Depends(requires(Permission.applications_build)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    application = await _load_application(session, application_id, access, request.state.user)
    try:
        version = await applications.add_version(
            session, application, applications.VersionInput(**body.model_dump()),
            actor=actor_from(request),
        )
    except (ValidationError, applications.ApplicationError) as exc:
        raise _guard(exc) from exc
    return applications.version_as_dict(version)


@router.post("/applications/{application_id}/versions/{version_id}/qa")
async def set_qa(
    application_id: int,
    version_id: int,
    body: QaBody,
    request: Request,
    access: Access = Depends(requires(Permission.applications_build)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    application = await _load_application(session, application_id, access, request.state.user)
    version = next((v for v in application.versions if v.id == version_id), None)
    if version is None:
        raise NotFound("Версия не найдена")
    version = await applications.set_qa_status(
        session, version, _enum(QaStatus, body.qa_status, "qa_status"), actor=actor_from(request)
    )
    return applications.version_as_dict(version)


@router.put("/applications/{application_id}/localizations")
async def set_localization(
    application_id: int,
    body: LocalizationBody,
    request: Request,
    access: Access = Depends(requires(Permission.applications_build)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    application = await _load_application(session, application_id, access, request.state.user)
    try:
        await applications.set_localization(
            session, application, applications.LocalizationInput(**body.model_dump()),
            actor=actor_from(request),
        )
    except ValidationError as exc:
        raise _guard(exc) from exc
    return applications.as_dict(application)


@router.put("/applications/{application_id}/declarations")
async def set_declaration(
    application_id: int,
    body: DeclarationBody,
    request: Request,
    access: Access = Depends(requires(Permission.applications_build)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    application = await _load_application(session, application_id, access, request.state.user)
    try:
        await applications.set_declaration(
            session, application, applications.DeclarationInput(**body.model_dump()),
            actor=actor_from(request),
        )
    except ValidationError as exc:
        raise _guard(exc) from exc
    return applications.as_dict(application)


@router.post("/applications/{application_id}/assets", status_code=201)
async def add_asset(
    application_id: int,
    body: AssetBody,
    request: Request,
    access: Access = Depends(requires(Permission.applications_build)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    application = await _load_application(session, application_id, access, request.state.user)
    try:
        await applications.add_asset(
            session, application, actor=actor_from(request), **body.model_dump()
        )
    except ValidationError as exc:
        raise _guard(exc) from exc
    return applications.as_dict(application)


# --------------------------------------------------------------------------- #
# Signing keys §16
# --------------------------------------------------------------------------- #


@router.get("/signing-keys")
async def list_signing_keys(
    package_name: str,
    access: Access = Depends(requires(Permission.applications_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """История ключей для package name (§16.2)."""
    keys = await applications.signing_key_history(session, package_name)
    return {"items": [applications.signing_key_as_dict(k) for k in keys]}


@router.post("/signing-keys", status_code=201)
async def register_signing_key(
    body: SigningKeyBody,
    request: Request,
    access: Access = Depends(requires(Permission.sensitive_read)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if access is not Access.full:
        raise Forbidden("Управление ключами подписи доступно не этой роли")
    try:
        key = await applications.register_signing_key(
            session, applications.SigningKeyInput(**body.model_dump()), actor=actor_from(request)
        )
    except (ValidationError, applications.ApplicationError) as exc:
        raise _guard(exc) from exc
    return applications.signing_key_as_dict(key)


# --------------------------------------------------------------------------- #
# Publishing §17
# --------------------------------------------------------------------------- #


@router.get("/publishing-cases")
async def list_publishing_cases(
    application_id: int | None = None,
    developer_account_id: int | None = None,
    status: str | None = None,
    track: str | None = None,
    page: PageParams = Depends(page_params),
    access: Access = Depends(requires(Permission.developer_accounts_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if access is Access.own:
        return Page(items=[], total=0, limit=page.limit, offset=page.offset).as_dict()

    rows, total = await publishing.list_cases(
        session,
        application_id=application_id,
        developer_account_id=developer_account_id,
        status=_enum(PublishingStatus, status, "status"),
        track=_enum(Track, track, "track"),
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[publishing.as_dict(c) for c in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    ).as_dict()


@router.post("/publishing-cases", status_code=201)
async def create_publishing_case(
    body: PublishingBody,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.publishing_submit)),
    session: AsyncSession = Depends(get_session),
):
    payload = body.model_dump()
    key = idempotency.key_from(request)
    stored = await idempotency.replay(session, key, "publishing-cases.create", payload)
    if stored is not None:
        return JSONResponse(stored.body, status_code=stored.status_code)

    try:
        case = await publishing.create_case(
            session, publishing.CaseInput(**payload), actor=actor_from(request)
        )
    except (ValidationError, publishing.PublishingError) as exc:
        raise _guard(exc) from exc

    body_out = publishing.as_dict(case)
    await idempotency.remember(
        session, key, "publishing-cases.create", payload,
        status_code=201, body=body_out, user_id=user.id,
    )
    return JSONResponse(body_out, status_code=201)


async def _load_case(session: AsyncSession, case_id: int, access: Access, user):
    case = await publishing.get_case(session, case_id)
    if case is None:
        raise NotFound("Публикация не найдена")
    # §5.4a: у оператора отправка «ограничено ролью ответственный»
    if access is Access.own and case.responsible_id != user.id:
        raise Forbidden("Отправлять можно только публикации, где вы ответственный")
    return case


@router.get("/publishing-cases/{case_id}")
async def get_publishing_case(
    case_id: int,
    access: Access = Depends(requires(Permission.developer_accounts_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if access is Access.own:
        raise NotFound("Публикация не найдена")
    case = await publishing.get_case(session, case_id)
    if case is None:
        raise NotFound("Публикация не найдена")
    return publishing.as_dict(case)


@router.post("/publishing-cases/{case_id}/run-checks")
async def run_publishing_checks(
    case_id: int,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.publishing_submit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    case = await _load_case(session, case_id, access, user)
    try:
        report = await publishing.run_checks(session, case, actor=actor_from(request))
    except publishing.PublishingError as exc:
        raise _guard(exc) from exc
    return {"case": publishing.as_dict(case), **report.as_dict()}


@router.post("/publishing-cases/{case_id}/manual-confirmations")
async def confirm_publishing_manual(
    case_id: int,
    body: ManualBody,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.publishing_submit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    case = await _load_case(session, case_id, access, user)
    try:
        await publishing.confirm_manual(session, case, body.codes, actor=actor_from(request))
    except ValidationError as exc:
        raise _guard(exc) from exc
    return publishing.as_dict(case)


@router.post("/publishing-cases/{case_id}/transitions")
async def change_publishing_status(
    case_id: int,
    body: StatusBody,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.publishing_submit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    case = await _load_case(session, case_id, access, user)
    try:
        case = await publishing.transition(
            session,
            case,
            _enum(PublishingStatus, body.status, "status"),
            reason=body.reason,
            actor=actor_from(request),
        )
    except PublishingTransitionNotAllowed as exc:
        raise _guard(exc) from exc
    return publishing.as_dict(case)


@router.post("/publishing-cases/{case_id}/submit")
async def submit_publishing(
    case_id: int,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.publishing_submit)),
    session: AsyncSession = Depends(get_session),
):
    key = idempotency.key_from(request)
    stored = await idempotency.replay(session, key, f"publishing-cases.{case_id}.submit", {})
    if stored is not None:
        return JSONResponse(stored.body, status_code=stored.status_code)

    case = await _load_case(session, case_id, access, user)
    try:
        case = await publishing.submit(session, case, actor=actor_from(request))
    except publishing.PublishingError as exc:
        raise _guard(exc) from exc

    body_out = publishing.as_dict(case)
    await idempotency.remember(
        session, key, f"publishing-cases.{case_id}.submit", {},
        status_code=200, body=body_out, user_id=user.id,
    )
    return JSONResponse(body_out, status_code=200)


@router.post("/publishing-cases/{case_id}/result")
async def record_publishing_result(
    case_id: int,
    body: PublishingResultBody,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.publishing_submit)),
    session: AsyncSession = Depends(get_session),
):
    payload = body.model_dump(mode="json")
    key = idempotency.key_from(request)
    stored = await idempotency.replay(session, key, f"publishing-cases.{case_id}.result", payload)
    if stored is not None:
        return JSONResponse(stored.body, status_code=stored.status_code)

    case = await _load_case(session, case_id, access, user)
    try:
        case = await publishing.record_result(
            session, case, publishing.ResultInput(**body.model_dump()), actor=actor_from(request)
        )
    except (ValidationError, publishing.PublishingError) as exc:
        raise _guard(exc) from exc

    body_out = publishing.as_dict(case)
    await idempotency.remember(
        session, key, f"publishing-cases.{case_id}.result", payload,
        status_code=200, body=body_out, user_id=user.id,
    )
    return JSONResponse(body_out, status_code=200)


@router.post("/publishing-cases/{case_id}/policy-issues", status_code=201)
async def add_policy_issue(
    case_id: int,
    body: PolicyIssueBody,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.publishing_submit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    case = await _load_case(session, case_id, access, user)
    try:
        await publishing.add_policy_issue(
            session, case, publishing.PolicyIssueInput(**body.model_dump()),
            actor=actor_from(request),
        )
    except ValidationError as exc:
        raise _guard(exc) from exc
    return publishing.as_dict(case)


@router.post("/policy-issues/{issue_id}/resolve")
async def resolve_policy_issue(
    issue_id: int,
    body: PolicyIssueResolveBody,
    request: Request,
    access: Access = Depends(requires(Permission.publishing_submit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    issue = await session.get(PolicyIssue, issue_id)
    if issue is None:
        raise NotFound("Претензия не найдена")
    issue = await publishing.resolve_policy_issue(
        session,
        issue,
        _enum(PolicyIssueStatus, body.status, "status"),
        resolution=body.resolution,
        actor=actor_from(request),
    )
    return {"id": issue.id, "status": issue.status.value, "resolution": issue.resolution}


# --------------------------------------------------------------------------- #
# Expenses §20
# --------------------------------------------------------------------------- #


@router.get("/expenses")
async def list_expenses(
    company_id: int | None = None,
    developer_account_id: int | None = None,
    application_id: int | None = None,
    page: PageParams = Depends(page_params),
    access: Access = Depends(requires(Permission.analytics_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    conditions = []
    if company_id is not None:
        conditions.append(Expense.company_id == company_id)
    if developer_account_id is not None:
        conditions.append(Expense.developer_account_id == developer_account_id)
    if application_id is not None:
        conditions.append(Expense.application_id == application_id)

    total = await session.scalar(select(func.count(Expense.id)).where(*conditions)) or 0
    rows = await session.scalars(
        select(Expense)
        .where(*conditions)
        .order_by(Expense.spent_on.desc())
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[
            {
                "id": e.id,
                "amount_minor": e.amount_minor,
                "currency": e.currency,
                "spent_on": e.spent_on.isoformat(),
                "category": e.category,
                "company_id": e.company_id,
                "developer_account_id": e.developer_account_id,
                "application_id": e.application_id,
                "vendor": e.vendor,
                "note": e.note,
            }
            for e in rows
        ],
        total=total,
        limit=page.limit,
        offset=page.offset,
    ).as_dict()


@router.post("/expenses", status_code=201)
async def create_expense(
    body: ExpenseBody,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.registry_edit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if body.category not in EXPENSE_CATEGORIES:
        raise ValidationFailed(
            f"Неизвестная категория. Допустимые: {', '.join(EXPENSE_CATEGORIES)}",
            [ErrorDetail("category", "unknown_category")],
        )
    if body.amount_minor <= 0:
        raise ValidationFailed(
            "Сумма должна быть больше нуля", [ErrorDetail("amount_minor", "invalid_amount")]
        )
    try:
        currency = validation.normalize_currency(body.currency) or ""
    except ValidationError as exc:
        raise _guard(exc) from exc

    expense = Expense(
        **{**body.model_dump(), "currency": currency},
        created_by_id=user.id,
    )
    session.add(expense)
    await session.flush()

    await audit.record(
        session,
        "expense.created",
        actor=actor_from(request),
        entity_type="expense",
        entity_id=expense.id,
        new_values={
            "amount_minor": expense.amount_minor,
            "currency": expense.currency,
            "category": expense.category,
        },
        links={
            "company_id": expense.company_id,
            "application_id": expense.application_id,
        },
    )
    return {"id": expense.id, "amount_minor": expense.amount_minor, "currency": expense.currency}


# --------------------------------------------------------------------------- #
# Analytics §7, §21, §22
# --------------------------------------------------------------------------- #


@router.get("/dashboard")
async def get_dashboard(
    access: Access = Depends(requires(Permission.analytics_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    return await analytics.dashboard(session)


@router.get("/analytics/verification")
async def verification_analytics(
    access: Access = Depends(requires(Permission.analytics_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    return await analytics.verification_analytics(session)


@router.get("/analytics/builds")
async def build_analytics(
    access: Access = Depends(requires(Permission.analytics_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    return await analytics.build_analytics(session)


@router.get("/analytics/publishing")
async def publishing_analytics(
    access: Access = Depends(requires(Permission.analytics_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    return await analytics.publishing_analytics(session)


@router.get("/analytics/finance")
async def finance_analytics(
    access: Access = Depends(requires(Permission.analytics_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    return await analytics.finance_analytics(session)


@router.get("/search")
async def search(
    q: str,
    access: Access = Depends(requires(Permission.registry_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Глобальный поиск §22. Чувствительные поля не индексируются."""
    return await analytics.global_search(session, q)
