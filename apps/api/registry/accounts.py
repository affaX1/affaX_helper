"""Операции над Developer Accounts (ТЗ §12) и их Timeline (§18)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from packages import audit, statemachine, validation
from packages.audit import ActorContext
from packages.db.models import (
    AccessState,
    AccountStatus,
    AccountStatusHistory,
    AccountType,
    AuditEvent,
    Company,
    DeveloperAccount,
    DeveloperAccountAccess,
    Person,
    PersonCompanyRole,
    Platform,
    TwoFactorType,
    WorkEnvironment,
)
from packages.statemachine import TransitionNotAllowed
from packages.validation import ValidationError


class AccountError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass
class AccountInput:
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


@dataclass
class AccessInput:
    two_factor_type: str
    two_factor_enabled_at: date | None = None
    access_state: str | None = None
    secret_vault_ref: str | None = None
    recovery_vault_ref: str | None = None
    responsible_admin_id: int | None = None
    note: str | None = None


@dataclass
class EnvironmentInput:
    device: str | None = None
    operating_system: str | None = None
    browser: str | None = None
    usual_location: str | None = None
    corporate_network: str | None = None
    responsible_operator_id: int | None = None
    change_reason: str | None = None


async def create_account(
    session: AsyncSession, data: AccountInput, *, actor: ActorContext | None = None
) -> DeveloperAccount:
    """Создать карточку аккаунта в статусе `draft`.

    Организации обязана соответствовать компания: аккаунт типа organization
    без юридического лица не отвечает на первый же вопрос §3 — «кому
    юридически принадлежит Developer Account».
    """
    fields = await _normalize(session, data)

    existing = await session.scalar(
        select(DeveloperAccount).where(
            DeveloperAccount.platform == fields["platform"],
            DeveloperAccount.email == fields["email"],
        )
    )
    if existing is not None:
        raise AccountError(
            "ACCOUNT_DUPLICATE",
            f"Аккаунт с этим адресом уже заведён: #{existing.id}, "
            f"статус {existing.status.value}",
        )

    account = DeveloperAccount(**fields, status=AccountStatus.draft)
    # Связи — до вставки: обращение к ним у сохранённого объекта означает
    # ленивую загрузку, недопустимую в асинхронной сессии. `access` тоже
    # присваивается явно, хотя и пуст: это связь «один к одному», и её
    # чтение точно так же уходит в базу
    account.environments = []
    account.status_history = []
    account.access = None
    session.add(account)
    await session.flush()

    account.status_history.append(
        AccountStatusHistory(
            account_id=account.id,
            from_status=None,
            to_status=AccountStatus.draft,
            reason="Карточка создана",
            actor_id=actor.user_id if actor else None,
            correlation_id=actor.correlation_id if actor else None,
        )
    )
    await session.flush()

    await audit.record(
        session,
        "developer_account.created",
        actor=actor,
        entity_type="developer_account",
        entity_id=account.id,
        new_values={
            "email": account.email,
            "platform": account.platform.value,
            "account_type": account.account_type.value,
            "status": account.status.value,
        },
        links={"company_id": account.company_id},
    )
    return account


async def update_account(
    session: AsyncSession,
    account: DeveloperAccount,
    data: AccountInput,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> DeveloperAccount:
    """Изменить карточку. Статус этим путём не меняется — только переходами."""
    fields = await _normalize(session, data, current=account)

    before = {key: _plain(getattr(account, key)) for key in fields}
    for key, value in fields.items():
        setattr(account, key, value)
    after = {key: _plain(value) for key, value in fields.items()}

    old_values, new_values = audit.diff(before, after)
    if old_values:
        await audit.record(
            session,
            "developer_account.updated",
            actor=actor,
            entity_type="developer_account",
            entity_id=account.id,
            old_values=old_values,
            new_values=new_values,
            reason=reason,
        )
    await session.flush()
    return account


async def transition(
    session: AsyncSession,
    account: DeveloperAccount,
    target: AccountStatus,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> DeveloperAccount:
    """Перевести аккаунт в другой статус (§12.5).

    Единственный путь смены статуса во всей системе. Проверка графа, запись
    в историю, проставление даты этапа и событие журнала происходят вместе и
    в одной транзакции: разъехавшись, они дали бы историю, не совпадающую с
    текущим статусом.
    """
    statemachine.require_transition(account.status, target)

    previous = account.status
    now = datetime.now(UTC)
    account.status = target
    account.status_changed_at = now
    for field, value in statemachine.stage_timestamps(target, now=now).items():
        # Дата этапа ставится один раз: повторный проход того же статуса
        # (например, после апелляции) не должен переписывать дату оплаты
        if getattr(account, field) is None:
            setattr(account, field, value)

    account.status_history.append(
        AccountStatusHistory(
            account_id=account.id,
            from_status=previous,
            to_status=target,
            reason=reason,
            actor_id=actor.user_id if actor else None,
            correlation_id=actor.correlation_id if actor else None,
            ts=now,
        )
    )

    await audit.record(
        session,
        "developer_account.status_changed",
        actor=actor,
        entity_type="developer_account",
        entity_id=account.id,
        old_values={"status": previous.value},
        new_values={"status": target.value},
        reason=reason,
    )
    await session.flush()
    return account


async def set_access(
    session: AsyncSession,
    account: DeveloperAccount,
    data: AccessInput,
    *,
    actor: ActorContext | None = None,
) -> DeveloperAccountAccess:
    """Записать метаданные доступа и 2FA (§12.2).

    Принимаются только ссылки на секреты во внешнем хранилище. Сами пароль,
    TOTP seed и резервные коды сюда не передаются: в модели для них нет
    полей, а в этом dataclass — параметров.
    """
    try:
        factor = TwoFactorType(data.two_factor_type)
    except ValueError as exc:
        raise ValidationError(
            "two_factor_type", "unknown_two_factor", f"Неизвестный тип: «{data.two_factor_type}»"
        ) from exc
    state = AccessState(data.access_state) if data.access_state else AccessState.unknown

    access = account.access or DeveloperAccountAccess(account_id=account.id)
    previous = {
        "two_factor_type": access.two_factor_type.value if access.two_factor_type else None,
        "access_state": access.access_state.value if access.access_state else None,
    }

    access.two_factor_type = factor
    access.two_factor_enabled_at = data.two_factor_enabled_at
    access.access_state = state
    access.secret_vault_ref = (data.secret_vault_ref or "").strip() or None
    access.recovery_vault_ref = (data.recovery_vault_ref or "").strip() or None
    access.responsible_admin_id = data.responsible_admin_id
    access.note = (data.note or "").strip() or None
    access.last_checked_at = datetime.now(UTC)

    if account.access is None:
        account.access = access
    await session.flush()

    await audit.record(
        session,
        "developer_account.access_updated",
        actor=actor,
        entity_type="developer_account",
        entity_id=account.id,
        old_values=previous,
        new_values={"two_factor_type": factor.value, "access_state": state.value},
    )
    return access


async def add_environment(
    session: AsyncSession,
    account: DeveloperAccount,
    data: EnvironmentInput,
    *,
    actor: ActorContext | None = None,
) -> WorkEnvironment:
    """Зафиксировать рабочее окружение (§12.3).

    Прежнее помечается неактуальным, а не удаляется: смена устройства — как
    раз то, что интересно аудиту.
    """
    for previous in account.environments:
        previous.is_current = False

    environment = WorkEnvironment(
        account_id=account.id,
        device=(data.device or "").strip() or None,
        operating_system=(data.operating_system or "").strip() or None,
        browser=(data.browser or "").strip() or None,
        usual_location=(data.usual_location or "").strip() or None,
        corporate_network=(data.corporate_network or "").strip() or None,
        responsible_operator_id=data.responsible_operator_id,
        change_reason=(data.change_reason or "").strip() or None,
        is_current=True,
    )
    account.environments.append(environment)
    await session.flush()

    await audit.record(
        session,
        "developer_account.environment_changed",
        actor=actor,
        entity_type="developer_account",
        entity_id=account.id,
        new_values={"device": environment.device, "os": environment.operating_system},
        reason=data.change_reason,
    )
    return environment


async def get_account(session: AsyncSession, account_id: int) -> DeveloperAccount | None:
    return await session.scalar(
        select(DeveloperAccount)
        .options(
            selectinload(DeveloperAccount.access),
            selectinload(DeveloperAccount.environments),
            selectinload(DeveloperAccount.status_history),
        )
        .where(DeveloperAccount.id == account_id)
    )


async def list_accounts(
    session: AsyncSession,
    *,
    query: str | None = None,
    status: AccountStatus | None = None,
    company_id: int | None = None,
    country: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[DeveloperAccount], int]:
    conditions = []
    if status is not None:
        conditions.append(DeveloperAccount.status == status)
    if company_id is not None:
        conditions.append(DeveloperAccount.company_id == company_id)
    if country:
        conditions.append(DeveloperAccount.country == country.upper())
    if query:
        pattern = f"%{query.strip().lower()}%"
        conditions.append(
            or_(
                func.lower(DeveloperAccount.email).like(pattern),
                func.lower(DeveloperAccount.external_account_id).like(pattern),
            )
        )

    total = await session.scalar(select(func.count(DeveloperAccount.id)).where(*conditions)) or 0
    rows = await session.scalars(
        select(DeveloperAccount)
        .where(*conditions)
        .options(selectinload(DeveloperAccount.access))
        .order_by(DeveloperAccount.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total


async def timeline(session: AsyncSession, account: DeveloperAccount) -> list[dict]:
    """Хронологическая лента событий по карточке (§18).

    Собирается из двух источников: истории статусов и общего журнала. Первая
    отвечает на вопрос «где аккаунт был», второй — «что с ним делали»; ни
    один по отдельности ленту §18 не даёт.
    """
    events: list[dict] = [
        {
            "ts": _iso(row.ts),
            "kind": "status",
            "event_type": "status_changed",
            "from": row.from_status.value if row.from_status else None,
            "to": row.to_status.value,
            "reason": row.reason,
            "actor_id": row.actor_id,
            "correlation_id": row.correlation_id,
        }
        for row in account.status_history
    ]

    audit_rows = await session.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.entity_type == "developer_account",
            AuditEvent.entity_id == account.id,
            # Смена статуса уже есть в истории — второй раз показывать её
            # значит рисовать в ленте две строки об одном событии
            AuditEvent.event_type != "developer_account.status_changed",
        )
        .order_by(AuditEvent.ts)
    )
    events.extend(
        {
            "ts": _iso(row.ts),
            "kind": "action",
            "event_type": row.event_type,
            "old_values": row.old_values,
            "new_values": row.new_values,
            "reason": row.reason,
            "actor_id": row.actor_id,
            "correlation_id": row.correlation_id,
        }
        for row in audit_rows
    )

    # При равных метках времени статус идёт раньше действия: создание
    # карточки и её первый статус происходят в одну и ту же миллисекунду, и
    # лента должна начинаться с появления карточки, а не с записи о нём
    events.sort(key=lambda item: (item["ts"] or "", 0 if item["kind"] == "status" else 1))
    return events


async def _normalize(
    session: AsyncSession, data: AccountInput, *, current: DeveloperAccount | None = None
) -> dict:
    try:
        account_type = AccountType(data.account_type)
    except ValueError as exc:
        raise ValidationError(
            "account_type", "unknown_account_type", f"Неизвестный тип: «{data.account_type}»"
        ) from exc

    platform = Platform(data.platform) if data.platform else Platform.google_play

    if account_type is AccountType.organization and data.company_id is None:
        raise ValidationError(
            "company_id",
            "company_required",
            "Аккаунт организации должен быть привязан к компании: без неё "
            "неизвестно, кому он юридически принадлежит (§3)",
        )

    if data.company_id is not None:
        company = await session.get(Company, data.company_id)
        if company is None:
            raise AccountError("COMPANY_NOT_FOUND", "Компания не найдена")

    for field, person_id in (
        ("owner_person_id", data.owner_person_id),
        ("representative_person_id", data.representative_person_id),
        ("technical_admin_person_id", data.technical_admin_person_id),
    ):
        if person_id is not None and await session.get(Person, person_id) is None:
            raise ValidationError(field, "person_not_found", f"Человек #{person_id} не найден")

    # Представитель организации должен иметь роль в этой компании: иначе
    # критическая проверка §13.4 «представитель имеет подтверждённые
    # полномочия» окажется без предмета проверки
    if data.representative_person_id and data.company_id:
        role = await session.scalar(
            select(PersonCompanyRole).where(
                PersonCompanyRole.person_id == data.representative_person_id,
                PersonCompanyRole.company_id == data.company_id,
            )
        )
        if role is None:
            raise AccountError(
                "REPRESENTATIVE_NOT_LINKED",
                "У выбранного представителя нет роли в этой компании — "
                "сначала назначьте её в карточке человека",
            )

    return {
        "platform": platform,
        "email": validation.normalize_email(data.email, "email") or _required("email"),
        "account_type": account_type,
        "company_id": data.company_id,
        "owner_person_id": data.owner_person_id,
        "representative_person_id": data.representative_person_id,
        "technical_admin_person_id": data.technical_admin_person_id,
        "country": validation.normalize_country(data.country) or _required("country"),
        "language": (data.language or "").strip() or None,
        "phone_id": data.phone_id,
        "payment_method_id": data.payment_method_id,
        "external_account_id": (data.external_account_id or "").strip() or None,
        "credentials_vault_ref": (data.credentials_vault_ref or "").strip() or None,
        "description": (data.description or "").strip() or None,
    }


def _required(field: str):
    raise ValidationError(field, "required", "Поле обязательно")


def _plain(value):
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, date | datetime):
        return value.isoformat()
    return value


def _iso(value: datetime | None) -> str | None:
    """Время в ISO 8601 всегда с зоной.

    SQLite хранит datetime без зоны и отдаёт наивное значение, Postgres —
    с зоной. Без приведения одно и то же поле возвращалось бы то с «+00:00»,
    то без него, и клиент, разбирающий ISO, считал бы второй вариант местным
    временем. По §28.2 время хранится в UTC — его и объявляем явно.
    """
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def as_dict(account: DeveloperAccount, *, with_details: bool = True) -> dict:
    """Представление аккаунта.

    Ссылок на секреты в ответе нет: по §12.2 они не выводятся в списках, а
    отдельного «показать ссылку» не существует — по ней всё равно нужен
    доступ к vault.
    """
    payload = {
        "id": account.id,
        "platform": account.platform.value,
        "email": account.email,
        "account_type": account.account_type.value,
        "company_id": account.company_id,
        "owner_person_id": account.owner_person_id,
        "representative_person_id": account.representative_person_id,
        "technical_admin_person_id": account.technical_admin_person_id,
        "country": account.country,
        "language": account.language,
        "phone_id": account.phone_id,
        "payment_method_id": account.payment_method_id,
        "external_account_id": account.external_account_id,
        "status": account.status.value,
        "status_changed_at": _iso(account.status_changed_at),
        "allowed_transitions": sorted(
            s.value for s in statemachine.allowed_targets(account.status)
        ),
        "registration_started_at": _iso(account.registration_started_at),
        "account_created_at": _iso(account.account_created_at),
        "paid_at": _iso(account.paid_at),
        "activated_at": _iso(account.activated_at),
        "description": account.description,
    }
    if with_details:
        access = account.access
        payload["access"] = (
            {
                "two_factor_type": access.two_factor_type.value,
                "two_factor_enabled_at": (
                    access.two_factor_enabled_at.isoformat()
                    if access.two_factor_enabled_at
                    else None
                ),
                "access_state": access.access_state.value,
                "last_checked_at": _iso(access.last_checked_at),
                "has_secret_ref": bool(access.secret_vault_ref),
                "has_recovery_ref": bool(access.recovery_vault_ref),
                "responsible_admin_id": access.responsible_admin_id,
                "note": access.note,
            }
            if access
            else None
        )
        payload["environments"] = [
            {
                "id": e.id,
                "device": e.device,
                "operating_system": e.operating_system,
                "browser": e.browser,
                "usual_location": e.usual_location,
                "corporate_network": e.corporate_network,
                "last_login_at": _iso(e.last_login_at),
                "is_current": e.is_current,
                "change_reason": e.change_reason,
            }
            for e in account.environments
        ]
    return payload


def transition_error(exc: TransitionNotAllowed) -> tuple[str, str]:
    return exc.code, str(exc)
