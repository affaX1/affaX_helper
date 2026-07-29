"""Pre-publish checklist (ТЗ §17.5).

Шестнадцать пунктов из списка. Механика та же, что у §13.4, и это не
случайность: обе точки — последний момент, когда ошибку ещё можно поймать
дёшево. После отправки в Google цена ошибки — отклонённая публикация, а при
повторении — пометка аккаунта как проблемного.

Четыре пункта из списка автоматически не проверяются: соответствие
скриншотов приложению, тестирование на требуемых устройствах, отсутствие
незакрытых критических QA-багов и план реакции на review. Они требуют
подтверждения человеком — по той же причине, что и в §13.4.
"""

from __future__ import annotations

from dataclasses import dataclass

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
    AccountStatus,
    Application,
    ApplicationVersion,
    Artifact,
    CompanyStatus,
    DataSafetyStatus,
    DeclarationKind,
    DeclarationState,
    DeveloperAccount,
    QaStatus,
    SigningKey,
    SigningKeyStatus,
    TargetAudience,
)

MANUAL_CHECKS = (
    "screenshots_match_app",
    "tested_on_devices",
    "no_open_critical_bugs",
    "review_response_plan",
)

REQUIRED_DECLARATIONS = (
    DeclarationKind.app_access,
    DeclarationKind.ads,
    DeclarationKind.content_rating,
    DeclarationKind.target_audience,
    DeclarationKind.data_safety,
)
"""Обязательны всегда. Остальные из §14.4 (news, health, finance, families)
применимы не ко всем приложениям, и требовать их от всех — значит приучить
оператора ставить «не применимо» не глядя."""


@dataclass
class PublishingSubject:
    application: Application
    version: ApplicationVersion
    account: DeveloperAccount
    artifact: Artifact | None = None
    signing_key: SigningKey | None = None
    previous_signing_key: SigningKey | None = None
    company_status: CompanyStatus | None = None
    representative_authority_valid: bool | None = None
    used_version_codes: set[int] | None = None
    localizations: list | None = None
    assets: list | None = None
    declarations: dict | None = None
    manual_confirmations: set[str] | None = None

    @property
    def confirmed(self) -> set[str]:
        return self.manual_confirmations or set()


def run(subject: PublishingSubject) -> CheckReport:
    """Выполнить все шестнадцать проверок §17.5."""
    checks = (
        _account_publishing_enabled,
        _company_active,
        _representative_authority,
        _build_succeeded,
        _artifact_hash_recorded,
        _signature_correct,
        _version_unique,
        _privacy_policy_available,
        _data_safety_completed,
        _app_access_declared,
        _audience_matches_content,
        _store_listing_filled,
        _screenshots_match_app,
        _tested_on_devices,
        _no_open_critical_bugs,
        _review_response_plan,
    )
    return CheckReport([check(subject) for check in checks])


def _account_publishing_enabled(s: PublishingSubject) -> CheckResult:
    code = "account_publishing_enabled"
    if s.account.status is AccountStatus.publishing_enabled:
        return ok(code, Level.critical, "Аккаунт допущен к публикации")
    return fail(
        code,
        Level.critical,
        f"Аккаунт в статусе {s.account.status.value}, а требуется publishing_enabled",
        "account",
    )


def _company_active(s: PublishingSubject) -> CheckResult:
    code = "company_active"
    if s.company_status is None:
        return ok(code, Level.info, "Аккаунт физического лица — компания не требуется")
    if s.company_status in {CompanyStatus.active, CompanyStatus.verified_internally}:
        return ok(code, Level.critical, "Компания активна")
    return fail(
        code, Level.critical, f"Компания в статусе {s.company_status.value}", "company"
    )


def _representative_authority(s: PublishingSubject) -> CheckResult:
    code = "representative_authority_valid"
    if s.representative_authority_valid is None:
        return ok(code, Level.info, "Представитель не требуется для этого аккаунта")
    if s.representative_authority_valid:
        return ok(code, Level.critical, "Полномочия представителя действуют")
    return fail(code, Level.critical, "Полномочия представителя истекли или не подтверждены")


def _build_succeeded(s: PublishingSubject) -> CheckResult:
    code = "aab_built"
    if s.artifact is None:
        return fail(code, Level.critical, "AAB не собран или не привязан к публикации", "artifact")
    if s.artifact.kind.value != "aab":
        return fail(
            code,
            Level.critical,
            f"Привязан артефакт типа {s.artifact.kind.value}, а Google Play принимает AAB",
            "artifact",
        )
    return ok(code, Level.critical, "AAB собран")


def _artifact_hash_recorded(s: PublishingSubject) -> CheckResult:
    code = "artifact_hash_recorded"
    if s.artifact is None or not s.artifact.sha256:
        return fail(
            code,
            Level.critical,
            "SHA-256 артефакта не зафиксирован — нечем доказать, какой файл отправлен",
            "artifact",
        )
    return ok(code, Level.critical, f"SHA-256 зафиксирован: {s.artifact.sha256[:12]}…")


def _signature_correct(s: PublishingSubject) -> CheckResult:
    """Подпись тем же ключом, что и предыдущая опубликованная версия.

    Самая дорогая ошибка во всём списке: Google Play не принимает обновление,
    подписанное другим ключом, и исправить это после потери исходного ключа
    невозможно вовсе.
    """
    code = "signature_matches_previous"
    if s.signing_key is None:
        return unknown(code, Level.critical, "Ключ подписи не указан", "signing_key")
    if s.signing_key.status is not SigningKeyStatus.active:
        return fail(
            code,
            Level.critical,
            f"Ключ в статусе {s.signing_key.status.value}",
            "signing_key",
        )

    if s.previous_signing_key is None:
        return ok(code, Level.critical, "Первая публикация — сравнивать не с чем")
    if s.previous_signing_key.id == s.signing_key.id:
        return ok(code, Level.critical, "Ключ совпадает с ключом предыдущей публикации")
    if (
        s.previous_signing_key.sha256_fingerprint
        and s.previous_signing_key.sha256_fingerprint == s.signing_key.sha256_fingerprint
    ):
        return ok(code, Level.critical, "Отпечаток совпадает с предыдущей публикацией")
    return fail(
        code,
        Level.critical,
        "AAB подписан другим ключом, чем предыдущая опубликованная версия — "
        "Google Play такое обновление не примет",
        "signing_key",
    )


def _version_unique(s: PublishingSubject) -> CheckResult:
    code = "version_code_unique"
    used = s.used_version_codes or set()
    if s.version.version_code in used:
        return fail(
            code,
            Level.critical,
            f"versionCode {s.version.version_code} уже использован в этом приложении",
            "version",
        )
    return ok(code, Level.critical, f"versionCode {s.version.version_code} свободен")


def _privacy_policy_available(s: PublishingSubject) -> CheckResult:
    code = "privacy_policy_available"
    if not s.application.privacy_policy_url:
        return fail(code, Level.critical, "Не указан адрес политики конфиденциальности",
                    "privacy_policy_url")
    if not s.application.privacy_policy_url.startswith("https://"):
        return fail(
            code,
            Level.critical,
            "Политика конфиденциальности должна быть доступна по HTTPS",
            "privacy_policy_url",
        )
    return ok(code, Level.critical, "Политика конфиденциальности указана")


def _data_safety_completed(s: PublishingSubject) -> CheckResult:
    code = "data_safety_completed"
    if s.application.data_safety_status is DataSafetyStatus.completed:
        return ok(code, Level.critical, "Data Safety заполнен")
    return fail(
        code,
        Level.critical,
        f"Data Safety в состоянии {s.application.data_safety_status.value}",
        "data_safety_status",
    )


def _app_access_declared(s: PublishingSubject) -> CheckResult:
    """App Access и остальные обязательные декларации §14.4."""
    code = "declarations_completed"
    declarations = s.declarations or {}
    missing = [
        kind.value
        for kind in REQUIRED_DECLARATIONS
        if declarations.get(kind) not in {DeclarationState.completed, DeclarationState.not_applicable}
    ]
    if missing:
        return fail(
            code,
            Level.critical,
            "Не заполнены декларации: " + ", ".join(missing),
            "declarations",
        )
    return ok(code, Level.critical, "Обязательные декларации заполнены")


def _audience_matches_content(s: PublishingSubject) -> CheckResult:
    """Целевая аудитория согласована с содержимым.

    Детские приложения с рекламой и покупками — самая частая причина
    претензий по Families Policy, и проверить это по данным карточки можно.
    """
    code = "audience_matches_content"
    audience = s.application.target_audience
    if audience is None:
        return fail(code, Level.critical, "Целевая аудитория не указана", "target_audience")

    if audience in {TargetAudience.children, TargetAudience.mixed}:
        problems = []
        if s.application.has_ads:
            problems.append("реклама")
        if s.application.collects_personal_data:
            problems.append("сбор персональных данных")
        if problems:
            declarations = s.declarations or {}
            if declarations.get(DeclarationKind.families_policy) is not DeclarationState.completed:
                return fail(
                    code,
                    Level.critical,
                    f"Аудитория «{audience.value}» и {', '.join(problems)} требуют "
                    "заполненной декларации Families Policy",
                    "target_audience",
                )
    return ok(code, Level.critical, "Аудитория согласована с содержимым")


def _store_listing_filled(s: PublishingSubject) -> CheckResult:
    code = "store_listing_filled"
    localizations = s.localizations or []
    if not localizations:
        return fail(code, Level.critical, "Store Listing не заполнен ни на одном языке",
                    "localizations")

    incomplete = [
        loc.locale
        for loc in localizations
        if not (loc.title and loc.short_description and loc.full_description)
    ]
    if incomplete:
        return fail(
            code,
            Level.critical,
            "Неполный листинг для языков: " + ", ".join(incomplete),
            "localizations",
        )

    assets = s.assets or []
    kinds = {a.kind.value for a in assets}
    missing_assets = {"icon", "phone_screenshot"} - kinds
    if missing_assets:
        return fail(
            code,
            Level.critical,
            "Не загружены обязательные материалы: " + ", ".join(sorted(missing_assets)),
            "assets",
        )
    return ok(code, Level.critical, "Store Listing заполнен")


def _manual_check(s: PublishingSubject, code: str, prompt: str) -> CheckResult:
    if code in s.confirmed:
        return ok(code, Level.critical, "Подтверждено ответственным")
    return manual(code, Level.critical, prompt)


def _screenshots_match_app(s: PublishingSubject) -> CheckResult:
    return _manual_check(
        s,
        "screenshots_match_app",
        "Подтвердите, что скриншоты соответствуют текущей версии приложения. "
        "Несовпадение — прямое нарушение правил о вводящих в заблуждение материалах.",
    )


def _tested_on_devices(s: PublishingSubject) -> CheckResult:
    if s.version.qa_status is QaStatus.failed:
        return fail(
            "tested_on_devices", Level.critical, "QA версии отмечено как проваленное", "version"
        )
    return _manual_check(
        s,
        "tested_on_devices",
        "Подтвердите, что версия протестирована на требуемых устройствах.",
    )


def _no_open_critical_bugs(s: PublishingSubject) -> CheckResult:
    if s.version.qa_status is QaStatus.not_tested:
        return fail(
            "no_open_critical_bugs",
            Level.critical,
            "Версия не проходила QA — незакрытые критические ошибки неизвестны",
            "version",
        )
    return _manual_check(
        s,
        "no_open_critical_bugs",
        "Подтвердите, что незакрытых критических ошибок нет.",
    )


def _review_response_plan(s: PublishingSubject) -> CheckResult:
    return _manual_check(
        s,
        "review_response_plan",
        "Подтвердите, что определён план реакции на возможный отказ review: "
        "кто отвечает и в какой срок.",
    )
