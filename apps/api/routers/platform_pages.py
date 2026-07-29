"""Страницы платформы: реестр, аккаунты, верификации, публикации, аналитика.

Страницы читают те же сервисы, что и API, — не ходят в базу сами и не
дублируют бизнес-правила. Иначе интерфейс и API однажды разошлись бы в том,
что считать дубликатом компании или разрешённым переходом статуса.

Список и карточка собираются из двух общих шаблонов: состав колонок и полей
описан здесь данными. Семь почти одинаковых шаблонов означали бы, что правка
пагинации делается семь раз и в одном месте забывается.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api import analytics as analytics_service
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
from packages.db.models import (
    AccountStatus,
    ApplicationStatus,
    AuditEvent,
    CompanyStatus,
    LinkedEntity,
    PhoneStatus,
    PublishingStatus,
    VerificationStatus,
)
from packages.db.session import get_session
from packages.security import Permission, allows

router = APIRouter(include_in_schema=False)

PAGE_SIZE = 25


def _forbidden(request: Request, message: str) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "error.html", {"code": 403, "message": message}, status_code=403
    )


def _may(request: Request, permission: Permission) -> bool:
    user = getattr(request.state, "user", None)
    return bool(user) and allows(user.role, permission)


def _page(items: list, total: int, offset: int) -> dict:
    return {
        "total": total,
        "limit": PAGE_SIZE,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }


def _suffix(**params) -> str:
    parts = [f"&{k}={v}" for k, v in params.items() if v]
    return "".join(parts)


# --------------------------------------------------------------------------- #
# Dashboard §7
# --------------------------------------------------------------------------- #


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.analytics_view):
        return _forbidden(request, "Доступ к аналитике закрыт для вашей роли")

    data = await analytics_service.dashboard(session)
    counts = data["counts"]

    groups = [
        {
            "title": "Компании и аккаунты",
            "metrics": [
                {"label": "Компаний", "value": counts["companies"]},
                {"label": "Developer Accounts", "value": counts["developer_accounts"]},
                {"label": "В подготовке", "value": counts["accounts_in_preparation"]},
                {"label": "На верификации", "value": counts["accounts_in_verification"]},
                {"label": "Верифицированы", "value": counts["accounts_verified"]},
                {
                    "label": "Нужны исправления",
                    "value": counts["accounts_need_correction"],
                    "accent": "warning" if counts["accounts_need_correction"] else None,
                },
                {
                    "label": "Приостановлены",
                    "value": counts["accounts_suspended"],
                    "accent": "danger" if counts["accounts_suspended"] else None,
                },
                {"label": "Закрыты", "value": counts["accounts_closed"]},
            ],
        },
        {
            "title": "Приложения и сборки",
            "metrics": [
                {"label": "В разработке", "value": counts["applications_in_development"]},
                {"label": "Сборок идёт", "value": counts["builds_active"]},
                {"label": "Успешных сборок", "value": counts["builds_succeeded"]},
                {
                    "label": "Неуспешных",
                    "value": counts["builds_failed"],
                    "accent": "warning" if counts["builds_failed"] else None,
                },
            ],
        },
        {
            "title": "Публикации и расходы",
            "metrics": [
                {"label": "На review", "value": counts["publishing_in_review"]},
                {"label": "Опубликовано", "value": counts["applications_published"]},
                {
                    "label": "Отклонено",
                    "value": counts["publishing_rejected"],
                    "accent": "danger" if counts["publishing_rejected"] else None,
                },
                {
                    "label": "Расходы за месяц",
                    "value": f"{counts['expenses_current_period_minor'] / 100:,.2f}".replace(
                        ",", " "
                    ),
                },
            ],
        },
    ]

    return templates.TemplateResponse(
        request,
        "dashboard_platform.html",
        {
            "nav": "dashboard",
            "metric_groups": groups,
            "attention": data["attention"],
            "recent_events": data["recent_events"],
        },
    )


# --------------------------------------------------------------------------- #
# Реестр §8–§11
# --------------------------------------------------------------------------- #


@router.get("/companies", response_class=HTMLResponse)
async def companies_page(
    request: Request,
    query: str | None = None,
    status: str | None = None,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
):
    if not _may(request, Permission.registry_view):
        return _forbidden(request, "Раздел «Компании» закрыт для вашей роли")

    rows, total = await companies.list_companies(
        session,
        query=query,
        status=CompanyStatus(status) if status else None,
        limit=PAGE_SIZE,
        offset=offset,
    )
    items = [companies.as_dict(c, with_addresses=False) for c in rows]

    return templates.TemplateResponse(
        request,
        "registry_list.html",
        {
            "nav": "companies",
            "title": "Компании",
            "create_url": "/companies/new",
            "subtitle": "Юридические лица, которым принадлежат Developer Accounts",
            "search_placeholder": "Название, регистрационный номер, D-U-N-S",
            "query": query,
            "query_suffix": _suffix(query=query, status=status),
            "filters": [
                {
                    "name": "status",
                    "label": "Все статусы",
                    "value": status,
                    "options": [s.value for s in CompanyStatus],
                }
            ],
            "columns": [
                {"key": "legal_name", "label": "Юридическое название"},
                {"key": "country", "label": "Страна"},
                {"key": "registration_number", "label": "Рег. номер"},
                {"key": "entity_type", "label": "Форма"},
                {"key": "status", "label": "Статус", "kind": "status"},
            ],
            "items": items,
            "page": _page(items, total, offset),
            "detail_url": "/companies",
            "empty_message": "Компаний пока нет. С компании начинается вся цепочка учёта.",
        },
    )


@router.get("/companies/{company_id}", response_class=HTMLResponse)
async def company_page(
    request: Request, company_id: int, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.registry_view):
        return _forbidden(request, "Раздел «Компании» закрыт для вашей роли")

    company = await companies.get_company(session, company_id)
    if company is None:
        return templates.TemplateResponse(
            request, "error.html", {"code": 404, "message": "Компания не найдена"},
            status_code=404,
        )

    report = await companies.run_checks(session, company)
    linked_documents = await documents.list_for_entity(
        session, LinkedEntity.company, company_id
    )

    return templates.TemplateResponse(
        request,
        "entity_detail.html",
        {
            "nav": "companies",
            "title": company.legal_name,
            "subtitle": f"{company.country} · {company.registration_number}",
            "status": company.status.value,
            "back_url": "/companies",
            "csrf_token": request.cookies.get(CSRF_COOKIE, ""),
            "actions": [
                {"label": "Изменить", "url": f"/companies/{company.id}/edit", "method": "get"},
                {
                    "label": "Загрузить документ",
                    "url": f"/documents/new?entity_type=company&entity_id={company.id}",
                    "method": "get",
                },
            ]
            if _may(request, Permission.registry_edit)
            else [],
            "fields": [
                {"label": "Торговое название", "value": company.trading_name},
                {"label": "Форма", "value": company.entity_type.value},
                {"label": "Налоговый номер", "value": company.tax_number},
                {"label": "D-U-N-S", "value": company.duns},
                {"label": "Сайт", "value": company.website},
                {"label": "Корпоративная почта", "value": company.corporate_email},
                {"label": "Описание", "value": company.description},
            ],
            "sections": [
                {
                    "title": "Адреса",
                    "columns": [
                        {"key": "kind", "label": "Тип"},
                        {"key": "country", "label": "Страна"},
                        {"key": "city", "label": "Город"},
                        {"key": "street", "label": "Улица"},
                    ],
                    "rows": [
                        {
                            "kind": a.kind.value,
                            "country": a.country,
                            "city": a.city,
                            "street": a.street,
                        }
                        for a in company.addresses
                    ],
                    "empty": "Адреса не указаны — без юридического адреса проверки §8.5 не пройдут.",
                },
                {
                    "title": f"Автоматические проверки — {report.outcome.value}",
                    "columns": [
                        {"key": "level", "label": "Уровень"},
                        {"key": "status", "label": "Итог", "kind": "status"},
                        {"key": "message", "label": "Проверка"},
                    ],
                    "rows": [
                        {
                            "level": r.level.value,
                            "status": "passed" if r.passed else "failed",
                            "message": r.message,
                        }
                        for r in report.results
                    ],
                },
                {
                    "title": "Документы",
                    "columns": [
                        {"key": "type", "label": "Тип"},
                        {"key": "expires_at", "label": "Действует до"},
                        {"key": "status", "label": "Статус", "kind": "status"},
                    ],
                    "rows": [
                        {
                            "type": d.type.value,
                            "expires_at": d.expires_at.isoformat() if d.expires_at else None,
                            "status": d.status.value,
                        }
                        for d in linked_documents
                    ],
                    "empty": "Документы не приложены.",
                },
            ],
        },
    )


@router.get("/people", response_class=HTMLResponse)
async def people_page(
    request: Request,
    query: str | None = None,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
):
    if not _may(request, Permission.registry_view):
        return _forbidden(request, "Раздел «Люди» закрыт для вашей роли")

    rows, total = await people.list_people(
        session, query=query, limit=PAGE_SIZE, offset=offset
    )
    items = [
        {
            "id": p.id,
            "full_name": f"{p.last_name} {p.first_name}",
            "email": p.email,
            "legal_basis": p.legal_basis.value,
            "consent_status": p.consent_status.value,
            "status": p.status.value,
        }
        for p in rows
    ]

    return templates.TemplateResponse(
        request,
        "registry_list.html",
        {
            "nav": "people",
            "title": "Люди",
            "create_url": "/people/new",
            "subtitle": "Владельцы, директора и официальные представители",
            "search_placeholder": "Фамилия, имя, почта",
            "query": query,
            "query_suffix": _suffix(query=query),
            "filters": [],
            "columns": [
                {"key": "full_name", "label": "Имя"},
                {"key": "email", "label": "Почта"},
                {"key": "legal_basis", "label": "Основание обработки"},
                {"key": "consent_status", "label": "Согласие", "kind": "status"},
                {"key": "status", "label": "Статус", "kind": "status"},
            ],
            "items": items,
            "page": _page(items, total, offset),
            "detail_url": "/people",
            "empty_message": "Людей пока нет.",
        },
    )


@router.get("/people/{person_id}", response_class=HTMLResponse)
async def person_page(
    request: Request, person_id: int, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.registry_view):
        return _forbidden(request, "Раздел «Люди» закрыт для вашей роли")

    person = await people.get_person(session, person_id)
    if person is None:
        return templates.TemplateResponse(
            request, "error.html", {"code": 404, "message": "Человек не найден"}, status_code=404
        )

    payload = people.as_dict(person)
    linked = await documents.list_for_entity(session, LinkedEntity.person, person_id)

    return templates.TemplateResponse(
        request,
        "entity_detail.html",
        {
            "nav": "people",
            "title": f"{person.last_name} {person.first_name}",
            "subtitle": person.position or "Физическое лицо",
            "status": person.status.value,
            "back_url": "/people",
            "csrf_token": request.cookies.get(CSRF_COOKIE, ""),
            "actions": [
                {
                    "label": "Назначить полномочия",
                    "url": f"/people/{person.id}/roles/new",
                    "method": "get",
                },
                {
                    "label": "Загрузить документ",
                    "url": f"/documents/new?entity_type=person&entity_id={person.id}",
                    "method": "get",
                },
            ]
            if _may(request, Permission.registry_edit)
            else [],
            "fields": [
                {"label": "Основание обработки", "value": payload["legal_basis"]},
                {"label": "Согласие", "value": payload["consent_status"], "kind": "status"},
                {"label": "Почта", "value": person.email},
                {"label": "Telegram", "value": person.telegram},
                {"label": "Гражданство", "value": person.citizenship},
                {"label": "Страна проживания", "value": person.residence_country},
            ],
            "sections": [
                {
                    "title": "Полномочия в компаниях",
                    "columns": [
                        {"key": "company_id", "label": "Компания"},
                        {"key": "role", "label": "Роль"},
                        {"key": "valid_from", "label": "С"},
                        {"key": "valid_until", "label": "До"},
                        {"key": "check_status", "label": "Проверка", "kind": "status"},
                    ],
                    "rows": payload["roles"],
                    "empty": "Полномочий не назначено — без них верификация организации "
                    "не пройдёт.",
                },
                {
                    "title": "Документы",
                    "columns": [
                        {"key": "type", "label": "Тип"},
                        {"key": "expires_at", "label": "Действует до"},
                        {"key": "status", "label": "Статус", "kind": "status"},
                    ],
                    "rows": [
                        {
                            "type": d.type.value,
                            "expires_at": d.expires_at.isoformat() if d.expires_at else None,
                            "status": d.status.value,
                        }
                        for d in linked
                    ],
                    "empty": "Документы не приложены.",
                },
            ],
        },
    )


@router.get("/phones", response_class=HTMLResponse)
async def phones_page(
    request: Request,
    query: str | None = None,
    status: str | None = None,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
):
    if not _may(request, Permission.registry_view):
        return _forbidden(request, "Раздел «Телефоны» закрыт для вашей роли")

    rows, total = await phones.list_phones(
        session,
        query=query,
        status=PhoneStatus(status) if status else None,
        limit=PAGE_SIZE,
        offset=offset,
    )
    items = [phones.as_dict(p, with_history=False) for p in rows]

    return templates.TemplateResponse(
        request,
        "registry_list.html",
        {
            "nav": "phones",
            "title": "Телефоны",
            "create_url": "/phones/new",
            "subtitle": "Номера, привязанные к аккаунтам и представителям",
            "search_placeholder": "Номер, оператор, назначение",
            "query": query,
            "query_suffix": _suffix(query=query, status=status),
            "filters": [
                {
                    "name": "status",
                    "label": "Все статусы",
                    "value": status,
                    "options": [s.value for s in PhoneStatus],
                }
            ],
            "columns": [
                {"key": "number_e164", "label": "Номер"},
                {"key": "country", "label": "Страна"},
                {"key": "type", "label": "Тип"},
                {"key": "owner_kind", "label": "Владелец"},
                {"key": "status", "label": "Статус", "kind": "status"},
            ],
            "items": items,
            "page": _page(items, total, offset),
            "empty_message": "Номеров пока нет.",
        },
    )


@router.get("/payment-methods", response_class=HTMLResponse)
async def payment_methods_page(
    request: Request, offset: int = 0, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.registry_view):
        return _forbidden(request, "Раздел «Платёжные методы» закрыт для вашей роли")

    rows, total = await payments.list_methods(session, limit=PAGE_SIZE, offset=offset)
    items = [payments.as_dict(m) for m in rows]

    return templates.TemplateResponse(
        request,
        "registry_list.html",
        {
            "nav": "payment-methods",
            "title": "Платёжные методы",
            "create_url": "/payment-methods/new",
            "subtitle": "Хранятся только последние четыре цифры и billing address (§11.2)",
            "query": None,
            "query_suffix": "",
            "filters": [],
            "columns": [
                {"key": "masked", "label": "Карта"},
                {"key": "holder_name", "label": "Держатель"},
                {"key": "bank", "label": "Банк"},
                {"key": "issuing_country", "label": "Страна"},
                {"key": "status", "label": "Статус", "kind": "status"},
            ],
            "items": items,
            "page": _page(items, total, offset),
            "empty_message": "Платёжных методов пока нет.",
        },
    )


# --------------------------------------------------------------------------- #
# Developer Accounts §12 и верификации §13
# --------------------------------------------------------------------------- #


@router.get("/developer-accounts", response_class=HTMLResponse)
async def accounts_page(
    request: Request,
    query: str | None = None,
    status: str | None = None,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
):
    if not _may(request, Permission.developer_accounts_view):
        return _forbidden(request, "Раздел «Developer Accounts» закрыт для вашей роли")

    rows, total = await accounts.list_accounts(
        session,
        query=query,
        status=AccountStatus(status) if status else None,
        limit=PAGE_SIZE,
        offset=offset,
    )
    items = [accounts.as_dict(a, with_details=False) for a in rows]

    return templates.TemplateResponse(
        request,
        "registry_list.html",
        {
            "nav": "accounts",
            "title": "Developer Accounts",
            "create_url": "/developer-accounts/new",
            "subtitle": "Учётные записи Google Play Console",
            "search_placeholder": "Почта или идентификатор в консоли",
            "query": query,
            "query_suffix": _suffix(query=query, status=status),
            "filters": [
                {
                    "name": "status",
                    "label": "Все статусы",
                    "value": status,
                    "options": [s.value for s in AccountStatus],
                }
            ],
            "columns": [
                {"key": "email", "label": "Почта"},
                {"key": "account_type", "label": "Тип"},
                {"key": "country", "label": "Страна"},
                {"key": "status", "label": "Статус", "kind": "status"},
            ],
            "items": items,
            "page": _page(items, total, offset),
            "detail_url": "/developer-accounts",
            "empty_message": "Аккаунтов пока нет.",
        },
    )


@router.get("/developer-accounts/{account_id}", response_class=HTMLResponse)
async def account_page(
    request: Request, account_id: int, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.developer_accounts_view):
        return _forbidden(request, "Раздел «Developer Accounts» закрыт для вашей роли")

    account = await accounts.get_account(session, account_id)
    if account is None:
        return templates.TemplateResponse(
            request, "error.html", {"code": 404, "message": "Аккаунт не найден"}, status_code=404
        )

    timeline = await accounts.timeline(session, account)
    payload = accounts.as_dict(account)
    can_move = _may(request, Permission.developer_accounts_transition)

    return templates.TemplateResponse(
        request,
        "entity_detail.html",
        {
            "nav": "accounts",
            "title": account.email,
            "subtitle": f"{account.platform.value} · {account.country}",
            "status": account.status.value,
            "back_url": "/developer-accounts",
            "csrf_token": request.cookies.get(CSRF_COOKIE, ""),
            "actions": [
                {
                    "label": f"Перевести в {target}",
                    "url": f"/developer-accounts/{account.id}/transitions-form",
                    "fields": {"status": target},
                    "style": "primary" if target != "closed" else "danger",
                    "confirm": (
                        f"Аккаунт перейдёт в статус «{target}». Переход попадёт в "
                        "историю и журнал."
                    ),
                }
                for target in payload["allowed_transitions"]
            ]
            if can_move
            else [],
            "fields": [
                {"label": "Тип аккаунта", "value": account.account_type.value},
                {"label": "Компания", "value": account.company_id},
                {"label": "Представитель", "value": account.representative_person_id},
                {"label": "Начало регистрации", "value": payload["registration_started_at"]},
                {"label": "Оплата", "value": payload["paid_at"]},
                {"label": "Активация", "value": payload["activated_at"]},
                {"label": "ID в консоли", "value": account.external_account_id},
            ],
            "sections": [
                {
                    "title": "Доступ и 2FA",
                    "columns": [
                        {"key": "field", "label": "Параметр"},
                        {"key": "value", "label": "Значение"},
                    ],
                    "rows": (
                        [
                            {"field": "Тип 2FA", "value": payload["access"]["two_factor_type"]},
                            {"field": "Состояние доступа", "value": payload["access"]["access_state"]},
                            {
                                "field": "Ссылка на секрет",
                                "value": "есть" if payload["access"]["has_secret_ref"] else "нет",
                            },
                        ]
                        if payload["access"]
                        else []
                    ),
                    "empty": "Метаданные доступа не заполнены. Секреты хранятся во внешнем vault.",
                },
                {
                    "title": "Рабочие окружения",
                    "columns": [
                        {"key": "device", "label": "Устройство"},
                        {"key": "operating_system", "label": "ОС"},
                        {"key": "browser", "label": "Браузер"},
                        {"key": "is_current", "label": "Текущее"},
                    ],
                    "rows": payload["environments"],
                    "empty": "Окружения не фиксировались.",
                },
            ],
            "timeline": timeline,
        },
    )


@router.get("/verification-cases", response_class=HTMLResponse)
async def verification_page(
    request: Request,
    status: str | None = None,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
):
    if not _may(request, Permission.developer_accounts_view):
        return _forbidden(request, "Раздел «Верификации» закрыт для вашей роли")

    rows, total = await verification.list_cases(
        session,
        status=VerificationStatus(status) if status else None,
        limit=PAGE_SIZE,
        offset=offset,
    )
    items = [
        {
            "id": c.id,
            "attempt": f"#{c.attempt_number}",
            "account_id": c.account_id,
            "verification_type": c.verification_type.value,
            "status": c.status.value,
            "outcome": c.outcome.value,
            "rejection_reason": c.rejection_reason.value if c.rejection_reason else None,
        }
        for c in rows
    ]

    return templates.TemplateResponse(
        request,
        "registry_list.html",
        {
            "nav": "verification",
            "title": "Верификации",
            "create_url": "/verification-cases/new",
            "subtitle": "Каждая попытка прохождения проверки Google — отдельный кейс",
            "query": None,
            "query_suffix": _suffix(status=status),
            "filters": [
                {
                    "name": "status",
                    "label": "Все статусы",
                    "value": status,
                    "options": [s.value for s in VerificationStatus],
                }
            ],
            "columns": [
                {"key": "attempt", "label": "Попытка"},
                {"key": "account_id", "label": "Аккаунт"},
                {"key": "verification_type", "label": "Тип"},
                {"key": "status", "label": "Статус", "kind": "status"},
                {"key": "outcome", "label": "Итог", "kind": "status"},
                {"key": "rejection_reason", "label": "Причина отказа"},
            ],
            "items": items,
            "page": _page(items, total, offset),
            "detail_url": "/verification-cases",
            "empty_message": "Попыток верификации пока не было.",
        },
    )


@router.get("/verification-cases/{case_id}", response_class=HTMLResponse)
async def verification_case_page(
    request: Request, case_id: int, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.developer_accounts_view):
        return _forbidden(request, "Раздел «Верификации» закрыт для вашей роли")

    case = await verification.get_case(session, case_id)
    if case is None:
        return templates.TemplateResponse(
            request, "error.html", {"code": 404, "message": "Кейс не найден"}, status_code=404
        )

    payload = verification.as_dict(case)
    return templates.TemplateResponse(
        request,
        "entity_detail.html",
        {
            "nav": "verification",
            "title": f"Верификация #{case.attempt_number}",
            "subtitle": f"Аккаунт #{case.account_id} · {case.verification_type.value}",
            "status": case.status.value,
            "back_url": "/verification-cases",
            "csrf_token": request.cookies.get(CSRF_COOKIE, ""),
            "fields": [
                {"label": "Итог", "value": payload["outcome"], "kind": "status"},
                {"label": "Причина отказа", "value": payload["rejection_reason"]},
                {"label": "Отправлено", "value": payload["submitted_at"]},
                {"label": "Ответ получен", "value": payload["responded_at"]},
                {"label": "Snapshot", "value": payload["snapshot_sha256"]},
                {"label": "Ответ Google", "value": case.google_response_text},
                {"label": "Внутренний анализ", "value": case.internal_analysis},
                {"label": "Следующее действие", "value": case.recommended_next_action},
            ],
            "sections": [
                {
                    "title": "Checklist §13.4",
                    "columns": [
                        {"key": "level", "label": "Уровень"},
                        {"key": "verdict", "label": "Итог", "kind": "status"},
                        {"key": "message", "label": "Проверка"},
                    ],
                    "rows": payload["checks"],
                    "empty": "Checklist ещё не выполнялся.",
                },
                {
                    "title": "Ожидают подтверждения человеком",
                    "columns": [{"key": "code", "label": "Проверка"}],
                    "rows": [{"code": c} for c in payload["pending_manual_checks"]],
                    "empty": "Все ручные подтверждения получены.",
                },
            ],
        },
    )


# --------------------------------------------------------------------------- #
# Приложения §14 и публикации §17
# --------------------------------------------------------------------------- #


@router.get("/applications", response_class=HTMLResponse)
async def applications_page(
    request: Request,
    query: str | None = None,
    status: str | None = None,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
):
    if not _may(request, Permission.applications_view):
        return _forbidden(request, "Раздел «Приложения» закрыт для вашей роли")

    rows, total = await applications.list_applications(
        session,
        query=query,
        status=ApplicationStatus(status) if status else None,
        limit=PAGE_SIZE,
        offset=offset,
    )
    items = [applications.as_dict(a, with_details=False) for a in rows]

    return templates.TemplateResponse(
        request,
        "registry_list.html",
        {
            "nav": "applications",
            "title": "Приложения",
            "create_url": "/applications/new",
            "subtitle": "Продукты: листинг, декларации, версии и публикации",
            "search_placeholder": "Название или package name",
            "query": query,
            "query_suffix": _suffix(query=query, status=status),
            "filters": [
                {
                    "name": "status",
                    "label": "Все статусы",
                    "value": status,
                    "options": [s.value for s in ApplicationStatus],
                }
            ],
            "columns": [
                {"key": "internal_name", "label": "Название"},
                {"key": "package_name", "label": "Package name"},
                {"key": "data_safety_status", "label": "Data Safety", "kind": "status"},
                {"key": "status", "label": "Статус", "kind": "status"},
            ],
            "items": items,
            "page": _page(items, total, offset),
            "detail_url": "/applications",
            "empty_message": "Приложений пока нет.",
        },
    )


@router.get("/applications/{application_id}", response_class=HTMLResponse)
async def application_page(
    request: Request, application_id: int, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.applications_view):
        return _forbidden(request, "Раздел «Приложения» закрыт для вашей роли")

    application = await applications.get_application(session, application_id)
    if application is None:
        return templates.TemplateResponse(
            request, "error.html", {"code": 404, "message": "Приложение не найдено"},
            status_code=404,
        )

    payload = applications.as_dict(application)
    return templates.TemplateResponse(
        request,
        "entity_detail.html",
        {
            "nav": "applications",
            "title": application.internal_name,
            "subtitle": application.package_name,
            "status": application.status.value,
            "back_url": "/applications",
            "csrf_token": request.cookies.get(CSRF_COOKIE, ""),
            "actions": [
                {
                    "label": "Добавить версию",
                    "url": f"/applications/{application.id}/versions/new",
                    "method": "get",
                }
            ]
            if _may(request, Permission.applications_build)
            else [],
            "fields": [
                {"label": "Store title", "value": application.store_title},
                {"label": "Категория", "value": application.category},
                {"label": "Аудитория", "value": payload["target_audience"]},
                {"label": "Privacy Policy", "value": application.privacy_policy_url},
                {"label": "Data Safety", "value": payload["data_safety_status"], "kind": "status"},
                {"label": "Реклама", "value": "да" if application.has_ads else "нет"},
                {
                    "label": "Сбор персональных данных",
                    "value": "да" if application.collects_personal_data else "нет",
                },
                {"label": "Проект сборки", "value": application.project_key},
            ],
            "sections": [
                {
                    "title": "Версии",
                    "columns": [
                        {"key": "version_name", "label": "Версия"},
                        {"key": "version_code", "label": "versionCode"},
                        {"key": "qa_status", "label": "QA", "kind": "status"},
                        {"key": "target_sdk", "label": "target SDK"},
                    ],
                    "rows": payload["versions"],
                    "empty": "Версий пока нет.",
                },
                {
                    "title": "Листинг",
                    "columns": [
                        {"key": "locale", "label": "Язык"},
                        {"key": "title", "label": "Название"},
                        {"key": "short_description", "label": "Краткое описание"},
                    ],
                    "rows": payload["localizations"],
                    "empty": "Листинг не заполнен ни на одном языке.",
                },
                {
                    "title": "Декларации §14.4",
                    "columns": [
                        {"key": "kind", "label": "Декларация"},
                        {"key": "state", "label": "Состояние", "kind": "status"},
                    ],
                    "rows": payload["declarations"],
                    "empty": "Декларации не заполнены.",
                },
            ],
        },
    )


@router.get("/publishing-cases", response_class=HTMLResponse)
async def publishing_page(
    request: Request,
    status: str | None = None,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
):
    if not _may(request, Permission.developer_accounts_view):
        return _forbidden(request, "Раздел «Публикации» закрыт для вашей роли")

    rows, total = await publishing.list_cases(
        session,
        status=PublishingStatus(status) if status else None,
        limit=PAGE_SIZE,
        offset=offset,
    )
    items = [publishing.as_dict(c) for c in rows]

    return templates.TemplateResponse(
        request,
        "registry_list.html",
        {
            "nav": "publishing",
            "title": "Публикации",
            "create_url": "/publishing-cases/new",
            "subtitle": "Отправки версий в Google Play",
            "query": None,
            "query_suffix": _suffix(status=status),
            "filters": [
                {
                    "name": "status",
                    "label": "Все статусы",
                    "value": status,
                    "options": [s.value for s in PublishingStatus],
                }
            ],
            "columns": [
                {"key": "id", "label": "Кейс"},
                {"key": "application_id", "label": "Приложение"},
                {"key": "track", "label": "Track"},
                {"key": "status", "label": "Статус", "kind": "status"},
                {"key": "outcome", "label": "Итог", "kind": "status"},
                {"key": "policy_category", "label": "Категория претензии"},
            ],
            "items": items,
            "page": _page(items, total, offset),
            "empty_message": "Публикаций пока не было.",
        },
    )


# --------------------------------------------------------------------------- #
# Учёт: расходы, аналитика, журнал
# --------------------------------------------------------------------------- #


@router.get("/expenses", response_class=HTMLResponse)
async def expenses_page(
    request: Request, offset: int = 0, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.analytics_view):
        return _forbidden(request, "Раздел «Расходы» закрыт для вашей роли")

    from sqlalchemy import func, select

    from packages.db.models import Expense

    total = await session.scalar(select(func.count(Expense.id))) or 0
    rows = await session.scalars(
        select(Expense).order_by(Expense.spent_on.desc()).limit(PAGE_SIZE).offset(offset)
    )
    items = [
        {
            "id": e.id,
            "spent_on": e.spent_on.isoformat(),
            "category": e.category,
            "amount": f"{e.amount_minor / 100:.2f} {e.currency}",
            "vendor": e.vendor,
            "application_id": e.application_id,
        }
        for e in rows
    ]

    return templates.TemplateResponse(
        request,
        "registry_list.html",
        {
            "nav": "expenses",
            "title": "Расходы",
            "create_url": "/expenses/new",
            "subtitle": "Затраты по компаниям, аккаунтам и приложениям",
            "query": None,
            "query_suffix": "",
            "filters": [],
            "columns": [
                {"key": "spent_on", "label": "Дата"},
                {"key": "category", "label": "Категория"},
                {"key": "amount", "label": "Сумма"},
                {"key": "vendor", "label": "Поставщик"},
                {"key": "application_id", "label": "Приложение"},
            ],
            "items": items,
            "page": _page(items, total, offset),
            "empty_message": "Расходов пока не зафиксировано.",
        },
    )


@router.get("/analytics", response_class=HTMLResponse)
async def analytics_page(request: Request, session: AsyncSession = Depends(get_session)):
    if not _may(request, Permission.analytics_view):
        return _forbidden(request, "Раздел «Аналитика» закрыт для вашей роли")

    verification_data = await analytics_service.verification_analytics(session)
    build_data = await analytics_service.build_analytics(session)
    publishing_data = await analytics_service.publishing_analytics(session)

    def rate(payload: dict) -> str:
        if payload["percent"] is None:
            return "нет данных"
        mark = " ⚠ малая выборка" if payload["small_sample"] else ""
        return f"{payload['percent']}% (n={payload['sample_size']}){mark}"

    groups = [
        {
            "title": "Верификация",
            "metrics": [
                {"label": "Попыток", "value": verification_data["attempts_total"]},
                {"label": "Одобрено", "value": rate(verification_data["approval_rate"])},
                {
                    "label": "С первой попытки",
                    "value": rate(verification_data["first_pass_approval_rate"]),
                },
                {
                    "label": "Среднее время, дней",
                    "value": verification_data["average_review_days"] or "—",
                },
            ],
        },
        {
            "title": "Сборки",
            "metrics": [
                {"label": "Всего", "value": build_data["builds_total"]},
                {"label": "Успешных", "value": rate(build_data["success_rate"])},
                {
                    "label": "Среднее время, с",
                    "value": build_data["average_duration_seconds"] or "—",
                },
                {"label": "Повторных", "value": build_data["retried_builds"]},
            ],
        },
        {
            "title": "Публикации",
            "metrics": [
                {"label": "Отправок", "value": publishing_data["submissions_total"]},
                {"label": "Одобрено", "value": rate(publishing_data["approval_rate"])},
                {
                    "label": "Среднее время review, дней",
                    "value": publishing_data["average_review_days"] or "—",
                },
                {"label": "Policy issues", "value": publishing_data["policy_issues"]},
            ],
        },
    ]

    return templates.TemplateResponse(
        request,
        "dashboard_platform.html",
        {
            "nav": "analytics",
            "metric_groups": groups,
            # §21.5: методологическое предупреждение показывается рядом с
            # цифрами, а не прячется в документации
            "attention": [
                {
                    "kind": "методология",
                    "severity": "info",
                    "message": verification_data["methodology_note"],
                }
            ],
            "recent_events": [],
        },
    )


@router.get("/audit-log", response_class=HTMLResponse)
async def audit_page(
    request: Request, offset: int = 0, session: AsyncSession = Depends(get_session)
):
    if not _may(request, Permission.audit_view):
        return _forbidden(request, "Журнал доступен super_admin, admin и auditor")

    from sqlalchemy import func, select

    total = await session.scalar(select(func.count(AuditEvent.id))) or 0
    rows = await session.scalars(
        select(AuditEvent)
        .order_by(AuditEvent.ts.desc(), AuditEvent.id.desc())
        .limit(PAGE_SIZE)
        .offset(offset)
    )
    items = [
        {
            "id": e.id,
            "ts": e.ts.isoformat()[:19].replace("T", " ") if e.ts else None,
            "event_type": e.event_type,
            "entity": f"{e.entity_type or ''} {e.entity_id or ''}".strip(),
            "actor_id": e.actor_id,
            "reason": e.reason,
        }
        for e in rows
    ]

    return templates.TemplateResponse(
        request,
        "registry_list.html",
        {
            "nav": "audit",
            "title": "Журнал действий",
            "subtitle": "Неизменяемая история: удалить событие нельзя (§28.2)",
            "query": None,
            "query_suffix": "",
            "filters": [],
            "columns": [
                {"key": "ts", "label": "Время (UTC)"},
                {"key": "event_type", "label": "Событие"},
                {"key": "entity", "label": "Объект"},
                {"key": "actor_id", "label": "Кто"},
                {"key": "reason", "label": "Основание"},
            ],
            "items": items,
            "page": _page(items, total, offset),
            "empty_message": "Событий пока нет.",
        },
    )


@router.post("/developer-accounts/{account_id}/transitions-form")
async def account_transition_form(
    request: Request, account_id: int, session: AsyncSession = Depends(get_session)
):
    """Смена статуса из карточки.

    Отдельный маршрут от API: форма отправляет `application/x-www-form-urlencoded`
    и проходит проверку CSRF, а редирект возвращает человека на страницу, а
    не отдаёт ему JSON.
    """
    from fastapi.responses import RedirectResponse

    from apps.api.context import actor_from
    from packages.statemachine import TransitionNotAllowed

    if not _may(request, Permission.developer_accounts_transition):
        return _forbidden(request, "Смена статуса закрыта для вашей роли")

    form = await request.form()
    account = await accounts.get_account(session, account_id)
    if account is None:
        return templates.TemplateResponse(
            request, "error.html", {"code": 404, "message": "Аккаунт не найден"}, status_code=404
        )

    try:
        await accounts.transition(
            session,
            account,
            AccountStatus(form.get("status")),
            reason=form.get("reason") or None,
            actor=actor_from(request),
        )
    except (TransitionNotAllowed, ValueError) as exc:
        return templates.TemplateResponse(
            request, "error.html", {"code": 409, "message": str(exc)}, status_code=409
        )

    return RedirectResponse(f"/developer-accounts/{account_id}", status_code=303)
