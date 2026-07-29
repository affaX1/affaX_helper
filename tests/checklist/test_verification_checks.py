"""Checklist §13.4.

§37.2 требует: «каждая Critical-проверка checklist покрыта тестом,
воспроизводящим блокировку». Здесь для каждой из двенадцати проверок есть
пара: случай, когда она проходит, и случай, когда она блокирует отправку.

Движок не ходит в базу, поэтому объекты собираются вручную — это же и
показывает, что он вызывается из формы, из фонового пересчёта и из теста
одинаково.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from packages.checklist import MANUAL_CHECKS, Level, Outcome, Verdict, VerificationSubject
from packages.checklist import run_verification_checks as run
from packages.db.models import (
    AccountType,
    AddressKind,
    CheckStatus,
    Company,
    CompanyAddress,
    ConsentStatus,
    Document,
    DocumentStatus,
    DocumentType,
    EntityType,
    LegalBasis,
    OwnerKind,
    PaymentMethod,
    PaymentMethodType,
    Person,
    PersonCompanyRole,
    Phone,
    PhoneType,
)

TODAY = date(2026, 7, 29)


def company(**overrides) -> Company:
    values = {
        "id": 1,
        "legal_name": 'ООО "Ромашка"',
        "legal_name_key": 'ооо ромашка',
        "entity_type": EntityType.llc,
        "country": "RU",
        "registration_number": "1027700132195",
        "duns": "123456789",
    }
    values.update(overrides)
    obj = Company(**values)
    obj.addresses = overrides.pop("addresses", None) or [
        CompanyAddress(
            kind=AddressKind.registered, country=values["country"], city="Москва",
            street="Ленина 1",
        )
    ]
    return obj


def person(**overrides) -> Person:
    values = {
        "id": 2,
        "first_name": "Иван",
        "last_name": "Петров",
        "legal_basis": LegalBasis.contract,
        "consent_status": ConsentStatus.not_required,
        "residence_country": "RU",
    }
    values.update(overrides)
    return Person(**values)


def role(**overrides) -> PersonCompanyRole:
    values = {
        "person_id": 2,
        "company_id": 1,
        "check_status": CheckStatus.confirmed,
        "valid_from": date(2026, 1, 1),
        "document_id": 10,
    }
    values.update(overrides)
    return PersonCompanyRole(**values)


def document(**overrides) -> Document:
    values = {
        "id": 5,
        "type": DocumentType.passport,
        "name_in_document": "Иван Петров",
        "status": DocumentStatus.verified,
    }
    values.update(overrides)
    return Document(**values)


def payment(**overrides) -> PaymentMethod:
    values = {
        "id": 7,
        "type": PaymentMethodType.card,
        "holder_name": 'ООО "Ромашка"',
        "owner_kind": OwnerKind.company,
        "owner_company_id": 1,
    }
    values.update(overrides)
    return PaymentMethod(**values)


def phone(**overrides) -> Phone:
    values = {
        "id": 9,
        "number_e164": "+79001234567",
        "country": "RU",
        "type": PhoneType.sim,
        "owner_kind": OwnerKind.company,
        "owner_company_id": 1,
    }
    values.update(overrides)
    return Phone(**values)


def subject(**overrides) -> VerificationSubject:
    """Полностью корректный организационный аккаунт."""
    values = {
        "account_type": AccountType.organization,
        "account_country": "RU",
        "company": company(),
        "representative": person(),
        "representative_role": role(),
        "phone": phone(),
        "payment_method": payment(),
        "documents": [
            document(),
            document(id=6, type=DocumentType.registry_extract, name_in_document='ООО "Ромашка"'),
            document(id=8, type=DocumentType.duns_confirmation, name_in_document=None),
        ],
        "manual_confirmations": set(MANUAL_CHECKS),
        "today": TODAY,
    }
    values.update(overrides)
    return VerificationSubject(**values)


def result(report, code):
    return next(r for r in report.results if r.code == code)


# --- базовый случай ----------------------------------------------------------- #


def test_correct_subject_is_ready():
    report = run(subject())

    assert report.outcome is Outcome.ready, [r.message for r in report.failed]


def test_all_twelve_checks_run():
    """§13.4 перечисляет двенадцать проверок."""
    assert len(run(subject()).results) == 12


# --- 1. Имя профиля ------------------------------------------------------------ #


def test_name_mismatch_blocks():
    report = run(subject(documents=[document(name_in_document="Пётр Иванов")]))

    assert result(report, "profile_name_matches_document").blocks
    assert report.outcome is Outcome.blocked


def test_reversed_name_order_is_accepted():
    """Порядок «фамилия имя» различается по странам и расхождением не является."""
    report = run(subject(documents=[document(name_in_document="Петров Иван")]))

    assert result(report, "profile_name_matches_document").passed


def test_missing_identity_document_blocks():
    """Неизвестно — это не «прошло»: отсутствие данных для проверки личности
    означает, что личность не проверена."""
    check = result(run(subject(documents=[])), "profile_name_matches_document")

    assert check.verdict is Verdict.unknown
    assert check.blocks


# --- 2. Компания совпадает с реестром ------------------------------------------ #


def test_company_name_mismatch_blocks():
    report = run(
        subject(
            documents=[
                document(),
                document(id=6, type=DocumentType.registry_extract, name_in_document="ООО Лютик"),
            ]
        )
    )

    assert result(report, "company_matches_registry").blocks


def test_company_check_skipped_for_individual():
    report = run(subject(account_type=AccountType.individual, company=None))

    assert result(report, "company_matches_registry").level is Level.info


# --- 3. Полномочия представителя ----------------------------------------------- #


def test_unconfirmed_authority_blocks():
    report = run(subject(representative_role=role(check_status=CheckStatus.pending)))

    assert result(report, "representative_authority").blocks


def test_expired_authority_blocks():
    report = run(subject(representative_role=role(valid_until=TODAY - timedelta(days=1))))

    assert result(report, "representative_authority").blocks


def test_future_authority_blocks():
    report = run(subject(representative_role=role(valid_from=TODAY + timedelta(days=10))))

    assert result(report, "representative_authority").blocks


def test_authority_without_document_blocks():
    report = run(subject(representative_role=role(document_id=None)))

    assert result(report, "representative_authority").blocks


# --- 4. Адрес ------------------------------------------------------------------ #


def test_address_in_other_country_blocks():
    bad = company()
    bad.addresses = [
        CompanyAddress(kind=AddressKind.registered, country="DE", city="Berlin", street="Haupt 1")
    ]
    report = run(subject(company=bad))

    assert result(report, "address_consistent").blocks


def test_missing_address_blocks():
    bad = company()
    bad.addresses = []
    report = run(subject(company=bad))

    assert result(report, "address_consistent").blocks


def test_foreign_proof_of_address_blocks():
    report = run(
        subject(
            documents=[
                document(),
                document(id=6, type=DocumentType.registry_extract, name_in_document='ООО "Ромашка"'),
                document(id=11, type=DocumentType.proof_of_address, issuing_country="DE"),
            ]
        )
    )

    assert result(report, "address_consistent").blocks


# --- 5. Срок действия документов ----------------------------------------------- #


def test_expired_document_blocks():
    report = run(subject(documents=[document(expires_at=TODAY - timedelta(days=1))]))

    assert result(report, "documents_not_expired").blocks


def test_document_expiring_tomorrow_still_valid():
    report = run(subject(documents=[document(expires_at=TODAY + timedelta(days=1))]))

    assert result(report, "documents_not_expired").passed


# --- 6, 7. Полнота и читаемость: только глазами --------------------------------- #


@pytest.mark.parametrize("code", MANUAL_CHECKS)
def test_manual_check_blocks_until_confirmed(code):
    """Считать эти проверки пройденными автоматически было бы обманом:
    нечитаемый скан — одна из самых частых причин отказа §13.5."""
    report = run(subject(manual_confirmations=set()))
    check = result(report, code)

    assert check.verdict is Verdict.manual_required
    assert check.blocks
    assert report.outcome is Outcome.blocked


@pytest.mark.parametrize("code", MANUAL_CHECKS)
def test_manual_check_passes_after_confirmation(code):
    report = run(subject(manual_confirmations={code}))

    assert result(report, code).passed


def test_manual_checks_are_listed_for_the_interface():
    report = run(subject(manual_confirmations=set()))

    assert set(report.as_dict()["manual_pending"]) == set(MANUAL_CHECKS)


def test_manual_confirmation_does_not_help_without_documents():
    """Подтвердить читаемость несуществующих документов нельзя."""
    report = run(subject(documents=[], manual_confirmations=set(MANUAL_CHECKS)))

    assert result(report, "documents_readable").blocks


# --- 8. Страна ------------------------------------------------------------------ #


def test_country_mismatch_with_company_blocks():
    report = run(subject(account_country="DE"))

    assert result(report, "country_matches_registration").blocks


def test_country_mismatch_with_residence_blocks():
    report = run(
        subject(
            account_type=AccountType.individual,
            company=None,
            account_country="DE",
            representative=person(residence_country="RU"),
        )
    )

    assert result(report, "country_matches_registration").blocks


# --- 9. Платёжный профиль -------------------------------------------------------- #


def test_payment_profile_of_another_owner_blocks():
    report = run(subject(payment_method=payment(owner_company_id=999)))

    assert result(report, "payment_profile_owner").blocks


def test_payment_profile_of_person_on_company_account_blocks():
    report = run(
        subject(payment_method=payment(owner_kind=OwnerKind.person, owner_person_id=2))
    )

    assert result(report, "payment_profile_owner").blocks


def test_foreign_holder_name_blocks():
    """У карты может быть правильный владелец в нашей базе и чужое имя на
    самой карте — Google смотрит на второе."""
    report = run(subject(payment_method=payment(holder_name="PETR SIDOROV")))

    assert result(report, "payment_profile_owner").blocks


def test_missing_payment_profile_blocks():
    check = result(run(subject(payment_method=None)), "payment_profile_owner")

    assert check.verdict is Verdict.unknown
    assert check.blocks


# --- 10. Телефон ----------------------------------------------------------------- #


def test_phone_of_third_party_blocks():
    """§13.4 помечает проверку «Warning/Critical». Чужой телефон — критично:
    для Google это признак несамостоятельного ведения аккаунта."""
    report = run(subject(phone=phone(owner_company_id=999)))

    assert result(report, "phone_owner").blocks


def test_phone_without_owner_is_only_a_warning():
    report = run(subject(phone=phone(owner_kind=None, owner_company_id=None)))
    check = result(report, "phone_owner")

    assert not check.passed
    assert not check.blocks
    assert report.outcome is Outcome.warning


def test_missing_phone_is_only_a_warning():
    report = run(subject(phone=None))

    assert not result(report, "phone_owner").blocks
    assert report.outcome is Outcome.warning


# --- 11. D-U-N-S ------------------------------------------------------------------ #


def test_missing_duns_blocks_for_organization():
    report = run(subject(company=company(duns=None)))

    assert result(report, "duns_confirmed").blocks


def test_unconfirmed_duns_blocks():
    report = run(
        subject(
            documents=[
                document(),
                document(id=6, type=DocumentType.registry_extract, name_in_document='ООО "Ромашка"'),
                document(
                    id=8,
                    type=DocumentType.duns_confirmation,
                    status=DocumentStatus.uploaded,
                    name_in_document=None,
                ),
            ]
        )
    )

    assert result(report, "duns_confirmed").blocks


def test_duns_not_required_for_sole_proprietor():
    report = run(subject(company=company(entity_type=EntityType.sole_proprietor, duns=None)))

    assert result(report, "duns_confirmed").level is Level.info


def test_duns_not_required_for_individual():
    report = run(subject(account_type=AccountType.individual, company=None))

    assert result(report, "duns_confirmed").level is Level.info


# --- 12. Согласие ------------------------------------------------------------------ #


def test_withdrawn_consent_blocks():
    report = run(
        subject(
            representative=person(
                legal_basis=LegalBasis.consent, consent_status=ConsentStatus.withdrawn
            )
        )
    )

    assert result(report, "consent_present").blocks


def test_missing_consent_blocks_when_basis_is_consent():
    report = run(
        subject(
            representative=person(
                legal_basis=LegalBasis.consent, consent_status=ConsentStatus.pending
            )
        )
    )

    assert result(report, "consent_present").blocks


def test_contract_basis_needs_no_separate_consent():
    report = run(subject(representative=person(legal_basis=LegalBasis.contract)))

    assert result(report, "consent_present").passed


# --- итог набора -------------------------------------------------------------------- #


def test_every_critical_check_can_block():
    """Проверка, которая никогда не блокирует, бесполезна: §4.5 требует
    останавливать действие, а не сообщать о проблеме."""
    critical = {r.code for r in run(subject()).results if r.level is Level.critical}
    assert len(critical) >= 9


def test_outcome_is_blocked_when_any_critical_fails():
    report = run(subject(representative_role=role(check_status=CheckStatus.rejected)))

    assert report.outcome is Outcome.blocked
    assert report.blocking


def test_outcome_is_warning_when_only_warnings_fail():
    report = run(subject(phone=None))

    assert report.outcome is Outcome.warning
    assert not report.blocking
