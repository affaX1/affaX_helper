"""Проверка и нормализация входных данных реестра."""

from packages.validation.checks import (
    CheckReport,
    CheckResult,
    Level,
    Outcome,
    check_company,
    check_representative,
    company_is_usable,
)
from packages.validation.fields import (
    FORBIDDEN_PAYMENT_FIELDS,
    ValidationError,
    assert_no_forbidden_payment_data,
    comparison_key,
    normalize_country,
    normalize_currency,
    normalize_duns,
    normalize_email,
    normalize_last4,
    normalize_name,
    normalize_phone,
    normalize_registration_number,
    normalize_website,
)

__all__ = [
    "FORBIDDEN_PAYMENT_FIELDS",
    "CheckReport",
    "CheckResult",
    "Level",
    "Outcome",
    "check_company",
    "check_representative",
    "company_is_usable",
    "ValidationError",
    "assert_no_forbidden_payment_data",
    "comparison_key",
    "normalize_country",
    "normalize_currency",
    "normalize_duns",
    "normalize_email",
    "normalize_last4",
    "normalize_name",
    "normalize_phone",
    "normalize_registration_number",
    "normalize_website",
]
