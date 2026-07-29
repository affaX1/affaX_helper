"""Формы создания и редактирования (ТЗ §40).

Формы вызывают те же сервисы, что и API: правила «что считать дубликатом» и
«какой переход разрешён» живут в одном месте. Иначе через форму однажды
удалось бы завести то, что API отвергает.

Ошибка валидации не теряет введённое: форма отрисовывается заново с теми же
значениями и подсветкой конкретного поля. Заставлять человека набирать
двадцать полей заново из-за опечатки в одном — самый дешёвый способ сделать
интерфейс неработоспособным.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.context import actor_from
from apps.api.perimeter import CSRF_COOKIE
from apps.api.registry import (
    accounts,
    applications,
    companies,
    documents,
    payments,
    people,
    phones,
    publishing,
    verification,
)
from apps.api.templating import templates
from packages import storage, validation
from packages.db.models import (
    AccountType,
    AddressKind,
    Application,
    ApplicationVersion,
    Company,
    CompanyRole,
    ConsentStatus,
    DeveloperAccount,
    DocumentType,
    EntityType,
    Expense,
    LegalBasis,
    OwnerKind,
    PaymentMethod,
    PaymentMethodType,
    Person,
    Phone,
    PhoneType,
    Platform,
    TargetAudience,
    Track,
    VerificationType,
)
from packages.db.session import get_session
from packages.security import Permission, allows
from packages.validation import ValidationError

router = APIRouter(include_in_schema=False)


# --------------------------------------------------------------------------- #
# Общая механика
# --------------------------------------------------------------------------- #


@dataclass
class Option:
    value: str
    label: str


def enum_options(enum_class, labels: dict[str, str] | None = None) -> list[Option]:
    """Варианты выбора из перечисления.

    Русские подписи — отдельным словарём: значение уходит в базу и в API и
    меняться не должно, а подпись существует для человека.
    """
    labels = labels or {}
    return [Option(item.value, labels.get(item.value, item.value)) for item in enum_class]


def _forbidden(request: Request, message: str) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "error.html", {"code": 403, "message": message}, status_code=403
    )


def _may(request: Request, permission: Permission) -> bool:
    user = getattr(request.state, "user", None)
    return bool(user) and allows(user.role, permission)


def _render(
    request: Request,
    *,
    nav: str,
    title: str,
    action: str,
    groups: list[dict],
    values: dict | None = None,
    subtitle: str | None = None,
    back_url: str | None = None,
    submit_label: str | None = None,
    error: str | None = None,
    error_field: str | None = None,
    has_files: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "entity_form.html",
        {
            "nav": nav,
            "title": title,
            "subtitle": subtitle,
            "action": action,
            "groups": groups,
            "values": values or {},
            "back_url": back_url,
            "submit_label": submit_label,
            "error": error,
            "error_field": error_field,
            "has_files": has_files,
            "csrf_token": request.cookies.get(CSRF_COOKIE, ""),
        },
        status_code=status_code,
    )


def _text(form, name: str) -> str | None:
    value = (form.get(name) or "").strip()
    return value or None


def _int(form, name: str) -> int | None:
    value = (form.get(name) or "").strip()
    return int(value) if value.isdigit() else None


def _bool(form, name: str) -> bool:
    # Браузер не присылает снятый чекбокс вовсе — «не пришло» читается как
    # «выключено», а не как «не задано»
    return form.get(name) is not None


def _date(form, name: str) -> date | None:
    value = (form.get(name) or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _money_to_minor(form, name: str) -> int | None:
    """Сумма из формы в минорные единицы.

    Человек вводит «25.00», а хранится 2500: деньги не хранятся в плавающей
    точке, и преобразование должно происходить ровно на границе ввода.
    """
    raw = (form.get(name) or "").strip().replace(",", ".").replace(" ", "")
    if not raw:
        return None
    try:
        return int(round(float(raw) * 100))
    except ValueError:
        return None


async def _options_from(session: AsyncSession, model, label) -> list[Option]:
    """Варианты выбора из справочной таблицы.

    Ограничение в 200 записей осознанное: выпадающий список на тысячу
    компаний бесполезен, и на этом объёме нужен поиск, а не select. Пока
    объём меньше — так проще и работает.
    """
    rows = await session.scalars(select(model).order_by(model.id.desc()).limit(200))
    return [Option(str(row.id), label(row)) for row in rows]


# Русские подписи значений. Держатся здесь, а не в моделях: значение — часть
# контракта API и меняться не должно, подпись существует для человека.
ENTITY_TYPES = {
    "sole_proprietor": "Индивидуальный предприниматель",
    "llc": "ООО / LLC",
    "joint_stock": "Акционерное общество",
    "partnership": "Товарищество",
    "nonprofit": "Некоммерческая организация",
    "other": "Другое",
}
LEGAL_BASES = {
    "contract": "Договор",
    "consent": "Согласие",
    "legitimate_interest": "Законный интерес",
    "legal_obligation": "Требование закона",
}
CONSENT_STATES = {
    "not_required": "Не требуется",
    "pending": "Ожидается",
    "granted": "Получено",
    "withdrawn": "Отозвано",
}
ADDRESS_KINDS = {
    "registered": "Юридический",
    "operating": "Фактический",
    "billing": "Платёжный",
    "residential": "Проживания",
    "postal": "Почтовый",
}
PHONE_TYPES = {"sim": "SIM", "esim": "eSIM", "corporate_voip": "Корпоративный VoIP"}
OWNER_KINDS = {"person": "Человек", "company": "Компания"}
METHOD_TYPES = {
    "card": "Карта",
    "bank_account": "Банковский счёт",
    "payment_service": "Платёжный сервис",
    "other": "Другое",
}
ACCOUNT_TYPES = {"individual": "Физическое лицо", "organization": "Организация"}
PLATFORMS = {"google_play": "Google Play", "app_store": "App Store", "other": "Другая"}
AUDIENCES = {
    "children": "Дети",
    "teens": "Подростки",
    "adults": "Взрослые",
    "mixed": "Смешанная",
}
COMPANY_ROLES = {
    "owner": "Владелец",
    "director": "Директор",
    "authorized_representative": "Официальный представитель",
    "employee": "Сотрудник",
    "technical_administrator": "Технический администратор",
    "billing_contact": "Контакт по оплате",
    "legal_contact": "Юридический контакт",
}
VERIFICATION_TYPES = {
    "identity": "Личность",
    "business": "Компания",
    "address": "Адрес",
    "payments_profile": "Платёжный профиль",
    "phone": "Телефон",
    "duns": "D-U-N-S",
    "combined": "Комплексная",
    "other": "Другое",
}
TRACKS = {
    "internal_testing": "Internal testing",
    "closed_testing": "Closed testing",
    "open_testing": "Open testing",
    "production": "Production",
}
DOCUMENT_TYPES = {
    "certificate_of_incorporation": "Свидетельство о регистрации",
    "registry_extract": "Выписка из реестра",
    "articles": "Устав",
    "proof_of_address": "Подтверждение адреса",
    "tax_document": "Налоговый документ",
    "duns_confirmation": "Подтверждение D-U-N-S",
    "representative_authorization": "Доверенность представителя",
    "passport": "Паспорт",
    "id_card": "Удостоверение личности",
    "driver_license": "Водительское удостоверение",
    "residence_permit": "Вид на жительство",
    "payment_receipt": "Квитанция об оплате",
    "bank_statement": "Банковская выписка",
    "screenshot": "Скриншот",
    "correspondence": "Переписка",
    "other": "Другое",
}
EXPENSE_CATEGORIES = {
    "registration_fee": "Регистрационный платёж",
    "legal_documents": "Юридические документы",
    "duns": "D-U-N-S",
    "development": "Разработка",
    "design": "Дизайн",
    "localization": "Локализация",
    "testing": "Тестирование",
    "infrastructure": "Инфраструктура",
    "support": "Поддержка",
    "other": "Прочее",
}


# --------------------------------------------------------------------------- #
# Компании §8
# --------------------------------------------------------------------------- #


def _company_groups() -> list[dict]:
    return [
        {
            "title": "Юридические данные",
            "fields": [
                {
                    "name": "legal_name",
                    "label": "Юридическое название",
                    "required": True,
                    "placeholder": 'ООО "Ромашка"',
                    "hint": "Ровно как в выписке из реестра — с ним сверяется checklist §13.4",
                },
                {"name": "trading_name", "label": "Торговое название"},
                {
                    "name": "entity_type",
                    "label": "Организационно-правовая форма",
                    "type": "select",
                    "required": True,
                    "options": enum_options(EntityType, ENTITY_TYPES),
                },
                {
                    "name": "country",
                    "label": "Страна",
                    "required": True,
                    "placeholder": "RU",
                    "maxlength": 2,
                    "hint": "Двухбуквенный код ISO 3166-1",
                },
                {
                    "name": "registration_number",
                    "label": "Регистрационный номер",
                    "required": True,
                    "placeholder": "1027700132195",
                },
                {"name": "tax_number", "label": "Налоговый номер"},
                {
                    "name": "duns",
                    "label": "D-U-N-S",
                    "placeholder": "123456789",
                    "hint": "Девять цифр. Организациям Google обычно требует его",
                },
                {"name": "incorporation_date", "label": "Дата регистрации", "type": "date"},
            ],
        },
        {
            "title": "Юридический адрес",
            "hint": "Без него критическая проверка §8.5 не пройдёт",
            "fields": [
                {"name": "address_country", "label": "Страна", "maxlength": 2, "placeholder": "RU"},
                {"name": "address_region", "label": "Регион"},
                {"name": "address_city", "label": "Город"},
                {"name": "address_postal_code", "label": "Индекс"},
                {"name": "address_street", "label": "Улица и дом"},
            ],
        },
        {
            "title": "Контакты",
            "fields": [
                {"name": "website", "label": "Сайт", "placeholder": "example.com"},
                {"name": "corporate_email", "label": "Корпоративная почта", "type": "email"},
                {"name": "description", "label": "Описание", "type": "textarea"},
            ],
        },
    ]


def _company_input(form) -> companies.CompanyInput:
    addresses = []
    if _text(form, "address_city") and _text(form, "address_street"):
        addresses.append(
            companies.AddressInput(
                kind="registered",
                country=_text(form, "address_country") or _text(form, "country") or "",
                region=_text(form, "address_region"),
                city=_text(form, "address_city"),
                postal_code=_text(form, "address_postal_code"),
                street=_text(form, "address_street"),
            )
        )
    return companies.CompanyInput(
        legal_name=_text(form, "legal_name") or "",
        entity_type=_text(form, "entity_type") or "",
        country=_text(form, "country") or "",
        registration_number=_text(form, "registration_number") or "",
        trading_name=_text(form, "trading_name"),
        tax_number=_text(form, "tax_number"),
        duns=_text(form, "duns"),
        incorporation_date=_date(form, "incorporation_date"),
        website=_text(form, "website"),
        corporate_email=_text(form, "corporate_email"),
        description=_text(form, "description"),
        addresses=addresses or None,
    )


@router.get("/companies/new", response_class=HTMLResponse)
async def company_form(request: Request):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Создание компаний закрыто для вашей роли")
    return _render(
        request,
        nav="companies",
        title="Новая компания",
        subtitle="С компании начинается вся цепочка учёта",
        action="/companies/new",
        groups=_company_groups(),
        back_url="/companies",
        submit_label="Создать компанию",
    )


@router.post("/companies/new", response_class=HTMLResponse)
async def company_create(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Создание компаний закрыто для вашей роли")

    form = await request.form()
    try:
        company = await companies.create_company(
            session, _company_input(form), actor=actor_from(request)
        )
    except (ValidationError, companies.CompanyError) as exc:
        return _render(
            request,
            nav="companies",
            title="Новая компания",
            action="/companies/new",
            groups=_company_groups(),
            values=dict(form),
            back_url="/companies",
            submit_label="Создать компанию",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse(f"/companies/{company.id}", status_code=303)


@router.get("/companies/{company_id}/edit", response_class=HTMLResponse)
async def company_edit_form(
    request: Request, company_id: int, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Редактирование компаний закрыто для вашей роли")

    company = await companies.get_company(session, company_id)
    if company is None:
        return templates.TemplateResponse(
            request, "error.html", {"code": 404, "message": "Компания не найдена"},
            status_code=404,
        )

    registered = next((a for a in company.addresses if a.kind is AddressKind.registered), None)
    values = {
        "legal_name": company.legal_name,
        "trading_name": company.trading_name,
        "entity_type": company.entity_type.value,
        "country": company.country,
        "registration_number": company.registration_number,
        "tax_number": company.tax_number,
        "duns": company.duns,
        "incorporation_date": (
            company.incorporation_date.isoformat() if company.incorporation_date else ""
        ),
        "website": company.website,
        "corporate_email": company.corporate_email,
        "description": company.description,
        "address_country": registered.country if registered else "",
        "address_region": registered.region if registered else "",
        "address_city": registered.city if registered else "",
        "address_postal_code": registered.postal_code if registered else "",
        "address_street": registered.street if registered else "",
    }

    return _render(
        request,
        nav="companies",
        title=f"Изменение: {company.legal_name}",
        subtitle="Прежние значения сохранятся в журнале (§4.2)",
        action=f"/companies/{company_id}/edit",
        groups=_company_groups(),
        values=values,
        back_url=f"/companies/{company_id}",
        submit_label="Сохранить изменения",
    )


@router.post("/companies/{company_id}/edit", response_class=HTMLResponse)
async def company_update(
    request: Request, company_id: int, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Редактирование компаний закрыто для вашей роли")

    company = await companies.get_company(session, company_id)
    if company is None:
        return templates.TemplateResponse(
            request, "error.html", {"code": 404, "message": "Компания не найдена"},
            status_code=404,
        )

    form = await request.form()
    try:
        await companies.update_company(
            session,
            company,
            _company_input(form),
            reason=_text(form, "reason"),
            actor=actor_from(request),
        )
    except (ValidationError, companies.CompanyError) as exc:
        return _render(
            request,
            nav="companies",
            title=f"Изменение: {company.legal_name}",
            action=f"/companies/{company_id}/edit",
            groups=_company_groups(),
            values=dict(form),
            back_url=f"/companies/{company_id}",
            submit_label="Сохранить изменения",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse(f"/companies/{company_id}", status_code=303)


# --------------------------------------------------------------------------- #
# Люди §9
# --------------------------------------------------------------------------- #


def _person_groups() -> list[dict]:
    return [
        {
            "title": "Личные данные",
            "fields": [
                {"name": "last_name", "label": "Фамилия", "required": True},
                {"name": "first_name", "label": "Имя", "required": True},
                {"name": "middle_names", "label": "Отчество или средние имена"},
                {"name": "birth_date", "label": "Дата рождения", "type": "date"},
                {"name": "citizenship", "label": "Гражданство", "maxlength": 2, "placeholder": "RU"},
                {
                    "name": "residence_country",
                    "label": "Страна проживания",
                    "maxlength": 2,
                    "placeholder": "RU",
                },
            ],
        },
        {
            "title": "Правовое основание обработки",
            "hint": "Без основания карточку создать нельзя (§39.1). Это не формальность: "
            "хранение персональных данных без основания и есть нарушение, ради "
            "предотвращения которого написан раздел.",
            "fields": [
                {
                    "name": "legal_basis",
                    "label": "Основание",
                    "type": "select",
                    "required": True,
                    "options": enum_options(LegalBasis, LEGAL_BASES),
                },
                {
                    "name": "legal_basis_note",
                    "label": "Реквизиты основания",
                    "placeholder": "Договор №12 от 01.03.2026",
                },
                {
                    "name": "consent_status",
                    "label": "Статус согласия",
                    "type": "select",
                    "options": enum_options(ConsentStatus, CONSENT_STATES),
                },
            ],
        },
        {
            "title": "Контакты",
            "fields": [
                {"name": "email", "label": "Почта", "type": "email"},
                {"name": "telegram", "label": "Telegram", "placeholder": "username"},
                {"name": "position", "label": "Должность"},
                {"name": "note", "label": "Примечание", "type": "textarea"},
            ],
        },
    ]


def _person_input(form) -> people.PersonInput:
    return people.PersonInput(
        first_name=_text(form, "first_name") or "",
        last_name=_text(form, "last_name") or "",
        legal_basis=_text(form, "legal_basis") or "",
        middle_names=_text(form, "middle_names"),
        birth_date=_date(form, "birth_date"),
        citizenship=_text(form, "citizenship"),
        residence_country=_text(form, "residence_country"),
        email=_text(form, "email"),
        telegram=_text(form, "telegram"),
        position=_text(form, "position"),
        note=_text(form, "note"),
        legal_basis_note=_text(form, "legal_basis_note"),
        consent_status=_text(form, "consent_status"),
    )


@router.get("/people/new", response_class=HTMLResponse)
async def person_form(request: Request):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Создание карточек людей закрыто для вашей роли")
    return _render(
        request,
        nav="people",
        title="Новый человек",
        subtitle="Владелец, директор, представитель или технический администратор",
        action="/people/new",
        groups=_person_groups(),
        back_url="/people",
        submit_label="Создать карточку",
    )


@router.post("/people/new", response_class=HTMLResponse)
async def person_create(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Создание карточек людей закрыто для вашей роли")

    form = await request.form()
    try:
        person = await people.create_person(
            session, _person_input(form), actor=actor_from(request)
        )
    except (ValidationError, people.PersonError) as exc:
        return _render(
            request,
            nav="people",
            title="Новый человек",
            action="/people/new",
            groups=_person_groups(),
            values=dict(form),
            back_url="/people",
            submit_label="Создать карточку",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse(f"/people/{person.id}", status_code=303)


@router.get("/people/{person_id}/roles/new", response_class=HTMLResponse)
async def role_form(
    request: Request, person_id: int, session: AsyncSession = Depends(get_session)
):
    """Назначение полномочий в компании (§9.3)."""
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Назначение ролей закрыто для вашей роли")

    company_options = await _options_from(
        session, Company, lambda c: f"{c.legal_name} ({c.country})"
    )
    return _render(
        request,
        nav="people",
        title="Полномочия в компании",
        subtitle="Именно на эту связь опирается критическая проверка §13.4",
        action=f"/people/{person_id}/roles/new",
        groups=[
            {
                "title": "Связь",
                "fields": [
                    {
                        "name": "company_id",
                        "label": "Компания",
                        "type": "select",
                        "required": True,
                        "options": company_options,
                    },
                    {
                        "name": "role",
                        "label": "Роль",
                        "type": "select",
                        "required": True,
                        "options": enum_options(CompanyRole, COMPANY_ROLES),
                    },
                    {"name": "valid_from", "label": "Действует с", "type": "date", "required": True},
                    {
                        "name": "valid_until",
                        "label": "Действует до",
                        "type": "date",
                        "hint": "Пусто — бессрочно",
                    },
                    {
                        "name": "authority_basis",
                        "label": "Основание полномочий",
                        "placeholder": "Устав, доверенность №…",
                    },
                    {
                        "name": "document_id",
                        "label": "Документ-основание (id)",
                        "type": "number",
                        "hint": "Без документа полномочия нельзя будет подтвердить",
                    },
                ],
            }
        ],
        back_url=f"/people/{person_id}",
        submit_label="Назначить",
    )


@router.post("/people/{person_id}/roles/new", response_class=HTMLResponse)
async def role_create(
    request: Request, person_id: int, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Назначение ролей закрыто для вашей роли")

    form = await request.form()
    try:
        await people.assign_role(
            session,
            people.RoleInput(
                person_id=person_id,
                company_id=_int(form, "company_id") or 0,
                role=_text(form, "role") or "",
                valid_from=_date(form, "valid_from") or date.today(),
                valid_until=_date(form, "valid_until"),
                authority_basis=_text(form, "authority_basis"),
                document_id=_int(form, "document_id"),
            ),
            actor=actor_from(request),
        )
    except (ValidationError, people.PersonError) as exc:
        company_options = await _options_from(
            session, Company, lambda c: f"{c.legal_name} ({c.country})"
        )
        return _render(
            request,
            nav="people",
            title="Полномочия в компании",
            action=f"/people/{person_id}/roles/new",
            groups=[
                {
                    "title": "Связь",
                    "fields": [
                        {
                            "name": "company_id",
                            "label": "Компания",
                            "type": "select",
                            "required": True,
                            "options": company_options,
                        },
                        {
                            "name": "role",
                            "label": "Роль",
                            "type": "select",
                            "required": True,
                            "options": enum_options(CompanyRole, COMPANY_ROLES),
                        },
                        {"name": "valid_from", "label": "Действует с", "type": "date"},
                        {"name": "valid_until", "label": "Действует до", "type": "date"},
                        {"name": "authority_basis", "label": "Основание полномочий"},
                        {"name": "document_id", "label": "Документ-основание (id)", "type": "number"},
                    ],
                }
            ],
            values=dict(form),
            back_url=f"/people/{person_id}",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse(f"/people/{person_id}", status_code=303)


# --------------------------------------------------------------------------- #
# Телефоны §10
# --------------------------------------------------------------------------- #


async def _phone_groups(session: AsyncSession) -> list[dict]:
    return [
        {
            "title": "Номер",
            "hint": "SMS-коды система не хранит — только факт подтверждения (§10.3)",
            "fields": [
                {
                    "name": "number",
                    "label": "Номер",
                    "required": True,
                    "placeholder": "+7 900 123-45-67",
                    "hint": "Пробелы и скобки можно — номер приводится к формату E.164",
                },
                {"name": "country", "label": "Страна", "required": True, "maxlength": 2},
                {
                    "name": "type",
                    "label": "Тип",
                    "type": "select",
                    "required": True,
                    "options": enum_options(PhoneType, PHONE_TYPES),
                },
                {"name": "carrier", "label": "Оператор"},
                {"name": "purpose", "label": "Назначение", "placeholder": "2FA для аккаунта"},
                {"name": "activated_at", "label": "Дата активации", "type": "date"},
            ],
        },
        {
            "title": "Законный владелец",
            "fields": [
                {
                    "name": "owner_kind",
                    "label": "Кому принадлежит",
                    "type": "select",
                    "options": enum_options(OwnerKind, OWNER_KINDS),
                },
                {
                    "name": "owner_company_id",
                    "label": "Компания",
                    "type": "select",
                    "options": await _options_from(session, Company, lambda c: c.legal_name),
                },
                {
                    "name": "owner_person_id",
                    "label": "Человек",
                    "type": "select",
                    "options": await _options_from(
                        session, Person, lambda p: f"{p.last_name} {p.first_name}"
                    ),
                },
                {"name": "note", "label": "Примечание", "type": "textarea"},
            ],
        },
    ]


@router.get("/phones/new", response_class=HTMLResponse)
async def phone_form(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Создание номеров закрыто для вашей роли")
    return _render(
        request,
        nav="phones",
        title="Новый номер",
        action="/phones/new",
        groups=await _phone_groups(session),
        back_url="/phones",
        submit_label="Добавить номер",
    )


@router.post("/phones/new", response_class=HTMLResponse)
async def phone_create(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Создание номеров закрыто для вашей роли")

    form = await request.form()
    try:
        await phones.create_phone(
            session,
            phones.PhoneInput(
                number=_text(form, "number") or "",
                country=_text(form, "country") or "",
                type=_text(form, "type") or "",
                carrier=_text(form, "carrier"),
                purpose=_text(form, "purpose"),
                owner_kind=_text(form, "owner_kind"),
                owner_person_id=_int(form, "owner_person_id"),
                owner_company_id=_int(form, "owner_company_id"),
                activated_at=_date(form, "activated_at"),
                note=_text(form, "note"),
            ),
            actor=actor_from(request),
        )
    except (ValidationError, phones.PhoneError) as exc:
        return _render(
            request,
            nav="phones",
            title="Новый номер",
            action="/phones/new",
            groups=await _phone_groups(session),
            values=dict(form),
            back_url="/phones",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse("/phones", status_code=303)


# --------------------------------------------------------------------------- #
# Платёжные методы §11
# --------------------------------------------------------------------------- #


async def _method_groups(session: AsyncSession) -> list[dict]:
    return [
        {
            "title": "Платёжный метод",
            "hint": "Система не хранит полный номер карты, CVV и PIN (§11.2). "
            "Попытка передать их отвергается с ошибкой.",
            "fields": [
                {
                    "name": "type",
                    "label": "Тип",
                    "type": "select",
                    "required": True,
                    "options": enum_options(PaymentMethodType, METHOD_TYPES),
                },
                {
                    "name": "holder_name",
                    "label": "Имя держателя",
                    "required": True,
                    "hint": "Как на карте — с ним сверяется checklist §13.4",
                },
                {
                    "name": "last4",
                    "label": "Последние 4 цифры",
                    "maxlength": 4,
                    "placeholder": "4242",
                },
                {"name": "card_network", "label": "Платёжная система", "placeholder": "Visa"},
                {"name": "bank", "label": "Банк"},
                {"name": "issuing_country", "label": "Страна выпуска", "maxlength": 2},
                {"name": "currency", "label": "Валюта", "maxlength": 3, "placeholder": "USD"},
                {"name": "added_at", "label": "Дата добавления", "type": "date"},
            ],
        },
        {
            "title": "Владелец",
            "hint": "Обязателен: §13.4 сверяет, принадлежит ли профиль заявителю",
            "fields": [
                {
                    "name": "owner_kind",
                    "label": "Кому принадлежит",
                    "type": "select",
                    "required": True,
                    "options": enum_options(OwnerKind, OWNER_KINDS),
                },
                {
                    "name": "owner_company_id",
                    "label": "Компания",
                    "type": "select",
                    "options": await _options_from(session, Company, lambda c: c.legal_name),
                },
                {
                    "name": "owner_person_id",
                    "label": "Человек",
                    "type": "select",
                    "options": await _options_from(
                        session, Person, lambda p: f"{p.last_name} {p.first_name}"
                    ),
                },
            ],
        },
        {
            "title": "Billing address",
            "fields": [
                {"name": "billing_address_country", "label": "Страна", "maxlength": 2},
                {"name": "billing_address_city", "label": "Город"},
                {"name": "billing_address_postal_code", "label": "Индекс"},
                {"name": "billing_address_street", "label": "Улица и дом"},
            ],
        },
    ]


@router.get("/payment-methods/new", response_class=HTMLResponse)
async def method_form(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Создание платёжных методов закрыто для вашей роли")
    return _render(
        request,
        nav="payment-methods",
        title="Новый платёжный метод",
        action="/payment-methods/new",
        groups=await _method_groups(session),
        back_url="/payment-methods",
        submit_label="Добавить",
    )


@router.post("/payment-methods/new", response_class=HTMLResponse)
async def method_create(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Создание платёжных методов закрыто для вашей роли")

    form = await request.form()
    try:
        await payments.create_method(
            session,
            payments.PaymentMethodInput(
                type=_text(form, "type") or "",
                holder_name=_text(form, "holder_name") or "",
                owner_kind=_text(form, "owner_kind") or "",
                card_network=_text(form, "card_network"),
                bank=_text(form, "bank"),
                issuing_country=_text(form, "issuing_country"),
                currency=_text(form, "currency"),
                owner_person_id=_int(form, "owner_person_id"),
                owner_company_id=_int(form, "owner_company_id"),
                last4=_text(form, "last4"),
                billing_address_country=_text(form, "billing_address_country"),
                billing_address_city=_text(form, "billing_address_city"),
                billing_address_postal_code=_text(form, "billing_address_postal_code"),
                billing_address_street=_text(form, "billing_address_street"),
                added_at=_date(form, "added_at"),
            ),
            raw_payload=dict(form),
            actor=actor_from(request),
        )
    except (ValidationError, payments.PaymentError) as exc:
        return _render(
            request,
            nav="payment-methods",
            title="Новый платёжный метод",
            action="/payment-methods/new",
            groups=await _method_groups(session),
            values=dict(form),
            back_url="/payment-methods",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse("/payment-methods", status_code=303)


# --------------------------------------------------------------------------- #
# Developer Accounts §12
# --------------------------------------------------------------------------- #


async def _account_groups(session: AsyncSession) -> list[dict]:
    return [
        {
            "title": "Аккаунт",
            "fields": [
                {"name": "email", "label": "Почта аккаунта", "type": "email", "required": True},
                {
                    "name": "platform",
                    "label": "Платформа",
                    "type": "select",
                    "options": enum_options(Platform, PLATFORMS),
                },
                {
                    "name": "account_type",
                    "label": "Тип аккаунта",
                    "type": "select",
                    "required": True,
                    "options": enum_options(AccountType, ACCOUNT_TYPES),
                    "hint": "Организации обязательно нужна компания",
                },
                {"name": "country", "label": "Страна", "required": True, "maxlength": 2},
                {"name": "language", "label": "Язык", "placeholder": "ru"},
                {"name": "external_account_id", "label": "ID в Play Console"},
            ],
        },
        {
            "title": "Кто стоит за аккаунтом",
            "fields": [
                {
                    "name": "company_id",
                    "label": "Компания",
                    "type": "select",
                    "options": await _options_from(session, Company, lambda c: c.legal_name),
                },
                {
                    "name": "representative_person_id",
                    "label": "Официальный представитель",
                    "type": "select",
                    "options": await _options_from(
                        session, Person, lambda p: f"{p.last_name} {p.first_name}"
                    ),
                    "hint": "Должен иметь назначенную роль в выбранной компании",
                },
                {
                    "name": "owner_person_id",
                    "label": "Владелец",
                    "type": "select",
                    "options": await _options_from(
                        session, Person, lambda p: f"{p.last_name} {p.first_name}"
                    ),
                },
            ],
        },
        {
            "title": "Привязки",
            "fields": [
                {
                    "name": "phone_id",
                    "label": "Телефон",
                    "type": "select",
                    "options": await _options_from(session, Phone, lambda p: p.number_e164),
                },
                {
                    "name": "payment_method_id",
                    "label": "Платёжный метод",
                    "type": "select",
                    "options": await _options_from(
                        session,
                        PaymentMethod,
                        lambda m: f"{m.holder_name} •••• {m.last4 or '????'}",
                    ),
                },
                {"name": "description", "label": "Описание", "type": "textarea"},
            ],
        },
    ]


@router.get("/developer-accounts/new", response_class=HTMLResponse)
async def account_form(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.developer_accounts_transition):
        return _forbidden(request, "Создание аккаунтов закрыто для вашей роли")
    return _render(
        request,
        nav="accounts",
        title="Новый Developer Account",
        subtitle="Карточка создаётся в статусе draft — дальше по этапам §12.5",
        action="/developer-accounts/new",
        groups=await _account_groups(session),
        back_url="/developer-accounts",
        submit_label="Создать аккаунт",
    )


@router.post("/developer-accounts/new", response_class=HTMLResponse)
async def account_create(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.developer_accounts_transition):
        return _forbidden(request, "Создание аккаунтов закрыто для вашей роли")

    form = await request.form()
    try:
        account = await accounts.create_account(
            session,
            accounts.AccountInput(
                email=_text(form, "email") or "",
                account_type=_text(form, "account_type") or "",
                country=_text(form, "country") or "",
                platform=_text(form, "platform"),
                company_id=_int(form, "company_id"),
                owner_person_id=_int(form, "owner_person_id"),
                representative_person_id=_int(form, "representative_person_id"),
                language=_text(form, "language"),
                phone_id=_int(form, "phone_id"),
                payment_method_id=_int(form, "payment_method_id"),
                external_account_id=_text(form, "external_account_id"),
                description=_text(form, "description"),
            ),
            actor=actor_from(request),
        )
    except (ValidationError, accounts.AccountError) as exc:
        return _render(
            request,
            nav="accounts",
            title="Новый Developer Account",
            action="/developer-accounts/new",
            groups=await _account_groups(session),
            values=dict(form),
            back_url="/developer-accounts",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse(f"/developer-accounts/{account.id}", status_code=303)


# --------------------------------------------------------------------------- #
# Верификации §13
# --------------------------------------------------------------------------- #


@router.get("/verification-cases/new", response_class=HTMLResponse)
async def verification_form(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.verifications_submit):
        return _forbidden(request, "Запуск верификации закрыт для вашей роли")
    return _render(
        request,
        nav="verification",
        title="Новая попытка верификации",
        subtitle="Каждая попытка — отдельный кейс со своим snapshot (§13.1)",
        action="/verification-cases/new",
        groups=[
            {
                "title": "Кейс",
                "fields": [
                    {
                        "name": "account_id",
                        "label": "Developer Account",
                        "type": "select",
                        "required": True,
                        "options": await _options_from(
                            session, DeveloperAccount, lambda a: f"{a.email} ({a.status.value})"
                        ),
                    },
                    {
                        "name": "verification_type",
                        "label": "Тип проверки",
                        "type": "select",
                        "required": True,
                        "options": enum_options(VerificationType, VERIFICATION_TYPES),
                    },
                    {
                        "name": "request_reason",
                        "label": "Причина запроса",
                        "type": "textarea",
                        "placeholder": "Что запросил Google",
                    },
                ],
            }
        ],
        back_url="/verification-cases",
        submit_label="Создать кейс",
    )


@router.post("/verification-cases/new", response_class=HTMLResponse)
async def verification_create(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.verifications_submit):
        return _forbidden(request, "Запуск верификации закрыт для вашей роли")

    form = await request.form()
    try:
        case = await verification.create_case(
            session,
            verification.CaseInput(
                account_id=_int(form, "account_id") or 0,
                verification_type=_text(form, "verification_type") or "",
                request_reason=_text(form, "request_reason"),
            ),
            actor=actor_from(request),
        )
    except (ValidationError, verification.VerificationError) as exc:
        return _render(
            request,
            nav="verification",
            title="Новая попытка верификации",
            action="/verification-cases/new",
            groups=[
                {
                    "title": "Кейс",
                    "fields": [
                        {
                            "name": "account_id",
                            "label": "Developer Account",
                            "type": "select",
                            "required": True,
                            "options": await _options_from(
                                session, DeveloperAccount, lambda a: a.email
                            ),
                        },
                        {
                            "name": "verification_type",
                            "label": "Тип проверки",
                            "type": "select",
                            "options": enum_options(VerificationType, VERIFICATION_TYPES),
                        },
                        {"name": "request_reason", "label": "Причина запроса", "type": "textarea"},
                    ],
                }
            ],
            values=dict(form),
            back_url="/verification-cases",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse(f"/verification-cases/{case.id}", status_code=303)


# --------------------------------------------------------------------------- #
# Приложения §14
# --------------------------------------------------------------------------- #


async def _application_groups(session: AsyncSession) -> list[dict]:
    return [
        {
            "title": "Приложение",
            "fields": [
                {"name": "internal_name", "label": "Внутреннее название", "required": True},
                {
                    "name": "store_title",
                    "label": "Название в магазине",
                    "maxlength": 30,
                    "hint": "Google Play принимает не более 30 символов",
                },
                {
                    "name": "package_name",
                    "label": "Package name",
                    "required": True,
                    "placeholder": "com.company.app",
                    "hint": "В Google Play занимается навсегда и не меняется",
                },
                {"name": "category", "label": "Категория"},
                {
                    "name": "target_audience",
                    "label": "Целевая аудитория",
                    "type": "select",
                    "options": enum_options(TargetAudience, AUDIENCES),
                },
                {"name": "content_rating", "label": "Контентный рейтинг"},
            ],
        },
        {
            "title": "Содержимое и данные",
            "hint": "Детская аудитория вместе с рекламой или сбором данных требует "
            "декларации Families Policy",
            "fields": [
                {"name": "has_ads", "label": "Есть реклама", "type": "checkbox"},
                {"name": "has_in_app_purchases", "label": "Есть покупки", "type": "checkbox"},
                {"name": "has_user_accounts", "label": "Есть аккаунты пользователей", "type": "checkbox"},
                {
                    "name": "collects_personal_data",
                    "label": "Собирает персональные данные",
                    "type": "checkbox",
                },
                {
                    "name": "privacy_policy_url",
                    "label": "Privacy Policy URL",
                    "hint": "Обязателен для публикации, только HTTPS",
                },
                {"name": "terms_url", "label": "Terms URL"},
            ],
        },
        {
            "title": "Связи",
            "fields": [
                {
                    "name": "developer_account_id",
                    "label": "Developer Account",
                    "type": "select",
                    "options": await _options_from(session, DeveloperAccount, lambda a: a.email),
                },
                {
                    "name": "company_id",
                    "label": "Компания-владелец",
                    "type": "select",
                    "options": await _options_from(session, Company, lambda c: c.legal_name),
                },
                {
                    "name": "project_id",
                    "label": "Проект сборки (id)",
                    "type": "number",
                    "hint": "Связь с существующим Flutter-проектом",
                },
            ],
        },
    ]


@router.get("/applications/new", response_class=HTMLResponse)
async def application_form(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.applications_build):
        return _forbidden(request, "Создание приложений закрыто для вашей роли")
    return _render(
        request,
        nav="applications",
        title="Новое приложение",
        action="/applications/new",
        groups=await _application_groups(session),
        back_url="/applications",
        submit_label="Создать приложение",
    )


@router.post("/applications/new", response_class=HTMLResponse)
async def application_create(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.applications_build):
        return _forbidden(request, "Создание приложений закрыто для вашей роли")

    form = await request.form()
    user = request.state.user
    try:
        application = await applications.create_application(
            session,
            applications.ApplicationInput(
                internal_name=_text(form, "internal_name") or "",
                package_name=_text(form, "package_name") or "",
                store_title=_text(form, "store_title"),
                project_id=_int(form, "project_id"),
                category=_text(form, "category"),
                target_audience=_text(form, "target_audience"),
                content_rating=_text(form, "content_rating"),
                has_ads=_bool(form, "has_ads"),
                has_in_app_purchases=_bool(form, "has_in_app_purchases"),
                has_user_accounts=_bool(form, "has_user_accounts"),
                collects_personal_data=_bool(form, "collects_personal_data"),
                privacy_policy_url=_text(form, "privacy_policy_url"),
                terms_url=_text(form, "terms_url"),
                developer_account_id=_int(form, "developer_account_id"),
                company_id=_int(form, "company_id"),
                responsible_developer_id=user.id if user else None,
            ),
            actor=actor_from(request),
        )
    except (ValidationError, applications.ApplicationError) as exc:
        return _render(
            request,
            nav="applications",
            title="Новое приложение",
            action="/applications/new",
            groups=await _application_groups(session),
            values=dict(form),
            back_url="/applications",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse(f"/applications/{application.id}", status_code=303)


@router.get("/applications/{application_id}/versions/new", response_class=HTMLResponse)
async def version_form(request: Request, application_id: int):
    if not _may(request, Permission.applications_build):
        return _forbidden(request, "Создание версий закрыто для вашей роли")
    return _render(
        request,
        nav="applications",
        title="Новая версия",
        subtitle="versionCode подставится автоматически от максимума существующих",
        action=f"/applications/{application_id}/versions/new",
        groups=[
            {
                "title": "Версия",
                "fields": [
                    {
                        "name": "version_name",
                        "label": "version_name",
                        "required": True,
                        "placeholder": "1.0.0",
                        "hint": "Виден пользователю в магазине",
                    },
                    {
                        "name": "version_code",
                        "label": "versionCode",
                        "type": "number",
                        "hint": "Пусто — следующий свободный",
                    },
                    {"name": "changelog", "label": "Что нового", "type": "textarea"},
                    {"name": "commit_hash", "label": "Commit hash"},
                    {"name": "flutter_version", "label": "Версия Flutter"},
                    {"name": "target_sdk", "label": "target SDK", "type": "number"},
                    {"name": "min_sdk", "label": "min SDK", "type": "number"},
                ],
            }
        ],
        back_url=f"/applications/{application_id}",
        submit_label="Создать версию",
    )


@router.post("/applications/{application_id}/versions/new", response_class=HTMLResponse)
async def version_create(
    request: Request, application_id: int, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.applications_build):
        return _forbidden(request, "Создание версий закрыто для вашей роли")

    application = await applications.get_application(session, application_id)
    if application is None:
        return templates.TemplateResponse(
            request, "error.html", {"code": 404, "message": "Приложение не найдено"},
            status_code=404,
        )

    form = await request.form()
    try:
        await applications.add_version(
            session,
            application,
            applications.VersionInput(
                version_name=_text(form, "version_name") or "",
                version_code=_int(form, "version_code"),
                changelog=_text(form, "changelog"),
                commit_hash=_text(form, "commit_hash"),
                flutter_version=_text(form, "flutter_version"),
                target_sdk=_int(form, "target_sdk"),
                min_sdk=_int(form, "min_sdk"),
            ),
            actor=actor_from(request),
        )
    except (ValidationError, applications.ApplicationError) as exc:
        return _render(
            request,
            nav="applications",
            title="Новая версия",
            action=f"/applications/{application_id}/versions/new",
            groups=[
                {
                    "title": "Версия",
                    "fields": [
                        {"name": "version_name", "label": "version_name", "required": True},
                        {"name": "version_code", "label": "versionCode", "type": "number"},
                        {"name": "changelog", "label": "Что нового", "type": "textarea"},
                        {"name": "commit_hash", "label": "Commit hash"},
                        {"name": "flutter_version", "label": "Версия Flutter"},
                        {"name": "target_sdk", "label": "target SDK", "type": "number"},
                        {"name": "min_sdk", "label": "min SDK", "type": "number"},
                    ],
                }
            ],
            values=dict(form),
            back_url=f"/applications/{application_id}",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse(f"/applications/{application_id}", status_code=303)


# --------------------------------------------------------------------------- #
# Публикации §17
# --------------------------------------------------------------------------- #


async def _publishing_groups(session: AsyncSession) -> list[dict]:
    return [
        {
            "title": "Что и куда публикуем",
            "fields": [
                {
                    "name": "application_id",
                    "label": "Приложение",
                    "type": "select",
                    "required": True,
                    "options": await _options_from(
                        session, Application, lambda a: f"{a.internal_name} ({a.package_name})"
                    ),
                },
                {
                    "name": "application_version_id",
                    "label": "Версия",
                    "type": "select",
                    "required": True,
                    "options": await _options_from(
                        session,
                        ApplicationVersion,
                        lambda v: f"{v.version_name}+{v.version_code}",
                    ),
                },
                {
                    "name": "developer_account_id",
                    "label": "Developer Account",
                    "type": "select",
                    "required": True,
                    "options": await _options_from(session, DeveloperAccount, lambda a: a.email),
                },
                {
                    "name": "track",
                    "label": "Track",
                    "type": "select",
                    "required": True,
                    "options": enum_options(Track, TRACKS),
                },
            ],
        },
        {
            "title": "Параметры выката",
            "fields": [
                {
                    "name": "staged_rollout_percent",
                    "label": "Процент выката",
                    "type": "number",
                    "hint": "От 1 до 100. Пусто — полный выкат",
                },
                {"name": "console_url", "label": "Ссылка на Play Console"},
                {"name": "comment", "label": "Комментарий", "type": "textarea"},
            ],
        },
    ]


@router.get("/publishing-cases/new", response_class=HTMLResponse)
async def publishing_form(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.publishing_submit):
        return _forbidden(request, "Создание публикаций закрыто для вашей роли")
    return _render(
        request,
        nav="publishing",
        title="Новая публикация",
        subtitle="Отправка конкретной версии в конкретный аккаунт на определённый track",
        action="/publishing-cases/new",
        groups=await _publishing_groups(session),
        back_url="/publishing-cases",
        submit_label="Создать публикацию",
    )


@router.post("/publishing-cases/new", response_class=HTMLResponse)
async def publishing_create(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.publishing_submit):
        return _forbidden(request, "Создание публикаций закрыто для вашей роли")

    form = await request.form()
    user = request.state.user
    try:
        await publishing.create_case(
            session,
            publishing.CaseInput(
                application_id=_int(form, "application_id") or 0,
                application_version_id=_int(form, "application_version_id") or 0,
                developer_account_id=_int(form, "developer_account_id") or 0,
                track=_text(form, "track") or "",
                staged_rollout_percent=_int(form, "staged_rollout_percent"),
                responsible_id=user.id if user else None,
                console_url=_text(form, "console_url"),
                comment=_text(form, "comment"),
            ),
            actor=actor_from(request),
        )
    except (ValidationError, publishing.PublishingError) as exc:
        return _render(
            request,
            nav="publishing",
            title="Новая публикация",
            action="/publishing-cases/new",
            groups=await _publishing_groups(session),
            values=dict(form),
            back_url="/publishing-cases",
            error=str(exc),
            error_field=getattr(exc, "field", None),
            status_code=400,
        )
    return RedirectResponse("/publishing-cases", status_code=303)


# --------------------------------------------------------------------------- #
# Расходы §20
# --------------------------------------------------------------------------- #


async def _expense_groups(session: AsyncSession) -> list[dict]:
    return [
        {
            "title": "Расход",
            "fields": [
                {
                    "name": "amount",
                    "label": "Сумма",
                    "required": True,
                    "placeholder": "25.00",
                    "hint": "В основных единицах: 25.00, а не 2500",
                },
                {
                    "name": "currency",
                    "label": "Валюта",
                    "required": True,
                    "maxlength": 3,
                    "placeholder": "USD",
                },
                {"name": "spent_on", "label": "Дата", "type": "date", "required": True},
                {
                    "name": "category",
                    "label": "Категория",
                    "type": "select",
                    "required": True,
                    "options": [
                        Option(value, label) for value, label in EXPENSE_CATEGORIES.items()
                    ],
                },
                {"name": "vendor", "label": "Поставщик"},
                {"name": "note", "label": "Примечание", "type": "textarea"},
            ],
        },
        {
            "title": "К чему относится",
            "hint": "Хотя бы одна связь нужна, иначе расход не попадёт ни в один разрез §21.4",
            "fields": [
                {
                    "name": "company_id",
                    "label": "Компания",
                    "type": "select",
                    "options": await _options_from(session, Company, lambda c: c.legal_name),
                },
                {
                    "name": "developer_account_id",
                    "label": "Developer Account",
                    "type": "select",
                    "options": await _options_from(session, DeveloperAccount, lambda a: a.email),
                },
                {
                    "name": "application_id",
                    "label": "Приложение",
                    "type": "select",
                    "options": await _options_from(session, Application, lambda a: a.internal_name),
                },
            ],
        },
    ]


@router.get("/expenses/new", response_class=HTMLResponse)
async def expense_form(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Учёт расходов закрыт для вашей роли")
    return _render(
        request,
        nav="expenses",
        title="Новый расход",
        action="/expenses/new",
        groups=await _expense_groups(session),
        back_url="/expenses",
        submit_label="Записать расход",
    )


@router.post("/expenses/new", response_class=HTMLResponse)
async def expense_create(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Учёт расходов закрыт для вашей роли")

    form = await request.form()
    amount_minor = _money_to_minor(form, "amount")
    error: str | None = None
    error_field: str | None = None

    if amount_minor is None or amount_minor <= 0:
        error, error_field = "Сумма должна быть положительным числом", "amount"
    elif _text(form, "category") not in EXPENSE_CATEGORIES:
        error, error_field = "Выберите категорию из списка", "category"
    else:
        try:
            currency = validation.normalize_currency(_text(form, "currency")) or ""
        except ValidationError as exc:
            error, error_field = str(exc), "currency"

    if error is None:
        session.add(
            Expense(
                amount_minor=amount_minor,
                currency=currency,
                spent_on=_date(form, "spent_on") or date.today(),
                category=_text(form, "category") or "other",
                company_id=_int(form, "company_id"),
                developer_account_id=_int(form, "developer_account_id"),
                application_id=_int(form, "application_id"),
                vendor=_text(form, "vendor"),
                note=_text(form, "note"),
                created_by_id=request.state.user.id if request.state.user else None,
            )
        )
        await session.flush()
        return RedirectResponse("/expenses", status_code=303)

    return _render(
        request,
        nav="expenses",
        title="Новый расход",
        action="/expenses/new",
        groups=await _expense_groups(session),
        values=dict(form),
        back_url="/expenses",
        error=error,
        error_field=error_field,
        status_code=400,
    )


# --------------------------------------------------------------------------- #
# Документы §19
# --------------------------------------------------------------------------- #


def _document_groups() -> list[dict]:
    return [
        {
            "title": "Файл",
            "hint": "PDF, изображения и документы Office до 25 МБ. Тип определяется по "
            "содержимому, а не по расширению.",
            "fields": [
                {
                    "name": "file",
                    "label": "Документ",
                    "type": "file",
                    "required": True,
                    "accept": ".pdf,.png,.jpg,.jpeg,.webp,.tiff,.docx,.xlsx",
                },
                {
                    "name": "type",
                    "label": "Тип документа",
                    "type": "select",
                    "required": True,
                    "options": enum_options(DocumentType, DOCUMENT_TYPES),
                },
                {"name": "title", "label": "Название"},
            ],
        },
        {
            "title": "Реквизиты",
            "fields": [
                {"name": "issuing_country", "label": "Страна выдачи", "maxlength": 2},
                {
                    "name": "number_masked",
                    "label": "Номер (маскированный)",
                    "placeholder": "…4567",
                    "hint": "Полный номер документа система не хранит (§9.4)",
                },
                {
                    "name": "name_in_document",
                    "label": "Имя или название в документе",
                    "hint": "С ним сверяется checklist §13.4",
                },
                {"name": "issued_at", "label": "Дата выдачи", "type": "date"},
                {"name": "expires_at", "label": "Действует до", "type": "date"},
            ],
        },
        {
            "title": "К чему привязать",
            "fields": [
                {
                    "name": "entity_type",
                    "label": "Тип объекта",
                    "type": "select",
                    "options": [
                        Option("company", "Компания"),
                        Option("person", "Человек"),
                        Option("developer_account", "Developer Account"),
                        Option("verification_case", "Верификация"),
                        Option("payment", "Платёж"),
                        Option("publishing_case", "Публикация"),
                    ],
                },
                {"name": "entity_id", "label": "Идентификатор объекта", "type": "number"},
            ],
        },
    ]


@router.get("/documents/new", response_class=HTMLResponse)
async def document_form(
    request: Request, entity_type: str | None = None, entity_id: int | None = None
):
    """Форма загрузки. Привязка предзаполняется, когда переход был из
    карточки: человек уже выбрал объект, и просить выбрать снова — лишний шаг."""
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Загрузка документов закрыта для вашей роли")

    values = {}
    back_url = "/companies"
    if entity_type and entity_id:
        values = {"entity_type": entity_type, "entity_id": str(entity_id)}
        back_url = {
            "company": f"/companies/{entity_id}",
            "person": f"/people/{entity_id}",
        }.get(entity_type, "/companies")

    return _render(
        request,
        nav="companies",
        title="Загрузка документа",
        subtitle="Файл шифруется на диске, замена создаёт новую версию (§19)",
        action="/documents/new",
        groups=_document_groups(),
        values=values,
        back_url=back_url,
        submit_label="Загрузить",
        has_files=True,
    )


@router.post("/documents/new", response_class=HTMLResponse)
async def document_create(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.registry_edit):
        return _forbidden(request, "Загрузка документов закрыта для вашей роли")

    form = await request.form()
    upload = form.get("file")
    if upload is None or not getattr(upload, "filename", ""):
        return _render(
            request,
            nav="companies",
            title="Загрузка документа",
            action="/documents/new",
            groups=_document_groups(),
            values=dict(form),
            back_url="/companies",
            has_files=True,
            error="Выберите файл",
            error_field="file",
            status_code=400,
        )

    content = await upload.read(storage.MAX_DOCUMENT_BYTES + 1)
    links = []
    if _text(form, "entity_type") and _int(form, "entity_id"):
        links.append(
            documents.LinkInput(
                entity_type=_text(form, "entity_type"), entity_id=_int(form, "entity_id")
            )
        )

    try:
        document = await documents.upload(
            session,
            documents.DocumentInput(
                type=_text(form, "type") or "other",
                title=_text(form, "title"),
                issuing_country=_text(form, "issuing_country"),
                number_masked=_text(form, "number_masked"),
                name_in_document=_text(form, "name_in_document"),
                issued_at=_date(form, "issued_at"),
                expires_at=_date(form, "expires_at"),
            ),
            content=content,
            filename=upload.filename,
            declared_mime=upload.content_type,
            links=links,
            actor=actor_from(request),
        )
    except (ValidationError, storage.RejectedFile, documents.DocumentError) as exc:
        return _render(
            request,
            nav="companies",
            title="Загрузка документа",
            action="/documents/new",
            groups=_document_groups(),
            values=dict(form),
            back_url="/companies",
            has_files=True,
            error=str(exc),
            error_field=getattr(exc, "field", "file"),
            status_code=400,
        )

    # Возврат туда, к чему привязали: человек загружал документ не ради
    # документа, а ради карточки
    if links and links[0].entity_type == "company":
        return RedirectResponse(f"/companies/{links[0].entity_id}", status_code=303)
    if links and links[0].entity_type == "person":
        return RedirectResponse(f"/people/{links[0].entity_id}", status_code=303)
    return RedirectResponse(f"/documents/{document.id}", status_code=303)
