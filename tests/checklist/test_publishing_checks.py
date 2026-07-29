"""Pre-publish checklist §17.5.

§37.2: каждая Critical-проверка покрыта тестом, воспроизводящим блокировку.
Шестнадцать пунктов — шестнадцать пар «проходит / блокирует».
"""

from __future__ import annotations

import pytest

from packages.checklist import PUBLISHING_MANUAL_CHECKS, Outcome, PublishingSubject, Verdict
from packages.checklist import run_publishing_checks as run
from packages.db.models import (
    AccountStatus,
    AccountType,
    Application,
    ApplicationLocalization,
    ApplicationStoreAsset,
    ApplicationVersion,
    Artifact,
    ArtifactKind,
    CompanyStatus,
    DataSafetyStatus,
    DeclarationKind,
    DeclarationState,
    DeveloperAccount,
    Platform,
    QaStatus,
    SigningKey,
    SigningKeySource,
    SigningKeyStatus,
    StoreAssetKind,
    TargetAudience,
)

COMPLETE_DECLARATIONS = {
    DeclarationKind.app_access: DeclarationState.completed,
    DeclarationKind.ads: DeclarationState.completed,
    DeclarationKind.content_rating: DeclarationState.completed,
    DeclarationKind.target_audience: DeclarationState.completed,
    DeclarationKind.data_safety: DeclarationState.completed,
}


def application(**overrides) -> Application:
    values = {
        "id": 1,
        "internal_name": "Сказки",
        "package_name": "com.affax.tales",
        "privacy_policy_url": "https://example.com/privacy",
        "data_safety_status": DataSafetyStatus.completed,
        "target_audience": TargetAudience.adults,
        "has_ads": False,
        "collects_personal_data": False,
    }
    values.update(overrides)
    return Application(**values)


def version(**overrides) -> ApplicationVersion:
    values = {
        "id": 2,
        "application_id": 1,
        "version_name": "1.0.0",
        "version_code": 5,
        "qa_status": QaStatus.passed,
    }
    values.update(overrides)
    return ApplicationVersion(**values)


def account(**overrides) -> DeveloperAccount:
    values = {
        "id": 3,
        "email": "dev@example.com",
        "platform": Platform.google_play,
        "account_type": AccountType.organization,
        "country": "RU",
        "status": AccountStatus.publishing_enabled,
    }
    values.update(overrides)
    return DeveloperAccount(**values)


def artifact(**overrides) -> Artifact:
    values = {"id": 4, "kind": ArtifactKind.aab, "filename": "app.aab", "sha256": "a" * 64}
    values.update(overrides)
    return Artifact(**values)


def key(**overrides) -> SigningKey:
    values = {
        "id": 6,
        "package_name": "com.affax.tales",
        "alias": "upload",
        "source": SigningKeySource.generated,
        "status": SigningKeyStatus.active,
        "sha256_fingerprint": "AB:CD",
    }
    values.update(overrides)
    return SigningKey(**values)


def subject(**overrides) -> PublishingSubject:
    values = {
        "application": application(),
        "version": version(),
        "account": account(),
        "artifact": artifact(),
        "signing_key": key(),
        "previous_signing_key": None,
        "company_status": CompanyStatus.active,
        "representative_authority_valid": True,
        "used_version_codes": set(),
        "localizations": [
            ApplicationLocalization(
                locale="ru-RU",
                title="Сказки",
                short_description="Детские сказки",
                full_description="Много сказок",
            )
        ],
        "assets": [
            ApplicationStoreAsset(kind=StoreAssetKind.icon),
            ApplicationStoreAsset(kind=StoreAssetKind.phone_screenshot),
        ],
        "declarations": dict(COMPLETE_DECLARATIONS),
        "manual_confirmations": set(PUBLISHING_MANUAL_CHECKS),
    }
    values.update(overrides)
    return PublishingSubject(**values)


def result(report, code):
    return next(r for r in report.results if r.code == code)


def test_complete_subject_is_ready():
    report = run(subject())
    assert report.outcome is Outcome.ready, [r.message for r in report.failed]


def test_all_sixteen_checks_run():
    """§17.5 перечисляет шестнадцать пунктов."""
    assert len(run(subject()).results) == 16


@pytest.mark.parametrize(
    "status",
    [AccountStatus.verified, AccountStatus.suspended, AccountStatus.draft],
)
def test_account_not_ready_blocks(status):
    report = run(subject(account=account(status=status)))
    assert result(report, "account_publishing_enabled").blocks


def test_suspended_company_blocks():
    report = run(subject(company_status=CompanyStatus.suspended))
    assert result(report, "company_active").blocks


def test_expired_authority_blocks():
    report = run(subject(representative_authority_valid=False))
    assert result(report, "representative_authority_valid").blocks


def test_missing_artifact_blocks():
    report = run(subject(artifact=None))
    assert result(report, "aab_built").blocks


def test_apk_instead_of_aab_blocks():
    """Google Play принимает AAB — APK не пройдёт, и узнать об этом до
    загрузки дешевле."""
    report = run(subject(artifact=artifact(kind=ArtifactKind.apk)))
    assert result(report, "aab_built").blocks


def test_missing_hash_blocks():
    report = run(subject(artifact=artifact(sha256=None)))
    assert result(report, "artifact_hash_recorded").blocks


def test_different_signing_key_blocks():
    """Самая дорогая ошибка списка: обновление, подписанное другим ключом,
    Google Play не примет, а исправить после потери ключа невозможно."""
    previous = key(id=99, sha256_fingerprint="FF:EE")
    report = run(subject(previous_signing_key=previous))
    assert result(report, "signature_matches_previous").blocks


def test_same_fingerprint_passes():
    previous = key(id=99, sha256_fingerprint="AB:CD")
    report = run(subject(previous_signing_key=previous))
    assert result(report, "signature_matches_previous").passed


def test_first_publication_has_nothing_to_compare():
    report = run(subject(previous_signing_key=None))
    assert result(report, "signature_matches_previous").passed


def test_rotated_key_blocks():
    report = run(subject(signing_key=key(status=SigningKeyStatus.rotated)))
    assert result(report, "signature_matches_previous").blocks


def test_missing_signing_key_blocks():
    check = result(run(subject(signing_key=None)), "signature_matches_previous")
    assert check.verdict is Verdict.unknown
    assert check.blocks


def test_used_version_code_blocks():
    report = run(subject(used_version_codes={5}))
    assert result(report, "version_code_unique").blocks


def test_missing_privacy_policy_blocks():
    report = run(subject(application=application(privacy_policy_url=None)))
    assert result(report, "privacy_policy_available").blocks


def test_http_privacy_policy_blocks():
    report = run(subject(application=application(privacy_policy_url="http://example.com/p")))
    assert result(report, "privacy_policy_available").blocks


def test_incomplete_data_safety_blocks():
    report = run(subject(application=application(data_safety_status=DataSafetyStatus.draft)))
    assert result(report, "data_safety_completed").blocks


def test_missing_declaration_blocks():
    declarations = dict(COMPLETE_DECLARATIONS)
    del declarations[DeclarationKind.app_access]
    report = run(subject(declarations=declarations))
    assert result(report, "declarations_completed").blocks


def test_not_applicable_declaration_is_accepted():
    """«Не применимо» — валидное состояние, отличное от «не заполнено»."""
    declarations = dict(COMPLETE_DECLARATIONS)
    declarations[DeclarationKind.ads] = DeclarationState.not_applicable
    report = run(subject(declarations=declarations))
    assert result(report, "declarations_completed").passed


def test_missing_audience_blocks():
    report = run(subject(application=application(target_audience=None)))
    assert result(report, "audience_matches_content").blocks


def test_children_app_with_ads_requires_families_policy():
    """Детские приложения с рекламой — самая частая претензия по Families
    Policy, и проверить это по данным карточки можно."""
    app = application(target_audience=TargetAudience.children, has_ads=True)
    report = run(subject(application=app))
    assert result(report, "audience_matches_content").blocks


def test_children_app_with_families_declaration_passes():
    app = application(target_audience=TargetAudience.children, has_ads=True)
    declarations = dict(COMPLETE_DECLARATIONS)
    declarations[DeclarationKind.families_policy] = DeclarationState.completed
    report = run(subject(application=app, declarations=declarations))
    assert result(report, "audience_matches_content").passed


def test_empty_listing_blocks():
    report = run(subject(localizations=[]))
    assert result(report, "store_listing_filled").blocks


def test_missing_screenshots_block():
    report = run(subject(assets=[ApplicationStoreAsset(kind=StoreAssetKind.icon)]))
    assert result(report, "store_listing_filled").blocks


@pytest.mark.parametrize("code", PUBLISHING_MANUAL_CHECKS)
def test_manual_check_blocks_until_confirmed(code):
    report = run(subject(manual_confirmations=set()))
    check = result(report, code)
    assert check.verdict is Verdict.manual_required
    assert check.blocks


def test_failed_qa_blocks_regardless_of_confirmation():
    """Подтвердить «протестировано», когда QA отмечено проваленным, нельзя:
    подтверждение не должно перекрывать зафиксированный факт."""
    report = run(subject(version=version(qa_status=QaStatus.failed)))
    assert result(report, "tested_on_devices").blocks


def test_untested_version_blocks_bug_check():
    report = run(subject(version=version(qa_status=QaStatus.not_tested)))
    assert result(report, "no_open_critical_bugs").blocks


def test_outcome_is_blocked_when_any_critical_fails():
    report = run(subject(application=application(privacy_policy_url=None)))
    assert report.outcome is Outcome.blocked
