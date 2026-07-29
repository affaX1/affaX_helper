"""Маршруты Developer Accounts (ТЗ §12) и Timeline (§18).

Отдельный модуль от реестра: у аккаунтов другая строка матрицы §5.4a —
просмотр доступен шире, чем переходы статусов, и смешивать эти права в одном
файле значит однажды перепутать их местами.
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.context import actor_from
from apps.api.registry import accounts
from apps.api.v1.deps import requires
from apps.api.v1.errors import Conflict, ErrorDetail, NotFound, ValidationFailed
from apps.api.v1.pagination import Page, PageParams, page_params
from packages.db.models import AccountStatus
from packages.db.session import get_session
from packages.security import Access, Permission
from packages.statemachine import TransitionNotAllowed
from packages.validation import ValidationError

router = APIRouter(tags=["developer-accounts"])


class AccountBody(BaseModel):
    email: str
    account_type: str
    country: str
    platform: str | None = None
    company_id: int | None = None
    owner_person_id: int | None = None
    representative_person_id: int | None = None
    technical_admin_person_id: int | None = None
    language: str | None = None
    phone_id: int | None = None
    payment_method_id: int | None = None
    external_account_id: str | None = None
    credentials_vault_ref: str | None = None
    description: str | None = None


class TransitionBody(BaseModel):
    status: str
    reason: str | None = None


class AccessBody(BaseModel):
    """Метаданные доступа (§12.2).

    Полей под пароль, TOTP seed и резервные коды здесь нет: принимаются
    только ссылки на секреты во внешнем хранилище.
    """

    two_factor_type: str
    two_factor_enabled_at: date | None = None
    access_state: str | None = None
    secret_vault_ref: str | None = None
    recovery_vault_ref: str | None = None
    responsible_admin_id: int | None = None
    note: str | None = None


class EnvironmentBody(BaseModel):
    device: str | None = None
    operating_system: str | None = None
    browser: str | None = None
    usual_location: str | None = None
    corporate_network: str | None = None
    responsible_operator_id: int | None = None
    change_reason: str | None = None


def _guard(exc: Exception):
    """Доменное исключение в ошибку API §25.3."""
    if isinstance(exc, ValidationError):
        return ValidationFailed(str(exc), [ErrorDetail(exc.field, exc.reason)])
    if isinstance(exc, TransitionNotAllowed):
        return Conflict(exc.code, str(exc))
    return Conflict(getattr(exc, "code", "STATE_CONFLICT"), str(exc))


def _status(value: str | None) -> AccountStatus | None:
    if not value:
        return None
    try:
        return AccountStatus(value)
    except ValueError as exc:
        allowed = ", ".join(s.value for s in AccountStatus)
        raise ValidationFailed(
            f"Недопустимый статус «{value}». Допустимые: {allowed}",
            [ErrorDetail("status", "unknown_value")],
        ) from exc


async def _load(session: AsyncSession, account_id: int):
    account = await accounts.get_account(session, account_id)
    if account is None:
        raise NotFound("Аккаунт не найден")
    return account


@router.get("/developer-accounts")
async def list_accounts(
    query: str | None = None,
    status: str | None = None,
    company_id: int | None = None,
    country: str | None = None,
    page: PageParams = Depends(page_params),
    access: Access = Depends(requires(Permission.developer_accounts_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if access is Access.own:
        # §5.4a: разработчик видит аккаунты «ограничено своими проектами».
        # Связь проекта с аккаунтом появится на этапе Э4 вместе с
        # Application; пока её нет, ни один аккаунт под условие не подпадает.
        # Пустая страница честнее полного списка: расширить доступ потом
        # проще, чем объяснить утечку сейчас
        return Page(items=[], total=0, limit=page.limit, offset=page.offset).as_dict()

    rows, total = await accounts.list_accounts(
        session,
        query=query,
        status=_status(status),
        company_id=company_id,
        country=country,
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[accounts.as_dict(a, with_details=False) for a in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    ).as_dict()


@router.post("/developer-accounts", status_code=201)
async def create_account(
    body: AccountBody,
    request: Request,
    access: Access = Depends(requires(Permission.developer_accounts_transition)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        account = await accounts.create_account(
            session, accounts.AccountInput(**body.model_dump()), actor=actor_from(request)
        )
    except (ValidationError, accounts.AccountError) as exc:
        raise _guard(exc) from exc
    return accounts.as_dict(account)


@router.get("/developer-accounts/{account_id}")
async def get_account(
    account_id: int,
    access: Access = Depends(requires(Permission.developer_accounts_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if access is Access.own:
        raise NotFound("Аккаунт не найден")
    return accounts.as_dict(await _load(session, account_id))


@router.patch("/developer-accounts/{account_id}")
async def update_account(
    account_id: int,
    body: AccountBody,
    request: Request,
    reason: str | None = None,
    access: Access = Depends(requires(Permission.developer_accounts_transition)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    account = await _load(session, account_id)
    try:
        account = await accounts.update_account(
            session,
            account,
            accounts.AccountInput(**body.model_dump()),
            reason=reason,
            actor=actor_from(request),
        )
    except (ValidationError, accounts.AccountError) as exc:
        raise _guard(exc) from exc
    return accounts.as_dict(account)


@router.post("/developer-accounts/{account_id}/transitions")
async def change_status(
    account_id: int,
    body: TransitionBody,
    request: Request,
    access: Access = Depends(requires(Permission.developer_accounts_transition)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Единственный способ сменить статус (§12.5).

    PATCH карточки статус не меняет: произвольная запись в поле статуса
    обошла бы граф переходов, ради которого он и заведён.
    """
    account = await _load(session, account_id)
    target = _status(body.status)
    try:
        account = await accounts.transition(
            session, account, target, reason=body.reason, actor=actor_from(request)
        )
    except TransitionNotAllowed as exc:
        raise _guard(exc) from exc
    return accounts.as_dict(account)


@router.put("/developer-accounts/{account_id}/access")
async def set_access(
    account_id: int,
    body: AccessBody,
    request: Request,
    access: Access = Depends(requires(Permission.developer_accounts_transition)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    account = await _load(session, account_id)
    try:
        await accounts.set_access(
            session, account, accounts.AccessInput(**body.model_dump()), actor=actor_from(request)
        )
    except ValidationError as exc:
        raise _guard(exc) from exc
    return accounts.as_dict(await _load(session, account_id))


@router.post("/developer-accounts/{account_id}/environments", status_code=201)
async def add_environment(
    account_id: int,
    body: EnvironmentBody,
    request: Request,
    access: Access = Depends(requires(Permission.developer_accounts_transition)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    account = await _load(session, account_id)
    await accounts.add_environment(
        session, account, accounts.EnvironmentInput(**body.model_dump()), actor=actor_from(request)
    )
    return accounts.as_dict(await _load(session, account_id))


@router.get("/developer-accounts/{account_id}/timeline")
async def get_timeline(
    account_id: int,
    access: Access = Depends(requires(Permission.developer_accounts_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Лента событий по карточке (§18)."""
    if access is Access.own:
        raise NotFound("Аккаунт не найден")
    account = await _load(session, account_id)
    return {"items": await accounts.timeline(session, account)}
