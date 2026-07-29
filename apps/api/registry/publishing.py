"""Publishing Cases: отправка версии в Google Play (ТЗ §17)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from packages import audit, checklist, statemachine
from packages.audit import ActorContext
from packages.db.models import (
    Application,
    ApplicationVersion,
    Artifact,
    CheckStatus,
    Company,
    DeveloperAccount,
    NotificationKind,
    PersonCompanyRole,
    PolicyCategory,
    PolicyIssue,
    PolicyIssueStatus,
    PublishingCase,
    PublishingCheck,
    PublishingEvent,
    PublishingOutcome,
    PublishingStatus,
    SigningKey,
    Track,
)
from packages.statemachine import PublishingTransitionNotAllowed
from packages.validation import ValidationError


class PublishingError(ValueError):
    def __init__(self, code: str, message: str, details: list | None = None) -> None:
        self.code = code
        self.details = details or []
        super().__init__(message)


@dataclass
class CaseInput:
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


@dataclass
class ResultInput:
    outcome: str
    google_message: str | None = None
    policy_category: str | None = None
    comment: str | None = None
    responded_at: datetime | None = None


@dataclass
class PolicyIssueInput:
    category: str
    summary: str
    details: str | None = None
    responsible_id: int | None = None


async def create_case(
    session: AsyncSession, data: CaseInput, *, actor: ActorContext | None = None
) -> PublishingCase:
    """Создать отправку (§17.1)."""
    try:
        track = Track(data.track)
    except ValueError as exc:
        allowed = ", ".join(t.value for t in Track)
        raise ValidationError("track", "unknown_track", f"Неизвестный track. Доступны: {allowed}") from exc

    application = await session.get(Application, data.application_id)
    version = await session.get(ApplicationVersion, data.application_version_id)
    account = await session.get(DeveloperAccount, data.developer_account_id)
    if application is None:
        raise PublishingError("APPLICATION_NOT_FOUND", "Приложение не найдено")
    if version is None or version.application_id != application.id:
        raise PublishingError(
            "VERSION_NOT_FOUND", "Версия не найдена или принадлежит другому приложению"
        )
    if account is None:
        raise PublishingError("ACCOUNT_NOT_FOUND", "Developer Account не найден")

    duplicate = await session.scalar(
        select(PublishingCase).where(
            PublishingCase.developer_account_id == account.id,
            PublishingCase.application_version_id == version.id,
            PublishingCase.track == track,
        )
    )
    if duplicate is not None:
        raise PublishingError(
            "PUBLISHING_DUPLICATE",
            f"Эта версия уже отправлялась на {track.value} в этот аккаунт: "
            f"кейс #{duplicate.id}, статус {duplicate.status.value}",
        )

    if data.staged_rollout_percent is not None and not (
        0 < data.staged_rollout_percent <= 100
    ):
        raise ValidationError(
            "staged_rollout_percent", "invalid_percent", "Ожидается число от 1 до 100"
        )

    case = PublishingCase(
        developer_account_id=account.id,
        application_id=application.id,
        application_version_id=version.id,
        build_artifact_id=data.build_artifact_id,
        signing_key_id=data.signing_key_id,
        track=track,
        countries=data.countries or [],
        staged_rollout_percent=data.staged_rollout_percent,
        responsible_id=data.responsible_id or (actor.user_id if actor else None),
        status=PublishingStatus.draft,
        outcome=PublishingOutcome.pending,
        console_url=(data.console_url or "").strip() or None,
        comment=(data.comment or "").strip() or None,
    )
    case.checks = []
    case.events = []
    case.policy_issues = []
    session.add(case)
    await session.flush()

    await _event(session, case, "case.created", {"track": track.value}, actor)
    await audit.record(
        session,
        "publishing_case.created",
        actor=actor,
        entity_type="publishing_case",
        entity_id=case.id,
        new_values={"track": track.value, "version_code": version.version_code},
        links={
            "application_id": application.id,
            "developer_account_id": account.id,
        },
    )
    return case


async def run_checks(
    session: AsyncSession, case: PublishingCase, *, actor: ActorContext | None = None
) -> checklist.CheckReport:
    """Выполнить pre-publish checklist §17.5."""
    if case.status in {PublishingStatus.submitted, PublishingStatus.in_review}:
        raise PublishingError(
            "PUBLISHING_ALREADY_SUBMITTED", "Публикация уже отправлена — перепроверять нечего"
        )

    subject = await _build_subject(session, case)
    report = checklist.run_publishing_checks(subject)

    case.checks.clear()
    for result in report.results:
        case.checks.append(
            PublishingCheck(
                case_id=case.id,
                code=result.code,
                level=result.level.value,
                verdict=result.verdict.value,
                message=result.message,
                field=result.field,
            )
        )

    # Статус подсказывает, чего не хватает: «assets_pending» полезнее, чем
    # общее «не готово», когда пунктов шестнадцать
    if report.outcome is checklist.Outcome.blocked:
        blocking = {r.code for r in report.blocking}
        if "store_listing_filled" in blocking:
            case.status = PublishingStatus.assets_pending
        elif "declarations_completed" in blocking or "data_safety_completed" in blocking:
            case.status = PublishingStatus.declarations_pending
        else:
            case.status = PublishingStatus.compliance_check
    else:
        case.status = PublishingStatus.ready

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
        "publishing_case.checks_run",
        actor=actor,
        entity_type="publishing_case",
        entity_id=case.id,
        new_values={"outcome": report.outcome.value, "status": case.status.value},
    )
    return report


async def confirm_manual(
    session: AsyncSession,
    case: PublishingCase,
    codes: list[str],
    *,
    actor: ActorContext | None = None,
) -> PublishingCase:
    """Подтвердить проверки §17.5, которые нельзя выполнить автоматически."""
    unknown = sorted(set(codes) - set(checklist.PUBLISHING_MANUAL_CHECKS))
    if unknown:
        raise ValidationError(
            "codes",
            "unknown_manual_check",
            f"Эти проверки не требуют ручного подтверждения: {', '.join(unknown)}",
        )

    stored = set(case.checklist_snapshot.get("manual_confirmations", []))
    case.checklist_snapshot = {
        **case.checklist_snapshot,
        "manual_confirmations": sorted(stored | set(codes)),
    }
    await session.flush()

    await _event(session, case, "manual.confirmed", {"codes": codes}, actor)
    await audit.record(
        session,
        "publishing_case.manual_confirmed",
        actor=actor,
        entity_type="publishing_case",
        entity_id=case.id,
        new_values={"codes": codes},
        reason="Ответственный подтвердил скриншоты, тестирование и план реакции",
    )
    return case


async def transition(
    session: AsyncSession,
    case: PublishingCase,
    target: PublishingStatus,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> PublishingCase:
    """Сменить статус публикации (§17.4)."""
    statemachine.require_publishing_transition(case.status, target)

    previous = case.status
    case.status = target
    if target is PublishingStatus.uploading:
        case.uploaded_at = datetime.now(UTC)
    if target is PublishingStatus.published:
        case.outcome = PublishingOutcome.approved

    await _event(
        session, case, "status.changed", {"from": previous.value, "to": target.value}, actor
    )
    await audit.record(
        session,
        "publishing_case.status_changed",
        actor=actor,
        entity_type="publishing_case",
        entity_id=case.id,
        old_values={"status": previous.value},
        new_values={"status": target.value},
        reason=reason,
    )
    await session.flush()
    return case


async def submit(
    session: AsyncSession, case: PublishingCase, *, actor: ActorContext | None = None
) -> PublishingCase:
    """Отправить на review (§17.5).

    Checklist перезапускается прямо здесь: между проверкой и нажатием кнопки
    приложение могли изменить, и на review ушло бы то, чего checklist не
    видел. То же решение, что и в верификации §13.
    """
    if case.status in {PublishingStatus.submitted, PublishingStatus.in_review}:
        raise PublishingError("PUBLISHING_ALREADY_SUBMITTED", "Публикация уже отправлена")
    if case.outcome is not PublishingOutcome.pending and case.status in {
        PublishingStatus.published,
        PublishingStatus.removed,
    }:
        raise PublishingError("PUBLISHING_CLOSED", "Кейс уже завершён")

    report = await run_checks(session, case, actor=actor)
    if report.outcome is checklist.Outcome.blocked:
        raise PublishingError(
            "PUBLISHING_CHECKLIST_BLOCKED",
            "Отправка невозможна: pre-publish checklist не пройден",
            [{"field": r.field or r.code, "reason": r.code} for r in report.blocking],
        )

    now = datetime.now(UTC)
    case.status = PublishingStatus.submitted
    case.submitted_at = now
    case.uploaded_at = case.uploaded_at or now
    case.checklist_snapshot = {
        **case.checklist_snapshot,
        "report": report.as_dict(),
        "captured_at": now.isoformat(),
    }
    await session.flush()

    await _event(session, case, "case.submitted", {"track": case.track.value}, actor)
    await audit.record(
        session,
        "publishing_case.submitted",
        actor=actor,
        entity_type="publishing_case",
        entity_id=case.id,
        new_values={"track": case.track.value, "checklist_outcome": report.outcome.value},
        links={"application_id": case.application_id},
    )
    await _notify(
        session,
        NotificationKind.publishing_submitted,
        title=f"Публикация отправлена на review: {case.track.value}",
        body=f"Приложение #{case.application_id}, версия #{case.application_version_id}",
        case=case,
    )
    return case


async def record_result(
    session: AsyncSession,
    case: PublishingCase,
    data: ResultInput,
    *,
    actor: ActorContext | None = None,
) -> PublishingCase:
    """Записать ответ Google (§17.2)."""
    if case.status not in {PublishingStatus.submitted, PublishingStatus.in_review}:
        raise PublishingError(
            "PUBLISHING_NOT_SUBMITTED",
            f"Кейс в статусе {case.status.value}: записывать результат рано",
        )

    try:
        outcome = PublishingOutcome(data.outcome)
    except ValueError as exc:
        allowed = ", ".join(o.value for o in PublishingOutcome)
        raise ValidationError(
            "outcome", "unknown_outcome", f"Неизвестный итог. Допустимые: {allowed}"
        ) from exc

    category = None
    if outcome in {PublishingOutcome.rejected, PublishingOutcome.changes_requested}:
        if not data.policy_category:
            raise ValidationError(
                "policy_category",
                "category_required",
                "Отказ должен быть отнесён к категории политики: без неё §21.3 "
                "не покажет, какие проблемы повторяются",
            )
        try:
            category = PolicyCategory(data.policy_category)
        except ValueError as exc:
            allowed = ", ".join(c.value for c in PolicyCategory)
            raise ValidationError(
                "policy_category", "unknown_category", f"Неизвестная категория. Доступны: {allowed}"
            ) from exc

    case.outcome = outcome
    case.policy_category = category
    case.google_message = (data.google_message or "").strip() or None
    case.comment = (data.comment or "").strip() or case.comment
    case.responded_at = data.responded_at or datetime.now(UTC)
    case.status = {
        PublishingOutcome.approved: PublishingStatus.approved,
        PublishingOutcome.rejected: PublishingStatus.rejected,
        PublishingOutcome.changes_requested: PublishingStatus.changes_requested,
        PublishingOutcome.withdrawn: PublishingStatus.removed,
        PublishingOutcome.pending: PublishingStatus.in_review,
    }[outcome]

    # Претензия заводится автоматически: без отдельной записи вопрос
    # «сколько раз нам предъявляли Data Safety» остаётся без ответа (§21.3)
    if category is not None:
        case.policy_issues.append(
            PolicyIssue(
                case_id=case.id,
                application_id=case.application_id,
                category=category,
                status=PolicyIssueStatus.open,
                summary=(case.google_message or "Претензия Google")[:300],
                details=case.google_message,
                responsible_id=case.responsible_id,
            )
        )

    await session.flush()
    await _event(
        session,
        case,
        "result.recorded",
        {"outcome": outcome.value, "category": category.value if category else None},
        actor,
    )
    await audit.record(
        session,
        "publishing_case.result_recorded",
        actor=actor,
        entity_type="publishing_case",
        entity_id=case.id,
        new_values={
            "outcome": outcome.value,
            "policy_category": category.value if category else None,
        },
        links={"application_id": case.application_id},
    )
    if outcome in {PublishingOutcome.rejected, PublishingOutcome.changes_requested}:
        await _notify(
            session,
            NotificationKind.publishing_rejected,
            title=f"Публикация отклонена: {category.value if category else 'без категории'}",
            body=case.google_message or "Google не принял публикацию",
            case=case,
        )
    return case


async def add_policy_issue(
    session: AsyncSession,
    case: PublishingCase,
    data: PolicyIssueInput,
    *,
    actor: ActorContext | None = None,
) -> PolicyIssue:
    try:
        category = PolicyCategory(data.category)
    except ValueError as exc:
        raise ValidationError("category", "unknown_category", str(exc)) from exc

    issue = PolicyIssue(
        case_id=case.id,
        application_id=case.application_id,
        category=category,
        status=PolicyIssueStatus.open,
        summary=data.summary.strip()[:300],
        details=(data.details or "").strip() or None,
        responsible_id=data.responsible_id or case.responsible_id,
    )
    case.policy_issues.append(issue)
    await session.flush()

    await audit.record(
        session,
        "policy_issue.created",
        actor=actor,
        entity_type="policy_issue",
        entity_id=issue.id,
        new_values={"category": category.value, "summary": issue.summary},
        links={"publishing_case_id": case.id, "application_id": case.application_id},
    )
    return issue


async def resolve_policy_issue(
    session: AsyncSession,
    issue: PolicyIssue,
    status: PolicyIssueStatus,
    *,
    resolution: str | None = None,
    actor: ActorContext | None = None,
) -> PolicyIssue:
    previous = issue.status
    issue.status = status
    issue.resolution = (resolution or "").strip() or None
    if status is not PolicyIssueStatus.open:
        issue.resolved_at = datetime.now(UTC)

    await audit.record(
        session,
        "policy_issue.resolved",
        actor=actor,
        entity_type="policy_issue",
        entity_id=issue.id,
        old_values={"status": previous.value},
        new_values={"status": status.value},
        reason=resolution,
    )
    await session.flush()
    return issue


async def get_case(session: AsyncSession, case_id: int) -> PublishingCase | None:
    return await session.scalar(
        select(PublishingCase)
        .options(
            selectinload(PublishingCase.checks),
            selectinload(PublishingCase.events),
            selectinload(PublishingCase.policy_issues),
        )
        .where(PublishingCase.id == case_id)
    )


async def list_cases(
    session: AsyncSession,
    *,
    application_id: int | None = None,
    developer_account_id: int | None = None,
    status: PublishingStatus | None = None,
    track: Track | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[PublishingCase], int]:
    conditions = []
    if application_id is not None:
        conditions.append(PublishingCase.application_id == application_id)
    if developer_account_id is not None:
        conditions.append(PublishingCase.developer_account_id == developer_account_id)
    if status is not None:
        conditions.append(PublishingCase.status == status)
    if track is not None:
        conditions.append(PublishingCase.track == track)

    total = await session.scalar(select(func.count(PublishingCase.id)).where(*conditions)) or 0
    rows = await session.scalars(
        select(PublishingCase)
        .where(*conditions)
        .options(
            selectinload(PublishingCase.checks), selectinload(PublishingCase.policy_issues)
        )
        .order_by(PublishingCase.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total


async def _build_subject(
    session: AsyncSession, case: PublishingCase
) -> checklist.PublishingSubject:
    application = await session.scalar(
        select(Application)
        .options(
            selectinload(Application.localizations),
            selectinload(Application.declarations),
            selectinload(Application.assets),
            selectinload(Application.versions),
        )
        .where(Application.id == case.application_id)
    )
    version = await session.get(ApplicationVersion, case.application_version_id)
    account = await session.get(DeveloperAccount, case.developer_account_id)
    artifact = (
        await session.get(Artifact, case.build_artifact_id) if case.build_artifact_id else None
    )
    signing_key = (
        await session.get(SigningKey, case.signing_key_id) if case.signing_key_id else None
    )

    company_status = None
    if account and account.company_id:
        company = await session.get(Company, account.company_id)
        company_status = company.status if company else None

    authority_valid = None
    if account and account.representative_person_id and account.company_id:
        role = await session.scalar(
            select(PersonCompanyRole).where(
                PersonCompanyRole.person_id == account.representative_person_id,
                PersonCompanyRole.company_id == account.company_id,
            )
        )
        today = datetime.now(UTC).date()
        authority_valid = bool(
            role
            and role.check_status is CheckStatus.confirmed
            and (role.valid_until is None or role.valid_until >= today)
            and role.valid_from <= today
        )

    # versionCode, уже уходившие в этот аккаунт: повторный номер Google Play
    # не примет
    used_codes = set(
        await session.scalars(
            select(ApplicationVersion.version_code)
            .join(
                PublishingCase,
                PublishingCase.application_version_id == ApplicationVersion.id,
            )
            .where(
                PublishingCase.developer_account_id == case.developer_account_id,
                PublishingCase.id != case.id,
                PublishingCase.status.in_(
                    [
                        PublishingStatus.submitted,
                        PublishingStatus.in_review,
                        PublishingStatus.approved,
                        PublishingStatus.published,
                    ]
                ),
            )
        )
    )

    previous_key = await session.scalar(
        select(SigningKey)
        .join(PublishingCase, PublishingCase.signing_key_id == SigningKey.id)
        .where(
            PublishingCase.application_id == case.application_id,
            PublishingCase.id != case.id,
            PublishingCase.status.in_(
                [PublishingStatus.published, PublishingStatus.approved]
            ),
        )
        .order_by(PublishingCase.id.desc())
    )

    return checklist.PublishingSubject(
        application=application,
        version=version,
        account=account,
        artifact=artifact,
        signing_key=signing_key,
        previous_signing_key=previous_key,
        company_status=company_status,
        representative_authority_valid=authority_valid,
        used_version_codes=used_codes,
        localizations=list(application.localizations) if application else [],
        assets=list(application.assets) if application else [],
        declarations={d.kind: d.state for d in application.declarations} if application else {},
        manual_confirmations=set(case.checklist_snapshot.get("manual_confirmations", [])),
    )


async def _event(
    session: AsyncSession,
    case: PublishingCase,
    event_type: str,
    payload: dict,
    actor: ActorContext | None,
) -> None:
    case.events.append(
        PublishingEvent(
            case_id=case.id,
            event_type=event_type,
            payload=payload,
            actor_id=actor.user_id if actor else None,
            correlation_id=actor.correlation_id if actor else None,
        )
    )
    await session.flush()


async def _notify(
    session: AsyncSession, kind: NotificationKind, *, title: str, body: str, case: PublishingCase
) -> None:
    from packages.db.models import Notification, NotificationChannel

    session.add(
        Notification(
            kind=kind,
            channel=NotificationChannel.telegram,
            recipient_user_id=case.responsible_id,
            title=title[:200],
            body=body[:4000],
            entity_type="publishing_case",
            entity_id=case.id,
        )
    )
    await session.flush()


def as_dict(case: PublishingCase) -> dict:
    return {
        "id": case.id,
        "developer_account_id": case.developer_account_id,
        "application_id": case.application_id,
        "application_version_id": case.application_version_id,
        "build_artifact_id": case.build_artifact_id,
        "signing_key_id": case.signing_key_id,
        "track": case.track.value,
        "countries": list(case.countries or []),
        "staged_rollout_percent": case.staged_rollout_percent,
        "status": case.status.value,
        "outcome": case.outcome.value,
        "stage": statemachine.stage_of(case.status).value,
        "allowed_transitions": sorted(
            s.value for s in statemachine.publishing_targets(case.status)
        ),
        "prepared_at": _iso(case.prepared_at),
        "uploaded_at": _iso(case.uploaded_at),
        "submitted_at": _iso(case.submitted_at),
        "responded_at": _iso(case.responded_at),
        "responsible_id": case.responsible_id,
        "google_message": case.google_message,
        "policy_category": case.policy_category.value if case.policy_category else None,
        "console_url": case.console_url,
        "comment": case.comment,
        "manual_confirmations": list(case.checklist_snapshot.get("manual_confirmations", [])),
        "pending_manual_checks": sorted(
            set(checklist.PUBLISHING_MANUAL_CHECKS)
            - set(case.checklist_snapshot.get("manual_confirmations", []))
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
        "policy_issues": [
            {
                "id": i.id,
                "category": i.category.value,
                "status": i.status.value,
                "summary": i.summary,
                "resolution": i.resolution,
            }
            for i in case.policy_issues
        ],
    }


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def transition_error(exc: PublishingTransitionNotAllowed) -> tuple[str, str]:
    return exc.code, str(exc)
