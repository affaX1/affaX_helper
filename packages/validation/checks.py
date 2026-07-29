"""Автоматические проверки данных компании и представителя (ТЗ §8.5).

Это ещё не checklist верификации §13.4 — тот появится на этапе Э3 и будет
блокировать отправку. Здесь проверки информационные: они показывают проблему
в карточке, пока её дёшево исправить, а не в момент отправки документов в
Google.

Общий у них с §13.4 только формат результата, чтобы движок Э3 переиспользовал
эти проверки, а не написал их заново со своими формулировками.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import date

from packages.db.models import (
    CheckStatus,
    Company,
    CompanyStatus,
    Document,
    DocumentStatus,
    EntityType,
    Person,
    PersonCompanyRole,
)


class Level(str, enum.Enum):
    critical = "critical"
    warning = "warning"
    info = "info"


class Outcome(str, enum.Enum):
    """Итог набора проверок (§13.4)."""

    ready = "READY"
    warning = "WARNING"
    blocked = "BLOCKED"


@dataclass(frozen=True)
class CheckResult:
    code: str
    level: Level
    passed: bool
    message: str
    field: str | None = None

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "level": self.level.value,
            "passed": self.passed,
            "message": self.message,
            "field": self.field,
        }


@dataclass
class CheckReport:
    results: list[CheckResult] = field(default_factory=list)

    @property
    def failed(self) -> list[CheckResult]:
        return [r for r in self.results if not r.passed]

    @property
    def outcome(self) -> Outcome:
        failed = self.failed
        if any(r.level is Level.critical for r in failed):
            return Outcome.blocked
        if any(r.level is Level.warning for r in failed):
            return Outcome.warning
        return Outcome.ready

    def as_dict(self) -> dict:
        return {
            "outcome": self.outcome.value,
            "results": [r.as_dict() for r in self.results],
        }


def _ok(code: str, level: Level, message: str, field_name: str | None = None) -> CheckResult:
    return CheckResult(code, level, True, message, field_name)


def _fail(code: str, level: Level, message: str, field_name: str | None = None) -> CheckResult:
    return CheckResult(code, level, False, message, field_name)


def check_company(
    company: Company,
    *,
    documents: list[Document] | None = None,
    duplicates: list[Company] | None = None,
    today: date | None = None,
) -> CheckReport:
    """Проверки §8.5.

    `documents` и `duplicates` передаются готовыми, а не читаются из базы:
    функция должна быть вызываема и из формы, и из фонового пересчёта, и из
    теста без базы вовсе.
    """
    today = today or date.today()
    documents = documents or []
    results: list[CheckResult] = []

    # --- юридическое название совпадает во всех документах ------------------ #
    named = [d for d in documents if d.name_in_document]
    mismatched = [d for d in named if _differs(d.name_in_document, company.legal_name)]
    if not named:
        results.append(
            _ok("name_in_documents", Level.warning, "Документов с указанным названием нет")
        )
    elif mismatched:
        results.append(
            _fail(
                "name_in_documents",
                Level.critical,
                "Название в документах не совпадает с юридическим названием: "
                + ", ".join(sorted({d.name_in_document for d in mismatched})),
                "legal_name",
            )
        )
    else:
        results.append(
            _ok("name_in_documents", Level.critical, "Название совпадает во всех документах")
        )

    # --- страна документов совпадает со страной компании -------------------- #
    foreign = {
        d.issuing_country
        for d in documents
        if d.issuing_country and d.issuing_country != company.country
    }
    results.append(
        _fail(
            "documents_country",
            Level.warning,
            "Документы выданы в другой стране: " + ", ".join(sorted(foreign)),
            "country",
        )
        if foreign
        else _ok("documents_country", Level.warning, "Страна документов совпадает со страной компании")
    )

    # --- документы не просрочены -------------------------------------------- #
    expired = [d for d in documents if d.expires_at and d.expires_at < today]
    results.append(
        _fail(
            "documents_valid",
            Level.critical,
            f"Просрочены документы: {len(expired)}",
        )
        if expired
        else _ok("documents_valid", Level.critical, "Просроченных документов нет")
    )

    rejected = [d for d in documents if d.status is DocumentStatus.rejected]
    results.append(
        _fail("documents_accepted", Level.critical, f"Отклонены при проверке: {len(rejected)}")
        if rejected
        else _ok("documents_accepted", Level.critical, "Отклонённых документов нет")
    )

    # --- адрес не конфликтует с другими полями ------------------------------ #
    conflicting = {a.country for a in company.addresses if a.country != company.country}
    results.append(
        _fail(
            "address_country",
            Level.critical,
            "Страна адреса не совпадает со страной компании: " + ", ".join(sorted(conflicting)),
            "addresses",
        )
        if conflicting
        else _ok("address_country", Level.critical, "Адрес не конфликтует со страной компании")
    )

    registered = [a for a in company.addresses if a.kind.value == "registered"]
    results.append(
        _ok("registered_address", Level.critical, "Юридический адрес указан")
        if registered
        else _fail(
            "registered_address", Level.critical, "Не указан юридический адрес", "addresses"
        )
    )

    # --- компания не создана повторно --------------------------------------- #
    others = [c for c in (duplicates or []) if c.id != company.id]
    results.append(
        _fail(
            "no_duplicate",
            Level.critical,
            "Похожая компания уже заведена: "
            + ", ".join(f"#{c.id} {c.legal_name}" for c in others[:5]),
            "legal_name",
        )
        if others
        else _ok("no_duplicate", Level.critical, "Дубликатов не найдено")
    )

    # --- D-U-N-S ------------------------------------------------------------- #
    # Требуется не всем: индивидуальному предпринимателю Google его не
    # запрашивает, и «отсутствует D-U-N-S» у него — не проблема, а норма
    if company.entity_type is EntityType.sole_proprietor:
        results.append(_ok("duns", Level.info, "D-U-N-S не требуется для этой формы"))
    elif company.duns:
        confirmed = any(
            d.type.value == "duns_confirmation" and d.status is DocumentStatus.verified
            for d in documents
        )
        results.append(
            _ok("duns", Level.warning, "D-U-N-S подтверждён документом")
            if confirmed
            else _fail(
                "duns", Level.warning, "D-U-N-S указан, но не подтверждён документом", "duns"
            )
        )
    else:
        results.append(_fail("duns", Level.warning, "D-U-N-S не указан", "duns"))

    return CheckReport(results)


def check_representative(
    person: Person,
    role: PersonCompanyRole | None,
    *,
    documents: list[Document] | None = None,
    today: date | None = None,
) -> CheckReport:
    """Проверки представителя: §13.4 «представитель имеет подтверждённые
    полномочия» и §39 «есть согласие на обработку персональных данных»."""
    today = today or date.today()
    documents = documents or []
    results: list[CheckResult] = []

    if role is None:
        results.append(
            _fail("authority", Level.critical, "Представитель не связан с компанией", "role")
        )
    else:
        if role.check_status is not CheckStatus.confirmed:
            results.append(
                _fail("authority", Level.critical, "Полномочия не подтверждены", "role")
            )
        elif role.valid_until and role.valid_until < today:
            results.append(
                _fail(
                    "authority",
                    Level.critical,
                    f"Полномочия истекли {role.valid_until:%d.%m.%Y}",
                    "role",
                )
            )
        elif role.valid_from > today:
            results.append(
                _fail(
                    "authority",
                    Level.critical,
                    f"Полномочия начинаются только {role.valid_from:%d.%m.%Y}",
                    "role",
                )
            )
        else:
            results.append(_ok("authority", Level.critical, "Полномочия действуют"))

        results.append(
            _ok("authority_document", Level.warning, "Есть подтверждающий документ")
            if role.document_id
            else _fail(
                "authority_document",
                Level.warning,
                "Полномочия не подкреплены документом",
                "role",
            )
        )

    # Согласие: обязательно, когда основание обработки — именно согласие.
    # При основании «договор» отдельное согласие не требуется, и требовать его
    # значило бы блокировать законную обработку
    if person.legal_basis.value == "consent":
        if person.consent_status.value == "granted":
            results.append(_ok("consent", Level.critical, "Согласие получено"))
        elif person.consent_status.value == "withdrawn":
            results.append(
                _fail(
                    "consent",
                    Level.critical,
                    "Согласие отозвано — данные нельзя использовать в новых верификациях",
                    "consent_status",
                )
            )
        else:
            results.append(
                _fail("consent", Level.critical, "Согласие не получено", "consent_status")
            )
    else:
        results.append(
            _ok("consent", Level.info, f"Основание обработки: {person.legal_basis.value}")
        )

    expired = [d for d in documents if d.expires_at and d.expires_at < today]
    results.append(
        _fail("identity_documents", Level.critical, f"Просрочены документы: {len(expired)}")
        if expired
        else _ok("identity_documents", Level.critical, "Просроченных документов нет")
    )

    return CheckReport(results)


def _differs(left: str | None, right: str | None) -> bool:
    """Сравнение названий с поправкой на оформление.

    Регистр, лишние пробелы и кавычки различаются в документах постоянно и
    расхождением не являются. Форма собственности («ООО», «LLC») намеренно
    НЕ отбрасывается: «Ромашка ООО» и «Ромашка АО» — разные юридические лица.
    """
    if left is None or right is None:
        return False
    return _canonical(left) != _canonical(right)


def _canonical(value: str) -> str:
    cleaned = value.casefold().replace("«", '"').replace("»", '"').replace("'", '"')
    return " ".join(cleaned.replace('"', " ").split())


def company_is_usable(company: Company) -> bool:
    """Можно ли использовать компанию в новых операциях.

    Приостановленная и закрытая компания остаётся в системе — на неё
    ссылаются прошлые аккаунты и публикации, — но новые действия с ней
    запрещены (§17.5 «компания активна»).
    """
    return company.status in {
        CompanyStatus.verified_internally,
        CompanyStatus.active,
    }
