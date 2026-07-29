"""Checklist перед отправкой верификации (ТЗ §13.4).

Двенадцать проверок из таблицы §13.4, в том же порядке. Смысл модуля — не
формальное соответствие таблице, а §4.5: система обязана поймать несоответствие
до отправки, потому что после отправки цена ошибки — отказ Google, а иногда и
блокировка аккаунта, которую нечем отменить.

Две проверки из таблицы автоматически проверить невозможно: «все страницы
загружены» и «документ читаемый и не обрезан» требуют посмотреть на файл
глазами. Они возвращают `manual_required` и блокируют отправку, пока человек
не подтвердит их явно. Считать их пройденными автоматически было бы прямым
обманом: именно нечитаемый скан — одна из самых частых причин отказа §13.5.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from packages.checklist.core import (
    CheckReport,
    CheckResult,
    Level,
    fail,
    manual,
    ok,
    unknown,
)
from packages.db.models import (
    IDENTITY_DOCUMENT_TYPES,
    AccountType,
    CheckStatus,
    Company,
    ConsentStatus,
    Document,
    DocumentStatus,
    EntityType,
    OwnerKind,
    PaymentMethod,
    Person,
    PersonCompanyRole,
    Phone,
)
from packages.validation import comparison_key

MANUAL_CHECKS = ("documents_complete", "documents_readable")
"""Проверки, требующие подтверждения человеком. Вынесены в константу, чтобы
интерфейс знал, какие галочки показать, а сервис — какие подтверждения
принимать."""


@dataclass
class VerificationSubject:
    """Всё, что проверяется перед отправкой.

    Собирается вызывающим из базы и передаётся целиком: движок не ходит в
    базу сам, поэтому его можно вызвать из формы, из фонового пересчёта и из
    теста без базы вовсе.
    """

    account_type: AccountType
    account_country: str
    company: Company | None = None
    representative: Person | None = None
    representative_role: PersonCompanyRole | None = None
    phone: Phone | None = None
    payment_method: PaymentMethod | None = None
    documents: list[Document] | None = None
    manual_confirmations: set[str] | None = None
    """Коды проверок, подтверждённых человеком."""
    today: date | None = None

    @property
    def docs(self) -> list[Document]:
        return self.documents or []

    @property
    def confirmed(self) -> set[str]:
        return self.manual_confirmations or set()

    @property
    def now(self) -> date:
        return self.today or date.today()


def run(subject: VerificationSubject) -> CheckReport:
    """Выполнить все двенадцать проверок §13.4."""
    checks = (
        _profile_name_matches_document,
        _company_matches_registry,
        _representative_authority,
        _address_consistent,
        _documents_not_expired,
        _documents_complete,
        _documents_readable,
        _country_matches_registration,
        _payment_profile_belongs_to_applicant,
        _phone_belongs_to_applicant,
        _duns_confirmed,
        _consent_present,
    )
    return CheckReport([check(subject) for check in checks])


# --- 1. Имя профиля совпадает с документом ------------------------------------ #


def _profile_name_matches_document(s: VerificationSubject) -> CheckResult:
    code = "profile_name_matches_document"
    if s.representative is None:
        return unknown(code, Level.critical, "Представитель не указан", "representative")

    identity = [
        d for d in s.docs if d.type in IDENTITY_DOCUMENT_TYPES and d.name_in_document
    ]
    if not identity:
        return unknown(
            code, Level.critical, "Нет документа личности с указанным именем", "documents"
        )

    expected = comparison_key(f"{s.representative.first_name} {s.representative.last_name}")
    reversed_order = comparison_key(
        f"{s.representative.last_name} {s.representative.first_name}"
    )
    for document in identity:
        actual = comparison_key(document.name_in_document)
        # Порядок «имя фамилия» и «фамилия имя» различается по странам и
        # расхождением не является
        if expected in actual or reversed_order in actual or actual in expected:
            return ok(code, Level.critical, "Имя совпадает с документом личности")

    return fail(
        code,
        Level.critical,
        "Имя в профиле не совпадает с именем в документе: "
        + ", ".join(sorted({d.name_in_document for d in identity})),
        "representative",
    )


# --- 2. Компания совпадает с реестром ----------------------------------------- #


def _company_matches_registry(s: VerificationSubject) -> CheckResult:
    code = "company_matches_registry"
    if s.account_type is AccountType.individual:
        return ok(code, Level.info, "Аккаунт физического лица — компания не требуется")
    if s.company is None:
        return fail(code, Level.critical, "Компания не указана", "company")

    extracts = [
        d
        for d in s.docs
        if d.type.value in {"registry_extract", "certificate_of_incorporation"}
        and d.name_in_document
    ]
    if not extracts:
        return unknown(
            code, Level.critical, "Нет выписки из реестра для сверки названия", "documents"
        )

    expected = comparison_key(s.company.legal_name)
    mismatched = [d for d in extracts if comparison_key(d.name_in_document) != expected]
    if mismatched:
        return fail(
            code,
            Level.critical,
            "Название в реестре не совпадает с юридическим названием: "
            + ", ".join(sorted({d.name_in_document for d in mismatched})),
            "company.legal_name",
        )
    return ok(code, Level.critical, "Название совпадает с выпиской из реестра")


# --- 3. Представитель имеет подтверждённые полномочия -------------------------- #


def _representative_authority(s: VerificationSubject) -> CheckResult:
    code = "representative_authority"
    if s.account_type is AccountType.individual:
        return ok(code, Level.info, "Аккаунт физического лица — полномочия не требуются")
    if s.representative_role is None:
        return fail(code, Level.critical, "Представитель не связан с компанией", "representative")

    role = s.representative_role
    if role.check_status is not CheckStatus.confirmed:
        return fail(code, Level.critical, "Полномочия не подтверждены", "representative")
    if role.valid_until and role.valid_until < s.now:
        return fail(
            code,
            Level.critical,
            f"Полномочия истекли {role.valid_until:%d.%m.%Y}",
            "representative",
        )
    if role.valid_from > s.now:
        return fail(
            code,
            Level.critical,
            f"Полномочия вступают в силу только {role.valid_from:%d.%m.%Y}",
            "representative",
        )
    if role.document_id is None:
        return fail(
            code, Level.critical, "Полномочия не подкреплены документом", "representative"
        )
    return ok(code, Level.critical, "Полномочия подтверждены и действуют")


# --- 4. Адрес не конфликтует с документами ------------------------------------- #


def _address_consistent(s: VerificationSubject) -> CheckResult:
    code = "address_consistent"
    if s.company is None:
        return ok(code, Level.info, "Компания не указана — адрес компании не проверяется")

    addresses = list(s.company.addresses)
    if not addresses:
        return fail(code, Level.critical, "У компании не указан адрес", "company.addresses")

    conflicting = {a.country for a in addresses if a.country != s.company.country}
    if conflicting:
        return fail(
            code,
            Level.critical,
            "Страна адреса не совпадает со страной компании: " + ", ".join(sorted(conflicting)),
            "company.addresses",
        )

    proofs = [d for d in s.docs if d.type.value == "proof_of_address" and d.issuing_country]
    foreign = {d.issuing_country for d in proofs if d.issuing_country != s.company.country}
    if foreign:
        return fail(
            code,
            Level.critical,
            "Подтверждение адреса выдано в другой стране: " + ", ".join(sorted(foreign)),
            "documents",
        )
    return ok(code, Level.critical, "Адрес не конфликтует с документами")


# --- 5. Документы не просрочены ------------------------------------------------ #


def _documents_not_expired(s: VerificationSubject) -> CheckResult:
    code = "documents_not_expired"
    if not s.docs:
        return unknown(code, Level.critical, "Документы не приложены", "documents")

    expired = [d for d in s.docs if d.expires_at and d.expires_at < s.now]
    if expired:
        return fail(
            code,
            Level.critical,
            "Просрочены документы: "
            + ", ".join(f"{d.type.value} (до {d.expires_at:%d.%m.%Y})" for d in expired),
            "documents",
        )
    return ok(code, Level.critical, "Просроченных документов нет")


# --- 6, 7. Полнота и читаемость — только глазами -------------------------------- #


def _documents_complete(s: VerificationSubject) -> CheckResult:
    code = "documents_complete"
    if not s.docs:
        return fail(code, Level.critical, "Документы не приложены", "documents")
    if code in s.confirmed:
        return ok(code, Level.critical, "Полнота документов подтверждена оператором")
    return manual(
        code,
        Level.critical,
        "Подтвердите, что все страницы каждого документа загружены. "
        "Автоматически это не проверяется.",
        "documents",
    )


def _documents_readable(s: VerificationSubject) -> CheckResult:
    code = "documents_readable"
    if not s.docs:
        return fail(code, Level.critical, "Документы не приложены", "documents")
    if code in s.confirmed:
        return ok(code, Level.critical, "Читаемость документов подтверждена оператором")
    return manual(
        code,
        Level.critical,
        "Подтвердите, что документы читаемы и не обрезаны. Нечитаемый скан — "
        "одна из самых частых причин отказа.",
        "documents",
    )


# --- 8. Страна профиля соответствует основанию регистрации ---------------------- #


def _country_matches_registration(s: VerificationSubject) -> CheckResult:
    code = "country_matches_registration"
    if s.account_type is AccountType.organization:
        if s.company is None:
            return fail(code, Level.critical, "Компания не указана", "company")
        if s.company.country != s.account_country:
            return fail(
                code,
                Level.critical,
                f"Страна аккаунта {s.account_country} не совпадает со страной "
                f"компании {s.company.country}",
                "country",
            )
        return ok(code, Level.critical, "Страна аккаунта совпадает со страной компании")

    if s.representative is None:
        return unknown(code, Level.critical, "Владелец аккаунта не указан", "country")
    residence = s.representative.residence_country
    if residence and residence != s.account_country:
        return fail(
            code,
            Level.critical,
            f"Страна аккаунта {s.account_country} не совпадает со страной "
            f"проживания {residence}",
            "country",
        )
    return ok(code, Level.critical, "Страна аккаунта соответствует основанию регистрации")


# --- 9. Платёжный профиль принадлежит заявителю --------------------------------- #


def _payment_profile_belongs_to_applicant(s: VerificationSubject) -> CheckResult:
    code = "payment_profile_owner"
    if s.payment_method is None:
        return unknown(code, Level.critical, "Платёжный метод не привязан", "payment_method")

    method = s.payment_method
    if s.account_type is AccountType.organization:
        if method.owner_kind is not OwnerKind.company or (
            s.company and method.owner_company_id != s.company.id
        ):
            return fail(
                code,
                Level.critical,
                "Платёжный профиль не принадлежит компании-заявителю",
                "payment_method",
            )
    else:
        if method.owner_kind is not OwnerKind.person or (
            s.representative and method.owner_person_id != s.representative.id
        ):
            return fail(
                code,
                Level.critical,
                "Платёжный профиль не принадлежит заявителю",
                "payment_method",
            )

    # Имя держателя сверяется отдельно: у карты может быть правильный
    # владелец в нашей базе и чужое имя на самой карте
    expected_holder = (
        comparison_key(s.company.legal_name)
        if s.account_type is AccountType.organization and s.company
        else comparison_key(f"{s.representative.first_name} {s.representative.last_name}")
        if s.representative
        else None
    )
    if expected_holder and method.holder_name:
        holder = comparison_key(method.holder_name)
        if expected_holder not in holder and holder not in expected_holder:
            return fail(
                code,
                Level.critical,
                f"Имя держателя «{method.holder_name}» не совпадает с заявителем",
                "payment_method",
            )
    return ok(code, Level.critical, "Платёжный профиль принадлежит заявителю")


# --- 10. Телефон принадлежит заявителю ------------------------------------------ #


def _phone_belongs_to_applicant(s: VerificationSubject) -> CheckResult:
    code = "phone_owner"
    if s.phone is None:
        return unknown(code, Level.warning, "Телефон не привязан", "phone")

    # §13.4 помечает эту проверку «Warning/Critical». Критично, когда телефон
    # принадлежит постороннему: это прямой признак того, что аккаунт ведут не
    # те, кем он представлен. Просто «владелец не указан» — предупреждение
    if s.phone.owner_kind is None:
        return fail(code, Level.warning, "У номера не указан законный владелец", "phone")

    if s.account_type is AccountType.organization and s.company:
        if s.phone.owner_kind is OwnerKind.company and s.phone.owner_company_id == s.company.id:
            return ok(code, Level.critical, "Телефон принадлежит компании-заявителю")
    if s.representative and s.phone.owner_kind is OwnerKind.person:
        if s.phone.owner_person_id == s.representative.id:
            return ok(code, Level.critical, "Телефон принадлежит заявителю")

    return fail(
        code,
        Level.critical,
        "Телефон принадлежит другому лицу — для Google это признак "
        "несамостоятельного ведения аккаунта",
        "phone",
    )


# --- 11. D-U-N-S подтверждён ---------------------------------------------------- #


def _duns_confirmed(s: VerificationSubject) -> CheckResult:
    code = "duns_confirmed"
    if s.account_type is AccountType.individual:
        return ok(code, Level.info, "Аккаунт физического лица — D-U-N-S не требуется")
    if s.company is None:
        return fail(code, Level.critical, "Компания не указана", "company")
    if s.company.entity_type is EntityType.sole_proprietor:
        return ok(code, Level.info, "Для этой формы D-U-N-S не требуется")

    if not s.company.duns:
        return fail(
            code,
            Level.critical,
            "Организации требуется D-U-N-S, но он не указан",
            "company.duns",
        )
    confirmed = any(
        d.type.value == "duns_confirmation" and d.status is DocumentStatus.verified
        for d in s.docs
    )
    if not confirmed:
        return fail(
            code,
            Level.critical,
            "D-U-N-S указан, но не подтверждён проверенным документом",
            "company.duns",
        )
    return ok(code, Level.critical, "D-U-N-S подтверждён")


# --- 12. Согласие на обработку персональных данных ------------------------------ #


def _consent_present(s: VerificationSubject) -> CheckResult:
    code = "consent_present"
    if s.representative is None:
        return fail(code, Level.critical, "Представитель не указан", "representative")

    person = s.representative
    if person.consent_status is ConsentStatus.withdrawn:
        return fail(
            code,
            Level.critical,
            "Согласие отозвано — данные нельзя использовать в новой верификации (§39.2)",
            "representative",
        )
    if person.legal_basis.value == "consent" and person.consent_status is not ConsentStatus.granted:
        return fail(code, Level.critical, "Согласие не получено", "representative")
    return ok(
        code, Level.critical, f"Основание обработки данных: {person.legal_basis.value}"
    )
