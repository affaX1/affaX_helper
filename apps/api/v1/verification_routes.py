"""Маршруты Verification Cases (ТЗ §13).

Три критические операции — создание кейса, отправка и запись результата —
принимают `Idempotency-Key` (§25.1): повтор запроса не создаёт вторую попытку
и не переписывает результат.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.context import actor_from
from apps.api.registry import verification
from apps.api.v1 import idempotency
from apps.api.v1.deps import current_user, requires
from apps.api.v1.errors import (
    ChecklistBlocked,
    Conflict,
    ErrorDetail,
    NotFound,
    ValidationFailed,
)
from apps.api.v1.pagination import Page, PageParams, page_params
from packages.db.models import VerificationOutcome, VerificationStatus
from packages.db.session import get_session
from packages.security import Access, Permission
from packages.validation import ValidationError

router = APIRouter(tags=["verification"])


class CaseBody(BaseModel):
    account_id: int
    verification_type: str
    request_reason: str | None = None
    responsible_id: int | None = None


class ManualBody(BaseModel):
    codes: list[str]


class ResultBody(BaseModel):
    outcome: str
    google_response_text: str | None = None
    rejection_reason: str | None = None
    internal_analysis: str | None = None
    recommended_next_action: str | None = None
    responded_at: datetime | None = None


class CancelBody(BaseModel):
    reason: str | None = None


def _guard(exc: Exception):
    if isinstance(exc, ValidationError):
        return ValidationFailed(str(exc), [ErrorDetail(exc.field, exc.reason)])
    if isinstance(exc, verification.VerificationError):
        # §25.3: 422 — действие запрещено checklist, 409 — конфликт состояния
        if exc.code == "VERIFICATION_CHECKLIST_BLOCKED":
            return ChecklistBlocked(
                exc.code,
                str(exc),
                [ErrorDetail(d["field"], d["reason"]) for d in exc.details],
            )
        return Conflict(exc.code, str(exc))
    return Conflict("STATE_CONFLICT", str(exc))


async def _load(session: AsyncSession, case_id: int):
    case = await verification.get_case(session, case_id)
    if case is None:
        raise NotFound("Кейс верификации не найден")
    return case


@router.get("/verification-cases")
async def list_cases(
    account_id: int | None = None,
    status: str | None = None,
    outcome: str | None = None,
    page: PageParams = Depends(page_params),
    access: Access = Depends(requires(Permission.developer_accounts_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if access is Access.own:
        return Page(items=[], total=0, limit=page.limit, offset=page.offset).as_dict()

    rows, total = await verification.list_cases(
        session,
        account_id=account_id,
        status=_enum(VerificationStatus, status, "status"),
        outcome=_enum(VerificationOutcome, outcome, "outcome"),
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[verification.as_dict(c) for c in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    ).as_dict()


@router.post("/verification-cases", status_code=201)
async def create_case(
    body: CaseBody,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.verifications_submit)),
    session: AsyncSession = Depends(get_session),
):
    payload = body.model_dump()
    key = idempotency.key_from(request)
    stored = await idempotency.replay(session, key, "verification-cases.create", payload)
    if stored is not None:
        return JSONResponse(stored.body, status_code=stored.status_code)

    try:
        case = await verification.create_case(
            session, verification.CaseInput(**payload), actor=actor_from(request)
        )
    except (ValidationError, verification.VerificationError) as exc:
        raise _guard(exc) from exc

    body_out = verification.as_dict(case)
    await idempotency.remember(
        session, key, "verification-cases.create", payload,
        status_code=201, body=body_out, user_id=user.id,
    )
    return JSONResponse(body_out, status_code=201)


@router.get("/verification-cases/{case_id}")
async def get_case(
    case_id: int,
    with_snapshot: bool = False,
    access: Access = Depends(requires(Permission.developer_accounts_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if access is Access.own:
        raise NotFound("Кейс верификации не найден")
    case = await _load(session, case_id)
    return verification.as_dict(case, with_snapshot=with_snapshot)


@router.post("/verification-cases/{case_id}/run-checks")
async def run_checks(
    case_id: int,
    request: Request,
    access: Access = Depends(requires(Permission.verifications_submit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Выполнить checklist §13.4. Не отправляет — только показывает."""
    case = await _load(session, case_id)
    try:
        report = await verification.run_checks(session, case, actor=actor_from(request))
    except verification.VerificationError as exc:
        raise _guard(exc) from exc
    return {"case": verification.as_dict(case), **report.as_dict()}


@router.post("/verification-cases/{case_id}/manual-confirmations")
async def confirm_manual(
    case_id: int,
    body: ManualBody,
    request: Request,
    access: Access = Depends(requires(Permission.verifications_submit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Подтвердить проверки, которые видно только глазами (§13.4).

    Подтверждение именное и попадает в журнал: если Google откажет из-за
    обрезанного скана, будет видно, кто сказал, что скан читаемый.
    """
    case = await _load(session, case_id)
    try:
        await verification.confirm_manual(
            session, case, body.codes, actor=actor_from(request)
        )
    except ValidationError as exc:
        raise _guard(exc) from exc
    return verification.as_dict(case)


@router.post("/verification-cases/{case_id}/submit")
async def submit(
    case_id: int,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.verifications_submit)),
    session: AsyncSession = Depends(get_session),
):
    """Зафиксировать отправку и заморозить snapshot (§13.3).

    При критическом несоответствии возвращает 422 и не отправляет ничего:
    §4.5 требует блокировать действие, а не предупреждать о нём.
    """
    key = idempotency.key_from(request)
    stored = await idempotency.replay(session, key, f"verification-cases.{case_id}.submit", {})
    if stored is not None:
        return JSONResponse(stored.body, status_code=stored.status_code)

    case = await _load(session, case_id)
    try:
        case = await verification.submit(session, case, actor=actor_from(request))
    except verification.VerificationError as exc:
        raise _guard(exc) from exc

    body_out = verification.as_dict(case)
    await idempotency.remember(
        session, key, f"verification-cases.{case_id}.submit", {},
        status_code=200, body=body_out, user_id=user.id,
    )
    return JSONResponse(body_out, status_code=200)


@router.post("/verification-cases/{case_id}/result")
async def record_result(
    case_id: int,
    body: ResultBody,
    request: Request,
    user=Depends(current_user),
    access: Access = Depends(requires(Permission.verifications_submit)),
    session: AsyncSession = Depends(get_session),
):
    """Записать ответ Google (§13.2). Отказ обязан быть классифицирован."""
    payload = body.model_dump(mode="json")
    key = idempotency.key_from(request)
    stored = await idempotency.replay(session, key, f"verification-cases.{case_id}.result", payload)
    if stored is not None:
        return JSONResponse(stored.body, status_code=stored.status_code)

    case = await _load(session, case_id)
    try:
        case = await verification.record_result(
            session, case, verification.ResultInput(**body.model_dump()), actor=actor_from(request)
        )
    except (ValidationError, verification.VerificationError) as exc:
        raise _guard(exc) from exc

    body_out = verification.as_dict(case)
    await idempotency.remember(
        session, key, f"verification-cases.{case_id}.result", payload,
        status_code=200, body=body_out, user_id=user.id,
    )
    return JSONResponse(body_out, status_code=200)


@router.post("/verification-cases/{case_id}/cancel")
async def cancel(
    case_id: int,
    body: CancelBody,
    request: Request,
    access: Access = Depends(requires(Permission.verifications_submit)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    case = await _load(session, case_id)
    try:
        case = await verification.cancel(
            session, case, reason=body.reason, actor=actor_from(request)
        )
    except verification.VerificationError as exc:
        raise _guard(exc) from exc
    return verification.as_dict(case)


@router.get("/verification-cases/{case_id}/snapshot")
async def get_snapshot(
    case_id: int,
    access: Access = Depends(requires(Permission.developer_accounts_view)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Снимок данных на момент отправки (§13.3). Только чтение — снимок
    неизменяем по определению."""
    if access is Access.own:
        raise NotFound("Кейс верификации не найден")
    case = await _load(session, case_id)
    if case.snapshot is None:
        raise NotFound("Снимок появляется в момент отправки")
    return {
        "payload": case.snapshot.payload,
        "sha256": case.snapshot.payload_sha256,
        "created_at": verification._iso(case.snapshot.created_at),
    }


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
