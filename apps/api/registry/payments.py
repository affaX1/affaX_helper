"""Платёжные методы и операции оплаты (ТЗ §11).

Модуль сознательно беден: он умеет хранить имя держателя, последние четыре
цифры и billing address — и не умеет хранить ничего из §11.2. Попытка
передать запрещённое поле отвергается явной ошибкой, а не игнорируется:
молча отброшенный CVV выглядит для вызывающего как успешно сохранённый.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages import audit, validation
from packages.audit import ActorContext
from packages.db.models import (
    OwnerKind,
    Payment,
    PaymentKind,
    PaymentMethod,
    PaymentMethodStatus,
    PaymentMethodType,
    PaymentStatus,
)
from packages.validation import ValidationError


class PaymentError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass
class PaymentMethodInput:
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


@dataclass
class PaymentInput:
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


async def create_method(
    session: AsyncSession,
    data: PaymentMethodInput,
    *,
    raw_payload: dict | None = None,
    actor: ActorContext | None = None,
) -> PaymentMethod:
    """Создать платёжный метод.

    `raw_payload` — исходное тело запроса. Оно проверяется на запрещённые
    поля до всего остального: смысл проверки в том, чтобы интеграция,
    написанная позже и передающая лишнее «на всякий случай», падала громко.
    """
    if raw_payload:
        validation.assert_no_forbidden_payment_data(raw_payload)

    fields = _normalize_method(data)
    method = PaymentMethod(**fields, status=PaymentMethodStatus.active)
    session.add(method)
    await session.flush()

    await audit.record(
        session,
        "payment_method.created",
        actor=actor,
        entity_type="payment_method",
        entity_id=method.id,
        new_values={
            "type": method.type.value,
            "owner_kind": method.owner_kind.value,
            "last4": method.last4,
        },
        links={
            "person_id": method.owner_person_id,
            "company_id": method.owner_company_id,
        },
    )
    return method


async def register_payment(
    session: AsyncSession, data: PaymentInput, *, actor: ActorContext | None = None
) -> Payment:
    """Зарегистрировать операцию оплаты (§11.3).

    Повторная регистрация с тем же внешним идентификатором отвергается —
    §30.2 прямо требует отсутствия двойной регистрации платежа, а повторная
    отправка формы и ретрай очереди случаются регулярно.
    """
    if data.amount_minor <= 0:
        raise ValidationError("amount_minor", "invalid_amount", "Сумма должна быть больше нуля")

    try:
        kind = PaymentKind(data.kind)
    except ValueError as exc:
        raise ValidationError("kind", "unknown_payment_kind", f"Неизвестный тип: «{data.kind}»") from exc
    status = PaymentStatus(data.status) if data.status else PaymentStatus.pending

    external_id = (data.external_transaction_id or "").strip() or None
    if external_id:
        existing = await session.scalar(
            select(Payment).where(Payment.external_transaction_id == external_id)
        )
        if existing is not None:
            raise PaymentError(
                "PAYMENT_DUPLICATE",
                f"Платёж с идентификатором {external_id} уже зарегистрирован: #{existing.id}",
            )

    payment = Payment(
        payment_method_id=data.payment_method_id,
        developer_account_id=data.developer_account_id,
        amount_minor=data.amount_minor,
        currency=validation.normalize_currency(data.currency) or "",
        paid_at=data.paid_at,
        kind=kind,
        status=status,
        external_transaction_id=external_id,
        receipt_document_id=data.receipt_document_id,
        note=(data.note or "").strip() or None,
    )
    session.add(payment)
    await session.flush()

    await audit.record(
        session,
        "payment.registered",
        actor=actor,
        entity_type="payment",
        entity_id=payment.id,
        new_values={
            "amount_minor": payment.amount_minor,
            "currency": payment.currency,
            "kind": kind.value,
            "status": status.value,
        },
        links={"payment_method_id": data.payment_method_id},
    )
    return payment


async def change_method_status(
    session: AsyncSession,
    method: PaymentMethod,
    target: PaymentMethodStatus,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> PaymentMethod:
    previous = method.status
    method.status = target
    await audit.record(
        session,
        "payment_method.status_changed",
        actor=actor,
        entity_type="payment_method",
        entity_id=method.id,
        old_values={"status": previous.value},
        new_values={"status": target.value},
        reason=reason,
    )
    await session.flush()
    return method


async def get_method(session: AsyncSession, method_id: int) -> PaymentMethod | None:
    return await session.get(PaymentMethod, method_id)


async def list_methods(
    session: AsyncSession,
    *,
    owner_company_id: int | None = None,
    owner_person_id: int | None = None,
    status: PaymentMethodStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[PaymentMethod], int]:
    conditions = []
    if owner_company_id is not None:
        conditions.append(PaymentMethod.owner_company_id == owner_company_id)
    if owner_person_id is not None:
        conditions.append(PaymentMethod.owner_person_id == owner_person_id)
    if status is not None:
        conditions.append(PaymentMethod.status == status)

    total = await session.scalar(select(func.count(PaymentMethod.id)).where(*conditions)) or 0
    rows = await session.scalars(
        select(PaymentMethod)
        .where(*conditions)
        .order_by(PaymentMethod.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total


def _normalize_method(data: PaymentMethodInput) -> dict:
    try:
        method_type = PaymentMethodType(data.type)
    except ValueError as exc:
        raise ValidationError("type", "unknown_method_type", f"Неизвестный тип: «{data.type}»") from exc
    try:
        owner_kind = OwnerKind(data.owner_kind)
    except ValueError as exc:
        raise ValidationError(
            "owner_kind", "unknown_owner_kind", f"Неизвестный владелец: «{data.owner_kind}»"
        ) from exc

    owner_id = data.owner_person_id if owner_kind is OwnerKind.person else data.owner_company_id
    if owner_id is None:
        raise ValidationError(
            "owner_person_id" if owner_kind is OwnerKind.person else "owner_company_id",
            "owner_required",
            "Владелец платёжного метода обязателен: по §13.4 сверяется, "
            "принадлежит ли платёжный профиль заявителю",
        )

    return {
        "type": method_type,
        "card_network": (data.card_network or "").strip() or None,
        "bank": (data.bank or "").strip() or None,
        "issuing_country": validation.normalize_country(data.issuing_country, "issuing_country"),
        "currency": validation.normalize_currency(data.currency),
        "holder_name": validation.normalize_name(data.holder_name, "holder_name"),
        "owner_kind": owner_kind,
        "owner_person_id": data.owner_person_id if owner_kind is OwnerKind.person else None,
        "owner_company_id": data.owner_company_id if owner_kind is OwnerKind.company else None,
        "last4": validation.normalize_last4(data.last4),
        "provider_token_ref": (data.provider_token_ref or "").strip() or None,
        "billing_address_country": validation.normalize_country(
            data.billing_address_country, "billing_address_country"
        ),
        "billing_address_city": (data.billing_address_city or "").strip() or None,
        "billing_address_postal_code": (data.billing_address_postal_code or "").strip() or None,
        "billing_address_street": (data.billing_address_street or "").strip() or None,
        "added_at": data.added_at,
        "note": (data.note or "").strip() or None,
    }


def as_dict(method: PaymentMethod) -> dict:
    return {
        "id": method.id,
        "type": method.type.value,
        "card_network": method.card_network,
        "bank": method.bank,
        "issuing_country": method.issuing_country,
        "currency": method.currency,
        "holder_name": method.holder_name,
        "owner_kind": method.owner_kind.value,
        "owner_person_id": method.owner_person_id,
        "owner_company_id": method.owner_company_id,
        "last4": method.last4,
        "masked": f"•••• {method.last4}" if method.last4 else None,
        "billing_address": {
            "country": method.billing_address_country,
            "city": method.billing_address_city,
            "postal_code": method.billing_address_postal_code,
            "street": method.billing_address_street,
        },
        "status": method.status.value,
        "added_at": method.added_at.isoformat() if method.added_at else None,
        "note": method.note,
    }


def payment_as_dict(payment: Payment) -> dict:
    return {
        "id": payment.id,
        "payment_method_id": payment.payment_method_id,
        "developer_account_id": payment.developer_account_id,
        "amount_minor": payment.amount_minor,
        "currency": payment.currency,
        "paid_at": payment.paid_at.isoformat() if payment.paid_at else None,
        "kind": payment.kind.value,
        "status": payment.status.value,
        "external_transaction_id": payment.external_transaction_id,
        "receipt_document_id": payment.receipt_document_id,
        "note": payment.note,
    }
