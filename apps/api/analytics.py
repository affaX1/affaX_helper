"""Аналитика, Dashboard и поиск (ТЗ §7, §21, §22).

Главное методологическое требование — §21.5: корреляция не означает
причинность, и каждый разрез обязан показывать размер выборки. Показатель,
посчитанный по трём кейсам, выглядит в интерфейсе так же убедительно, как
посчитанный по тремстам, и именно поэтому число наблюдений возвращается
рядом с каждым процентом, а малые выборки помечаются явно.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import Select, func, or_, select
from sqlalchemy import case as sql_case
from sqlalchemy.ext.asyncio import AsyncSession

from packages.db.models import (
    AccountStatus,
    Application,
    ApplicationStatus,
    AuditEvent,
    Company,
    DeveloperAccount,
    Document,
    DocumentStatus,
    Expense,
    Job,
    JobStatus,
    Person,
    Phone,
    Project,
    PublishingCase,
    PublishingOutcome,
    PublishingStatus,
    VerificationCase,
    VerificationOutcome,
    VerificationStatus,
)

SMALL_SAMPLE = 10
"""Ниже этого числа наблюдений доля не показательна. Значение не строгое —
оно и не может быть строгим; смысл в том, чтобы интерфейс не подавал
«33% отказов» по трём кейсам как факт (§21.5)."""


@dataclass(frozen=True)
class Rate:
    """Доля с указанием размера выборки.

    Отдельный тип, а не просто float: процент без числа наблюдений — это
    ровно та ошибка интерпретации, о которой предупреждает §21.5, и типом
    её видно.
    """

    numerator: int
    denominator: int

    @property
    def value(self) -> float | None:
        return self.numerator / self.denominator if self.denominator else None

    @property
    def is_small_sample(self) -> bool:
        return self.denominator < SMALL_SAMPLE

    def as_dict(self) -> dict:
        return {
            "value": round(self.value, 4) if self.value is not None else None,
            "percent": round(self.value * 100, 1) if self.value is not None else None,
            "numerator": self.numerator,
            "sample_size": self.denominator,
            "small_sample": self.is_small_sample,
        }


async def dashboard(session: AsyncSession, *, today: date | None = None) -> dict:
    """Показатели §7.1, предупреждения §7.2 и лента §7.3."""
    today = today or datetime.now(UTC).date()

    counts = {
        "companies": await _count(session, Company),
        "developer_accounts": await _count(session, DeveloperAccount),
        "accounts_in_preparation": await _count(
            session,
            DeveloperAccount,
            DeveloperAccount.status.in_(
                [
                    AccountStatus.draft,
                    AccountStatus.data_check,
                    AccountStatus.ready_for_registration,
                    AccountStatus.registration_started,
                    AccountStatus.payment_pending,
                    AccountStatus.payment_completed,
                ]
            ),
        ),
        "accounts_in_verification": await _count(
            session, DeveloperAccount, DeveloperAccount.status == AccountStatus.verification_pending
        ),
        "accounts_verified": await _count(
            session,
            DeveloperAccount,
            DeveloperAccount.status.in_(
                [AccountStatus.verified, AccountStatus.publishing_enabled, AccountStatus.reinstated]
            ),
        ),
        "accounts_need_correction": await _count(
            session, DeveloperAccount, DeveloperAccount.status == AccountStatus.correction_required
        ),
        "accounts_suspended": await _count(
            session,
            DeveloperAccount,
            DeveloperAccount.status.in_([AccountStatus.suspended, AccountStatus.appeal_pending]),
        ),
        "accounts_closed": await _count(
            session,
            DeveloperAccount,
            DeveloperAccount.status.in_([AccountStatus.terminated, AccountStatus.closed]),
        ),
        "applications_in_development": await _count(
            session,
            Application,
            Application.status.in_(
                [
                    ApplicationStatus.idea,
                    ApplicationStatus.requirements,
                    ApplicationStatus.development,
                    ApplicationStatus.qa,
                ]
            ),
        ),
        "builds_active": await _count(
            session, Job, Job.status.in_([JobStatus.queued, JobStatus.running])
        ),
        "builds_succeeded": await _count(session, Job, Job.status == JobStatus.success),
        "builds_failed": await _count(session, Job, Job.status == JobStatus.failed),
        "publishing_in_review": await _count(
            session,
            PublishingCase,
            PublishingCase.status.in_([PublishingStatus.submitted, PublishingStatus.in_review]),
        ),
        "applications_published": await _count(
            session, PublishingCase, PublishingCase.status == PublishingStatus.published
        ),
        "publishing_rejected": await _count(
            session, PublishingCase, PublishingCase.outcome == PublishingOutcome.rejected
        ),
    }

    period_start = today.replace(day=1)
    counts["expenses_current_period_minor"] = (
        await session.scalar(
            select(func.coalesce(func.sum(Expense.amount_minor), 0)).where(
                Expense.spent_on >= period_start
            )
        )
        or 0
    )

    return {
        "counts": counts,
        "attention": await attention_items(session, today=today),
        "recent_events": await recent_events(session),
    }


async def attention_items(
    session: AsyncSession, *, today: date | None = None, thresholds: dict | None = None
) -> list[dict]:
    """Блок «Требуют внимания» (§7.2).

    Пороги приходят параметром, а не зашиты: ТЗ прямо разрешает менять их в
    Settings, и захардкоженное число пришлось бы менять релизом.
    """
    today = today or datetime.now(UTC).date()
    limits = {
        "document_expiry_days": 30,
        "account_stuck_days": 5,
        "verification_no_response_days": 14,
        "verification_unfinished_days": 10,
        **(thresholds or {}),
    }
    items: list[dict] = []

    expiring = await session.scalars(
        select(Document).where(
            Document.expires_at.is_not(None),
            Document.expires_at <= today + timedelta(days=limits["document_expiry_days"]),
            Document.status != DocumentStatus.superseded,
        )
    )
    for document in expiring:
        overdue = document.expires_at < today
        items.append(
            {
                "kind": "document_expired" if overdue else "document_expiring",
                "severity": "critical" if overdue else "warning",
                "entity_type": "document",
                "entity_id": document.id,
                "message": (
                    f"Документ {document.type.value} "
                    + ("просрочен" if overdue else "истекает")
                    + f" {document.expires_at:%d.%m.%Y}"
                ),
            }
        )

    stuck_deadline = datetime.now(UTC) - timedelta(days=limits["account_stuck_days"])
    stuck = await session.scalars(
        select(DeveloperAccount).where(
            DeveloperAccount.status.in_(
                [
                    AccountStatus.registration_started,
                    AccountStatus.payment_pending,
                    AccountStatus.verification_pending,
                ]
            ),
            DeveloperAccount.status_changed_at < stuck_deadline,
        )
    )
    for account in stuck:
        items.append(
            {
                "kind": "account_stuck",
                "severity": "warning",
                "entity_type": "developer_account",
                "entity_id": account.id,
                "message": (
                    f"Аккаунт {account.email} в статусе {account.status.value} дольше "
                    f"{limits['account_stuck_days']} дней"
                ),
            }
        )

    no_response = datetime.now(UTC) - timedelta(days=limits["verification_no_response_days"])
    waiting = await session.scalars(
        select(VerificationCase).where(
            VerificationCase.status == VerificationStatus.submitted,
            VerificationCase.submitted_at < no_response,
        )
    )
    for case in waiting:
        items.append(
            {
                "kind": "verification_no_response",
                "severity": "warning",
                "entity_type": "verification_case",
                "entity_id": case.id,
                "message": (
                    f"Верификация #{case.attempt_number} без ответа дольше "
                    f"{limits['verification_no_response_days']} дней"
                ),
            }
        )

    unfinished = datetime.now(UTC) - timedelta(days=limits["verification_unfinished_days"])
    started = await session.scalars(
        select(VerificationCase).where(
            VerificationCase.status.in_(
                [VerificationStatus.draft, VerificationStatus.checks_failed, VerificationStatus.ready]
            ),
            VerificationCase.started_at < unfinished,
        )
    )
    for case in started:
        items.append(
            {
                "kind": "verification_unfinished",
                "severity": "warning",
                "entity_type": "verification_case",
                "entity_id": case.id,
                "message": (
                    f"Верификация #{case.attempt_number} начата, но не завершена дольше "
                    f"{limits['verification_unfinished_days']} дней"
                ),
            }
        )

    # Приложения без политики конфиденциальности и с незаполненным Data Safety
    incomplete = await session.scalars(
        select(Application).where(
            Application.status.in_(
                [
                    ApplicationStatus.ready_for_publish,
                    ApplicationStatus.compliance_review,
                    ApplicationStatus.ready_for_build,
                ]
            ),
            or_(
                Application.privacy_policy_url.is_(None),
                Application.data_safety_status != "completed",
            ),
        )
    )
    for application in incomplete:
        missing = []
        if not application.privacy_policy_url:
            missing.append("Privacy Policy")
        if application.data_safety_status.value != "completed":
            missing.append("Data Safety")
        items.append(
            {
                "kind": "application_incomplete",
                "severity": "critical",
                "entity_type": "application",
                "entity_id": application.id,
                "message": f"{application.internal_name}: не заполнено — {', '.join(missing)}",
            }
        )

    rejected = await session.scalars(
        select(PublishingCase).where(PublishingCase.outcome == PublishingOutcome.rejected)
    )
    for case in rejected:
        items.append(
            {
                "kind": "publishing_rejected",
                "severity": "critical",
                "entity_type": "publishing_case",
                "entity_id": case.id,
                "message": (
                    "Публикация отклонена: "
                    + (case.policy_category.value if case.policy_category else "без категории")
                ),
            }
        )

    order = {"critical": 0, "warning": 1, "info": 2}
    items.sort(key=lambda item: (order.get(item["severity"], 3), item["kind"]))
    return items


async def recent_events(session: AsyncSession, *, limit: int = 20) -> list[dict]:
    """Лента последних событий (§7.3)."""
    rows = await session.scalars(
        select(AuditEvent).order_by(AuditEvent.ts.desc(), AuditEvent.id.desc()).limit(limit)
    )
    return [
        {
            "ts": _iso(row.ts),
            "event_type": row.event_type,
            "entity_type": row.entity_type,
            "entity_id": row.entity_id,
            "actor_id": row.actor_id,
        }
        for row in rows
    ]


# --- §21.1 верификация ---------------------------------------------------------- #


async def verification_analytics(session: AsyncSession) -> dict:
    total = await _count(session, VerificationCase)
    responded = await _count(
        session,
        VerificationCase,
        VerificationCase.outcome.in_(
            [VerificationOutcome.approved, VerificationOutcome.rejected]
        ),
    )
    approved = await _count(
        session, VerificationCase, VerificationCase.outcome == VerificationOutcome.approved
    )
    first_attempts = await _count(
        session,
        VerificationCase,
        VerificationCase.attempt_number == 1,
        VerificationCase.outcome.in_(
            [VerificationOutcome.approved, VerificationOutcome.rejected]
        ),
    )
    first_approved = await _count(
        session,
        VerificationCase,
        VerificationCase.attempt_number == 1,
        VerificationCase.outcome == VerificationOutcome.approved,
    )

    reasons = await session.execute(
        select(VerificationCase.rejection_reason, func.count(VerificationCase.id))
        .where(VerificationCase.rejection_reason.is_not(None))
        .group_by(VerificationCase.rejection_reason)
    )
    by_type = await session.execute(
        select(
            DeveloperAccount.account_type,
            func.count(VerificationCase.id),
            func.sum(
                sql_case((VerificationCase.outcome == VerificationOutcome.approved, 1), else_=0)
            ),
        )
        .join(DeveloperAccount, DeveloperAccount.id == VerificationCase.account_id)
        .group_by(DeveloperAccount.account_type)
    )

    return {
        "attempts_total": total,
        "approval_rate": Rate(approved, responded).as_dict(),
        "first_pass_approval_rate": Rate(first_approved, first_attempts).as_dict(),
        "average_review_days": await _average_days(
            session, VerificationCase.submitted_at, VerificationCase.responded_at
        ),
        "rejection_reasons": [
            {"reason": reason.value if reason else None, "count": count}
            for reason, count in reasons
        ],
        "by_account_type": [
            {
                "account_type": account_type.value,
                "attempts": attempts,
                "approval_rate": Rate(int(approved_count or 0), attempts).as_dict(),
            }
            for account_type, attempts, approved_count in by_type
        ],
        "methodology_note": (
            "Корреляция не означает причинность (§21.5). Показатели с малой "
            f"выборкой (< {SMALL_SAMPLE} наблюдений) помечены small_sample."
        ),
    }


# --- §21.2 сборки ---------------------------------------------------------------- #


async def build_analytics(session: AsyncSession) -> dict:
    total = await _count(session, Job)
    finished = await _count(
        session, Job, Job.status.in_([JobStatus.success, JobStatus.failed])
    )
    succeeded = await _count(session, Job, Job.status == JobStatus.success)
    retried = await _count(session, Job, Job.retry_of_job_id.is_not(None))

    by_worker = await session.execute(
        select(Job.worker_id, func.count(Job.id)).where(Job.worker_id.is_not(None)).group_by(
            Job.worker_id
        )
    )
    from packages.db.models import Artifact

    artifact_bytes = (
        await session.scalar(select(func.coalesce(func.sum(Artifact.size_bytes), 0))) or 0
    )

    return {
        "builds_total": total,
        "success_rate": Rate(succeeded, finished).as_dict(),
        "average_duration_seconds": await _average_seconds(
            session, Job.started_at, Job.finished_at
        ),
        "retried_builds": retried,
        "retry_rate": Rate(retried, total).as_dict(),
        "worker_load": [{"worker_id": worker, "jobs": count} for worker, count in by_worker],
        "artifact_bytes": int(artifact_bytes),
        "methodology_note": "Показатели с малой выборкой помечены small_sample (§21.5).",
    }


# --- §21.3 публикации ------------------------------------------------------------ #


async def publishing_analytics(session: AsyncSession) -> dict:
    total = await _count(session, PublishingCase)
    responded = await _count(
        session,
        PublishingCase,
        PublishingCase.outcome.in_(
            [PublishingOutcome.approved, PublishingOutcome.rejected]
        ),
    )
    approved = await _count(
        session, PublishingCase, PublishingCase.outcome == PublishingOutcome.approved
    )

    categories = await session.execute(
        select(PublishingCase.policy_category, func.count(PublishingCase.id))
        .where(PublishingCase.policy_category.is_not(None))
        .group_by(PublishingCase.policy_category)
    )
    by_category = await session.execute(
        select(Application.category, func.count(PublishingCase.id))
        .join(Application, Application.id == PublishingCase.application_id)
        .group_by(Application.category)
    )

    from packages.db.models import PolicyIssue

    policy_issues = await _count(session, PolicyIssue)

    return {
        "submissions_total": total,
        "approval_rate": Rate(approved, responded).as_dict(),
        "average_review_days": await _average_days(
            session, PublishingCase.submitted_at, PublishingCase.responded_at
        ),
        "rejection_categories": [
            {"category": category.value if category else None, "count": count}
            for category, count in categories
        ],
        "by_application_category": [
            {"category": category, "submissions": count} for category, count in by_category
        ],
        "policy_issues": policy_issues,
        "methodology_note": "Показатели с малой выборкой помечены small_sample (§21.5).",
    }


# --- §21.4 финансы ---------------------------------------------------------------- #


async def finance_analytics(session: AsyncSession) -> dict:
    by_company = await session.execute(
        select(Expense.company_id, Expense.currency, func.sum(Expense.amount_minor))
        .group_by(Expense.company_id, Expense.currency)
    )
    by_account = await session.execute(
        select(Expense.developer_account_id, Expense.currency, func.sum(Expense.amount_minor))
        .group_by(Expense.developer_account_id, Expense.currency)
    )
    by_application = await session.execute(
        select(Expense.application_id, Expense.currency, func.sum(Expense.amount_minor))
        .group_by(Expense.application_id, Expense.currency)
    )
    by_category = await session.execute(
        select(Expense.category, Expense.currency, func.sum(Expense.amount_minor)).group_by(
            Expense.category, Expense.currency
        )
    )

    published_apps = await _count(
        session, PublishingCase, PublishingCase.status == PublishingStatus.published
    )
    totals_by_currency: dict[str, int] = {}
    for _, currency, amount in await session.execute(
        select(Expense.application_id, Expense.currency, func.sum(Expense.amount_minor)).group_by(
            Expense.application_id, Expense.currency
        )
    ):
        totals_by_currency[currency] = totals_by_currency.get(currency, 0) + int(amount or 0)

    return {
        "by_company": _money_rows(by_company, "company_id"),
        "by_account": _money_rows(by_account, "developer_account_id"),
        "by_application": _money_rows(by_application, "application_id"),
        "by_category": _money_rows(by_category, "category"),
        # Средняя стоимость считается по валютам раздельно: складывать рубли
        # с долларами без курса нельзя, а курс — это отдельная сущность,
        # которой в ТЗ нет
        "average_cost_per_published_app": [
            {
                "currency": currency,
                "amount_minor": (total // published_apps) if published_apps else None,
                "sample_size": published_apps,
                "small_sample": published_apps < SMALL_SAMPLE,
            }
            for currency, total in totals_by_currency.items()
        ],
        "methodology_note": (
            "Суммы разных валют не складываются: курс конвертации в системе "
            "не хранится."
        ),
    }


# --- §22 поиск -------------------------------------------------------------------- #


async def global_search(session: AsyncSession, query: str, *, limit: int = 10) -> dict:
    """Глобальный поиск §22.

    Чувствительные поля не индексируются: по номеру документа, ссылке на
    vault и хешу файла найти ничего нельзя. Это прямое требование §22 —
    поиск не должен становиться способом обойти разграничение доступа.
    """
    text = (query or "").strip()
    if len(text) < 2:
        return {"query": text, "results": {}}

    pattern = f"%{text.lower()}%"
    results: dict[str, list] = {}

    companies = await session.scalars(
        select(Company)
        .where(
            or_(
                func.lower(Company.legal_name).like(pattern),
                func.lower(Company.trading_name).like(pattern),
                func.lower(Company.registration_number).like(pattern),
            )
        )
        .limit(limit)
    )
    results["companies"] = [
        {"id": c.id, "title": c.legal_name, "subtitle": f"{c.country} {c.registration_number}"}
        for c in companies
    ]

    people = await session.scalars(
        select(Person)
        .where(
            or_(
                func.lower(Person.last_name).like(pattern),
                func.lower(Person.first_name).like(pattern),
                func.lower(Person.email).like(pattern),
            )
        )
        .limit(limit)
    )
    results["people"] = [
        {"id": p.id, "title": f"{p.last_name} {p.first_name}", "subtitle": p.email or ""}
        for p in people
    ]

    digits = "".join(ch for ch in text if ch.isdigit())
    if digits:
        phones = await session.scalars(
            select(Phone).where(Phone.number_e164.like(f"%{digits}%")).limit(limit)
        )
        results["phones"] = [
            {"id": p.id, "title": p.number_e164, "subtitle": p.status.value} for p in phones
        ]

    accounts = await session.scalars(
        select(DeveloperAccount)
        .where(
            or_(
                func.lower(DeveloperAccount.email).like(pattern),
                func.lower(DeveloperAccount.external_account_id).like(pattern),
            )
        )
        .limit(limit)
    )
    results["developer_accounts"] = [
        {"id": a.id, "title": a.email, "subtitle": a.status.value} for a in accounts
    ]

    applications = await session.scalars(
        select(Application)
        .where(
            or_(
                func.lower(Application.internal_name).like(pattern),
                func.lower(Application.package_name).like(pattern),
            )
        )
        .limit(limit)
    )
    results["applications"] = [
        {"id": a.id, "title": a.internal_name, "subtitle": a.package_name} for a in applications
    ]

    projects = await session.scalars(
        select(Project)
        .where(
            or_(
                func.lower(Project.key).like(pattern),
                func.lower(Project.name).like(pattern),
                func.lower(Project.package_name).like(pattern),
            )
        )
        .limit(limit)
    )
    results["projects"] = [
        {"id": p.id, "title": p.key, "subtitle": p.name} for p in projects
    ]

    if text.isdigit():
        number = int(text)
        job = await session.get(Job, number)
        if job:
            results["builds"] = [
                {"id": job.id, "title": f"Сборка #{job.id}", "subtitle": job.status.value}
            ]
        case = await session.get(PublishingCase, number)
        if case:
            results["publishing_cases"] = [
                {"id": case.id, "title": f"Публикация #{case.id}", "subtitle": case.status.value}
            ]

    return {
        "query": text,
        "results": {key: value for key, value in results.items() if value},
    }


# --- вспомогательное --------------------------------------------------------------- #


async def _count(session: AsyncSession, model, *conditions) -> int:
    query: Select = select(func.count(model.id))
    if conditions:
        query = query.where(*conditions)
    return await session.scalar(query) or 0


async def _average_days(session: AsyncSession, start_column, end_column) -> float | None:
    """Среднее время между двумя метками в днях.

    Считается в Python, а не в SQL: функции работы с датами у SQLite и
    Postgres называются по-разному, и один запрос на оба диалекта не
    написать без диалект-специфичных веток.
    """
    rows = await session.execute(
        select(start_column, end_column).where(
            start_column.is_not(None), end_column.is_not(None)
        )
    )
    spans = [
        (_aware(end) - _aware(start)).total_seconds() / 86400 for start, end in rows
    ]
    if not spans:
        return None
    return round(sum(spans) / len(spans), 2)


async def _average_seconds(session: AsyncSession, start_column, end_column) -> float | None:
    rows = await session.execute(
        select(start_column, end_column).where(
            start_column.is_not(None), end_column.is_not(None)
        )
    )
    spans = [(_aware(end) - _aware(start)).total_seconds() for start, end in rows]
    if not spans:
        return None
    return round(sum(spans) / len(spans), 1)


def _money_rows(rows, key_name: str) -> list[dict]:
    return [
        {key_name: key, "currency": currency, "amount_minor": int(amount or 0)}
        for key, currency, amount in rows
    ]


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _aware(value).isoformat()
