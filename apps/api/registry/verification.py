"""Verification Cases: жизненный цикл попытки верификации (ТЗ §13).

Порядок жёсткий и намеренно неудобный для срезания углов:
создать кейс → выполнить checklist → подтвердить то, что видно только
глазами → отправить (с фиксацией snapshot) → записать ответ Google.

Отправка при критическом несоответствии невозможна (§4.5, §13.4). Это
единственное место в системе, где проверка не «предупреждает», а запрещает:
цена ошибки здесь — отказ Google, а иногда блокировка аккаунта, которую нечем
отменить.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from packages import audit, checklist
from packages.audit import ActorContext
from packages.db.models import (
    AccountStatus,
    Company,
    DeveloperAccount,
    Document,
    DocumentLink,
    LinkedEntity,
    Notification,
    NotificationChannel,
    NotificationKind,
    PaymentMethod,
    Person,
    PersonCompanyRole,
    Phone,
    RejectionReason,
    VerificationCase,
    VerificationCheck,
    VerificationEvent,
    VerificationOutcome,
    VerificationSnapshot,
    VerificationStatus,
    VerificationType,
)
from packages.validation import ValidationError


class VerificationError(ValueError):
    def __init__(self, code: str, message: str, details: list | None = None) -> None:
        self.code = code
        self.details = details or []
        super().__init__(message)


@dataclass
class CaseInput:
    account_id: int
    verification_type: str
    request_reason: str | None = None
    responsible_id: int | None = None


@dataclass
class ResultInput:
    outcome: str
    google_response_text: str | None = None
    rejection_reason: str | None = None
    internal_analysis: str | None = None
    recommended_next_action: str | None = None
    responded_at: datetime | None = None


# Статусы аккаунта, из которых отправка верификации осмысленна. Отправлять
# документы по аккаунту, который ещё не оплачен или уже закрыт, значит
# гарантированно получить отказ и испортить статистику §21.1
SUBMITTABLE_ACCOUNT_STATUSES = {
    AccountStatus.payment_completed,
    AccountStatus.verification_pending,
    AccountStatus.correction_required,
    AccountStatus.data_check,
}


async def create_case(
    session: AsyncSession, data: CaseInput, *, actor: ActorContext | None = None
) -> VerificationCase:
    """Создать попытку верификации (§13.1).

    Номер попытки считается по существующим кейсам аккаунта. Параллельное
    создание двух кейсов защищено уникальным ограничением
    `(account_id, attempt_number)`: второй запрос упадёт на вставке, а не
    создаст две первые попытки.
    """
    account = await session.get(DeveloperAccount, data.account_id)
    if account is None:
        raise VerificationError("ACCOUNT_NOT_FOUND", "Аккаунт не найден")

    try:
        case_type = VerificationType(data.verification_type)
    except ValueError as exc:
        raise ValidationError(
            "verification_type",
            "unknown_verification_type",
            f"Неизвестный тип проверки: «{data.verification_type}»",
        ) from exc

    open_case = await session.scalar(
        select(VerificationCase).where(
            VerificationCase.account_id == account.id,
            VerificationCase.status.in_(
                [VerificationStatus.draft, VerificationStatus.ready, VerificationStatus.submitted]
            ),
        )
    )
    if open_case is not None:
        raise VerificationError(
            "VERIFICATION_ALREADY_OPEN",
            f"По этому аккаунту уже идёт попытка #{open_case.attempt_number} "
            f"(статус {open_case.status.value}). Завершите её результатом или отмените.",
        )

    used = (
        await session.scalar(
            select(func.count(VerificationCase.id)).where(
                VerificationCase.account_id == account.id
            )
        )
        or 0
    )

    case = VerificationCase(
        account_id=account.id,
        attempt_number=used + 1,
        verification_type=case_type,
        request_reason=(data.request_reason or "").strip() or None,
        person_id=account.representative_person_id or account.owner_person_id,
        company_id=account.company_id,
        phone_id=account.phone_id,
        payment_method_id=account.payment_method_id,
        status=VerificationStatus.draft,
        outcome=VerificationOutcome.pending,
        responsible_id=data.responsible_id or (actor.user_id if actor else None),
        manual_confirmations=[],
    )
    case.checks = []
    case.events = []
    case.snapshot = None
    session.add(case)
    await session.flush()

    await _event(session, case, "case.created", {"attempt": case.attempt_number}, actor)
    await audit.record(
        session,
        "verification_case.created",
        actor=actor,
        entity_type="verification_case",
        entity_id=case.id,
        new_values={"attempt_number": case.attempt_number, "type": case_type.value},
        links={"developer_account_id": account.id},
    )
    return case


async def run_checks(
    session: AsyncSession, case: VerificationCase, *, actor: ActorContext | None = None
) -> checklist.CheckReport:
    """Выполнить checklist §13.4 и сохранить результат каждой проверки.

    Результаты сохраняются, а не только возвращаются: отчёт, пересчитанный
    завтра, покажет завтрашние данные, а вопрос стоит «что показывал
    checklist в момент отправки».
    """
    if case.status in {VerificationStatus.submitted, VerificationStatus.responded}:
        raise VerificationError(
            "VERIFICATION_ALREADY_SUBMITTED",
            "Кейс уже отправлен — перепроверять его нечего",
        )

    subject = await _build_subject(session, case)
    report = checklist.run_verification_checks(subject)

    case.checks.clear()
    for result in report.results:
        case.checks.append(
            VerificationCheck(
                case_id=case.id,
                code=result.code,
                level=result.level.value,
                verdict=result.verdict.value,
                message=result.message,
                field=result.field,
            )
        )

    case.status = (
        VerificationStatus.ready
        if report.outcome is not checklist.Outcome.blocked
        else VerificationStatus.checks_failed
    )
    await session.flush()

    await _event(
        session,
        case,
        "checks.completed",
        {"outcome": report.outcome.value, "blocking": [r.code for r in report.blocking]},
        actor,
    )
    await audit.record(
        session,
        "verification_case.checks_run",
        actor=actor,
        entity_type="verification_case",
        entity_id=case.id,
        new_values={"outcome": report.outcome.value, "blocking_count": len(report.blocking)},
    )

    if report.blocking:
        await _notify(
            session,
            NotificationKind.critical_mismatch,
            title=f"Верификация #{case.attempt_number}: обнаружены критические несоответствия",
            body="; ".join(r.message for r in report.blocking[:5]),
            entity_type="verification_case",
            entity_id=case.id,
            user_id=case.responsible_id,
        )
    return report


async def confirm_manual(
    session: AsyncSession,
    case: VerificationCase,
    codes: list[str],
    *,
    actor: ActorContext | None = None,
) -> VerificationCase:
    """Подтвердить проверки, которые видно только глазами (§13.4).

    Подтверждение именное: оно попадает в журнал вместе с тем, кто его дал.
    Если Google откажет из-за обрезанного скана, будет видно, кто сказал, что
    скан читаемый.
    """
    unknown_codes = sorted(set(codes) - set(checklist.MANUAL_CHECKS))
    if unknown_codes:
        raise ValidationError(
            "codes",
            "unknown_manual_check",
            f"Эти проверки не требуют ручного подтверждения: {', '.join(unknown_codes)}",
        )

    case.manual_confirmations = sorted(set(case.manual_confirmations or []) | set(codes))
    await session.flush()

    await _event(session, case, "manual.confirmed", {"codes": codes}, actor)
    await audit.record(
        session,
        "verification_case.manual_confirmed",
        actor=actor,
        entity_type="verification_case",
        entity_id=case.id,
        new_values={"codes": codes},
        reason="Оператор подтвердил полноту и читаемость документов",
    )
    return case


async def submit(
    session: AsyncSession, case: VerificationCase, *, actor: ActorContext | None = None
) -> VerificationCase:
    """Зафиксировать отправку: snapshot §13.3 и перевод аккаунта в ожидание.

    Checklist перезапускается прямо здесь, а не берётся из сохранённого
    результата: между запуском проверок и нажатием кнопки карточку могли
    изменить, и отправка пошла бы с данными, которых checklist не видел.
    """
    if case.status is VerificationStatus.submitted:
        raise VerificationError("VERIFICATION_ALREADY_SUBMITTED", "Кейс уже отправлен")
    if case.status is VerificationStatus.responded:
        raise VerificationError("VERIFICATION_CLOSED", "Кейс уже завершён результатом")

    account = await session.get(DeveloperAccount, case.account_id)
    if account.status not in SUBMITTABLE_ACCOUNT_STATUSES:
        raise VerificationError(
            "ACCOUNT_NOT_READY",
            f"Аккаунт в статусе {account.status.value}: отправлять верификацию "
            "по нему нельзя",
        )

    report = await run_checks(session, case, actor=actor)
    if report.outcome is checklist.Outcome.blocked:
        raise VerificationError(
            "VERIFICATION_CHECKLIST_BLOCKED",
            "Отправка невозможна: обнаружено критическое несоответствие",
            [{"field": r.field or r.code, "reason": r.code} for r in report.blocking],
        )

    now = datetime.now(UTC)
    payload = await _build_snapshot(session, case, report)
    case.snapshot = VerificationSnapshot(
        case_id=case.id,
        payload=payload,
        payload_sha256=snapshot_hash(payload),
        created_by_id=actor.user_id if actor else None,
    )
    case.status = VerificationStatus.submitted
    case.submitted_at = now
    await session.flush()

    await _event(session, case, "case.submitted", {"outcome": report.outcome.value}, actor)
    await audit.record(
        session,
        "verification_case.submitted",
        actor=actor,
        entity_type="verification_case",
        entity_id=case.id,
        new_values={
            "attempt_number": case.attempt_number,
            "snapshot_sha256": case.snapshot.payload_sha256,
            "checklist_outcome": report.outcome.value,
        },
        links={"developer_account_id": case.account_id},
    )
    return case


async def record_result(
    session: AsyncSession,
    case: VerificationCase,
    data: ResultInput,
    *,
    actor: ActorContext | None = None,
) -> VerificationCase:
    """Записать ответ Google (§13.2, §13.5).

    Отказ обязан быть классифицирован: свободный текст ответа нельзя
    сгруппировать, а §21.1 требует статистику по причинам отказов.
    """
    if case.status is not VerificationStatus.submitted:
        raise VerificationError(
            "VERIFICATION_NOT_SUBMITTED",
            f"Кейс в статусе {case.status.value}: записывать результат рано",
        )

    try:
        outcome = VerificationOutcome(data.outcome)
    except ValueError as exc:
        allowed = ", ".join(o.value for o in VerificationOutcome)
        raise ValidationError(
            "outcome", "unknown_outcome", f"Неизвестный итог. Допустимые: {allowed}"
        ) from exc

    reason = None
    if outcome in {VerificationOutcome.rejected, VerificationOutcome.more_info_requested}:
        if not data.rejection_reason:
            raise ValidationError(
                "rejection_reason",
                "reason_required",
                "Отказ должен быть классифицирован (§13.5): без причины "
                "статистику по отказам не построить",
            )
        try:
            reason = RejectionReason(data.rejection_reason)
        except ValueError as exc:
            allowed = ", ".join(r.value for r in RejectionReason)
            raise ValidationError(
                "rejection_reason", "unknown_reason", f"Неизвестная причина. Допустимые: {allowed}"
            ) from exc

    case.outcome = outcome
    case.rejection_reason = reason
    case.google_response_text = (data.google_response_text or "").strip() or None
    case.internal_analysis = (data.internal_analysis or "").strip() or None
    case.recommended_next_action = (data.recommended_next_action or "").strip() or None
    case.responded_at = data.responded_at or datetime.now(UTC)
    case.status = VerificationStatus.responded
    await session.flush()

    await _event(
        session,
        case,
        "result.recorded",
        {"outcome": outcome.value, "reason": reason.value if reason else None},
        actor,
    )
    await audit.record(
        session,
        "verification_case.result_recorded",
        actor=actor,
        entity_type="verification_case",
        entity_id=case.id,
        new_values={
            "outcome": outcome.value,
            "rejection_reason": reason.value if reason else None,
        },
        links={"developer_account_id": case.account_id},
    )
    await _notify(
        session,
        NotificationKind.verification_result,
        title=f"Верификация #{case.attempt_number}: {outcome.value}",
        body=case.google_response_text or "Ответ Google записан без текста",
        entity_type="verification_case",
        entity_id=case.id,
        user_id=case.responsible_id,
    )
    return case


async def cancel(
    session: AsyncSession,
    case: VerificationCase,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> VerificationCase:
    """Отменить попытку. Отправленную отменить нельзя: документы уже у Google,
    и «отмены» с их стороны не существует — бывает только ответ."""
    if case.status in {VerificationStatus.submitted, VerificationStatus.responded}:
        raise VerificationError(
            "VERIFICATION_CANNOT_CANCEL",
            "Отправленную попытку отменить нельзя — дождитесь ответа Google",
        )
    case.status = VerificationStatus.cancelled
    case.outcome = VerificationOutcome.cancelled
    await session.flush()

    await _event(session, case, "case.cancelled", {"reason": reason}, actor)
    await audit.record(
        session,
        "verification_case.cancelled",
        actor=actor,
        entity_type="verification_case",
        entity_id=case.id,
        reason=reason,
    )
    return case


async def get_case(session: AsyncSession, case_id: int) -> VerificationCase | None:
    return await session.scalar(
        select(VerificationCase)
        .options(
            selectinload(VerificationCase.checks),
            selectinload(VerificationCase.events),
            selectinload(VerificationCase.snapshot),
        )
        .where(VerificationCase.id == case_id)
    )


async def list_cases(
    session: AsyncSession,
    *,
    account_id: int | None = None,
    status: VerificationStatus | None = None,
    outcome: VerificationOutcome | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[VerificationCase], int]:
    conditions = []
    if account_id is not None:
        conditions.append(VerificationCase.account_id == account_id)
    if status is not None:
        conditions.append(VerificationCase.status == status)
    if outcome is not None:
        conditions.append(VerificationCase.outcome == outcome)

    total = await session.scalar(select(func.count(VerificationCase.id)).where(*conditions)) or 0
    rows = await session.scalars(
        select(VerificationCase)
        .where(*conditions)
        # snapshot тоже предзагружается: `as_dict` сообщает о его наличии,
        # и без этого каждая строка списка уходила бы в базу за ним
        .options(
            selectinload(VerificationCase.checks), selectinload(VerificationCase.snapshot)
        )
        .order_by(VerificationCase.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total


def snapshot_hash(payload: dict) -> str:
    """Хеш снимка. `sort_keys` обязателен: иначе один и тот же снимок даёт
    разный хеш при разном порядке ключей, и проверка целостности врёт."""
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


# --- вспомогательное --------------------------------------------------------- #


async def _build_subject(
    session: AsyncSession, case: VerificationCase
) -> checklist.VerificationSubject:
    account = await session.get(DeveloperAccount, case.account_id)
    company = (
        await session.scalar(
            select(Company)
            .options(selectinload(Company.addresses))
            .where(Company.id == case.company_id)
        )
        if case.company_id
        else None
    )
    person = await session.get(Person, case.person_id) if case.person_id else None
    phone = await session.get(Phone, case.phone_id) if case.phone_id else None
    method = (
        await session.get(PaymentMethod, case.payment_method_id)
        if case.payment_method_id
        else None
    )

    role = None
    if person and company:
        role = await session.scalar(
            select(PersonCompanyRole).where(
                PersonCompanyRole.person_id == person.id,
                PersonCompanyRole.company_id == company.id,
            )
        )

    documents = await _documents(session, company_id=case.company_id, person_id=case.person_id)

    return checklist.VerificationSubject(
        account_type=account.account_type,
        account_country=account.country,
        company=company,
        representative=person,
        representative_role=role,
        phone=phone,
        payment_method=method,
        documents=documents,
        manual_confirmations=set(case.manual_confirmations or []),
    )


async def _documents(
    session: AsyncSession, *, company_id: int | None, person_id: int | None
) -> list[Document]:
    """Документы компании и представителя вместе: checklist §13.4 смотрит и
    на выписку из реестра, и на паспорт."""
    pairs = []
    if company_id:
        pairs.append((LinkedEntity.company, company_id))
    if person_id:
        pairs.append((LinkedEntity.person, person_id))
    if not pairs:
        return []

    documents: list[Document] = []
    for entity_type, entity_id in pairs:
        rows = await session.scalars(
            select(Document)
            .join(DocumentLink, DocumentLink.document_id == Document.id)
            .options(selectinload(Document.versions))
            .where(
                DocumentLink.entity_type == entity_type,
                DocumentLink.entity_id == entity_id,
            )
        )
        documents.extend(rows)
    return documents


async def _build_snapshot(
    session: AsyncSession, case: VerificationCase, report: checklist.CheckReport
) -> dict:
    """Снимок §13.3.

    Всё разворачивается в значения, а не в ссылки: ссылка приведёт к
    сегодняшнему состоянию карточки, а смысл снимка ровно в том, чтобы
    последующее изменение карточки не меняло историю старой попытки.
    """
    account = await session.get(DeveloperAccount, case.account_id)
    company = (
        await session.scalar(
            select(Company)
            .options(selectinload(Company.addresses))
            .where(Company.id == case.company_id)
        )
        if case.company_id
        else None
    )
    person = await session.get(Person, case.person_id) if case.person_id else None
    method = (
        await session.get(PaymentMethod, case.payment_method_id)
        if case.payment_method_id
        else None
    )
    documents = await _documents(session, company_id=case.company_id, person_id=case.person_id)

    return {
        "captured_at": datetime.now(UTC).isoformat(),
        "attempt_number": case.attempt_number,
        "account": {
            "id": account.id,
            "email": account.email,
            "type": account.account_type.value,
            "country": account.country,
            "platform": account.platform.value,
        },
        "company": (
            {
                "id": company.id,
                "legal_name": company.legal_name,
                "registration_number": company.registration_number,
                "country": company.country,
                "duns": company.duns,
                "entity_type": company.entity_type.value,
                "addresses": [
                    {
                        "kind": a.kind.value,
                        "country": a.country,
                        "city": a.city,
                        "street": a.street,
                        "building": a.building,
                        "postal_code": a.postal_code,
                    }
                    for a in company.addresses
                ],
            }
            if company
            else None
        ),
        "representative": (
            {
                "id": person.id,
                "first_name": person.first_name,
                "last_name": person.last_name,
                "citizenship": person.citizenship,
                "residence_country": person.residence_country,
                "legal_basis": person.legal_basis.value,
                "consent_status": person.consent_status.value,
            }
            if person
            else None
        ),
        "payment_profile": (
            {
                "id": method.id,
                "holder_name": method.holder_name,
                "last4": method.last4,
                "owner_kind": method.owner_kind.value,
                "issuing_country": method.issuing_country,
            }
            if method
            else None
        ),
        # Хеши документов — главная часть снимка: они отвечают на вопрос
        # «тот ли самый файл был отправлен», когда файл давно заменён новой
        # версией (§19.2)
        "documents": [
            {
                "id": d.id,
                "type": d.type.value,
                "issued_at": d.issued_at.isoformat() if d.issued_at else None,
                "expires_at": d.expires_at.isoformat() if d.expires_at else None,
                "status": d.status.value,
                "versions": [
                    {"version": v.version, "sha256": v.sha256, "filename": v.filename}
                    for v in d.versions
                ],
            }
            for d in documents
        ],
        "checklist": report.as_dict(),
        "manual_confirmations": sorted(case.manual_confirmations or []),
    }


async def _event(
    session: AsyncSession,
    case: VerificationCase,
    event_type: str,
    payload: dict,
    actor: ActorContext | None,
) -> None:
    case.events.append(
        VerificationEvent(
            case_id=case.id,
            event_type=event_type,
            payload=payload,
            actor_id=actor.user_id if actor else None,
            correlation_id=actor.correlation_id if actor else None,
        )
    )
    await session.flush()


async def _notify(
    session: AsyncSession,
    kind: NotificationKind,
    *,
    title: str,
    body: str,
    entity_type: str,
    entity_id: int,
    user_id: int | None,
) -> None:
    """Поставить уведомление в очередь (§23).

    В базу, а не сразу в Telegram: недоступный мессенджер не должен
    превращать успешную отправку верификации в ошибку.
    """
    session.add(
        Notification(
            kind=kind,
            channel=NotificationChannel.telegram,
            recipient_user_id=user_id,
            title=title[:200],
            body=body[:4000],
            entity_type=entity_type,
            entity_id=entity_id,
        )
    )
    await session.flush()


def as_dict(case: VerificationCase, *, with_snapshot: bool = False) -> dict:
    payload = {
        "id": case.id,
        "account_id": case.account_id,
        "attempt_number": case.attempt_number,
        "verification_type": case.verification_type.value,
        "request_reason": case.request_reason,
        "status": case.status.value,
        "outcome": case.outcome.value,
        "started_at": _iso(case.started_at),
        "submitted_at": _iso(case.submitted_at),
        "responded_at": _iso(case.responded_at),
        "person_id": case.person_id,
        "company_id": case.company_id,
        "phone_id": case.phone_id,
        "payment_method_id": case.payment_method_id,
        "google_response_text": case.google_response_text,
        "rejection_reason": case.rejection_reason.value if case.rejection_reason else None,
        "internal_analysis": case.internal_analysis,
        "recommended_next_action": case.recommended_next_action,
        "responsible_id": case.responsible_id,
        "manual_confirmations": list(case.manual_confirmations or []),
        "pending_manual_checks": sorted(
            set(checklist.MANUAL_CHECKS) - set(case.manual_confirmations or [])
        ),
        "checks": [
            {
                "code": c.code,
                "level": c.level,
                "verdict": c.verdict,
                "message": c.message,
                "field": c.field,
            }
            for c in case.checks
        ],
        "has_snapshot": case.snapshot is not None,
        "snapshot_sha256": case.snapshot.payload_sha256 if case.snapshot else None,
    }
    if with_snapshot and case.snapshot:
        payload["snapshot"] = case.snapshot.payload
    return payload


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()
