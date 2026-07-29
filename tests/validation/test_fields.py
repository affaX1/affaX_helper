"""Нормализация полей реестра.

Нормализация здесь не косметика: checklist §13.4 сравнивает данные компании с
документами и платёжным профилем, и «RU» против «ru» дало бы ложное
несоответствие — то есть заблокировало отправку верификации без причины.
"""

from __future__ import annotations

import pytest

from packages.validation import (
    ValidationError,
    assert_no_forbidden_payment_data,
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


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("ru", "RU"), ("RU", "RU"), (" de ", "DE"), ("", None), (None, None)],
)
def test_country_normalized_to_upper(raw, expected):
    assert normalize_country(raw) == expected


@pytest.mark.parametrize("bad", ["RUS", "R", "7", "россия"])
def test_bad_country_rejected(bad):
    with pytest.raises(ValidationError) as exc:
        normalize_country(bad)
    assert exc.value.reason == "invalid_country_code"


def test_currency_normalized():
    assert normalize_currency("usd") == "USD"
    with pytest.raises(ValidationError):
        normalize_currency("US$")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+7 900 123-45-67", "+79001234567"),
        ("+7(900)1234567", "+79001234567"),
        ("007 900 123 45 67", "+79001234567"),
        ("79001234567", "+79001234567"),
    ],
)
def test_phone_normalized_to_e164(raw, expected):
    """Один и тот же номер, записанный по-разному, обязан давать одну строку:
    иначе §10.3 «один номер — один владелец» обходится записью с пробелом."""
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize("bad", ["+7", "12345", "не номер", "+0123456789", ""])
def test_bad_phone_rejected(bad):
    with pytest.raises(ValidationError) as exc:
        normalize_phone(bad)
    assert exc.value.reason == "invalid_e164"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("123456789", "123456789"), ("12-345-6789", "123456789"), ("12 345 6789", "123456789")],
)
def test_duns_normalized(raw, expected):
    assert normalize_duns(raw) == expected


@pytest.mark.parametrize("bad", ["12345678", "1234567890", "12345678A"])
def test_bad_duns_rejected(bad):
    with pytest.raises(ValidationError) as exc:
        normalize_duns(bad)
    assert exc.value.reason == "invalid_duns"


def test_email_lowercased():
    assert normalize_email("Boss@Example.COM") == "boss@example.com"


@pytest.mark.parametrize("bad", ["boss", "boss@", "@example.com", "boss@example", "a b@c.d"])
def test_bad_email_rejected(bad):
    with pytest.raises(ValidationError):
        normalize_email(bad)


def test_website_gets_scheme():
    assert normalize_website("example.com") == "https://example.com"
    assert normalize_website("http://example.com") == "http://example.com"


def test_name_collapses_whitespace():
    assert normalize_name('  ООО   "Ромашка"  ') == 'ООО "Ромашка"'


def test_name_normalizes_unicode():
    """Неразрывный пробел выглядит как обычный, но ломает сравнение с
    документом — а сравнением занимается критическая проверка §13.4."""
    assert normalize_name("ООО Ромашка") == "ООО Ромашка"


def test_empty_name_rejected():
    with pytest.raises(ValidationError) as exc:
        normalize_name("   ")
    assert exc.value.reason == "required"


def test_registration_number_allows_foreign_formats():
    """Формат номера различается по юрисдикциям, и требовать шаблон нельзя."""
    for value in ["1027700132195", "HRB 12345", "12-3456789", "SC/123.45"]:
        assert normalize_registration_number(value)


@pytest.mark.parametrize("bad", ["<script>", "номер;DROP", "рег№1"])
def test_registration_number_rejects_junk(bad):
    with pytest.raises(ValidationError):
        normalize_registration_number(bad)


# --- запрещённые данные §11.2 ------------------------------------------------ #


def test_last4_accepts_four_digits():
    assert normalize_last4("4242") == "4242"


def test_full_card_number_rejected_with_clear_reason():
    """В это поле регулярно вставляют весь номер карты. Хранение полного PAN
    запрещено §11.2, поэтому отказ должен быть явным, а не обрезкой до
    четырёх цифр — обрезка выглядит как успех."""
    with pytest.raises(ValidationError) as exc:
        normalize_last4("4111 1111 1111 1111")
    assert exc.value.reason == "full_pan_rejected"


@pytest.mark.parametrize(
    "field", ["cvv", "CVC", "pin", "card_number", "bank_password", "sms_code"]
)
def test_forbidden_payment_fields_rejected(field):
    with pytest.raises(ValidationError) as exc:
        assert_no_forbidden_payment_data({field: "123", "holder_name": "IVAN"})
    assert exc.value.reason == "forbidden_payment_data"


def test_allowed_payment_payload_passes():
    """Разрешённый набор проходит молча — проверка не должна мешать работе."""
    assert_no_forbidden_payment_data(
        {"holder_name": "IVAN PETROV", "last4": "4242", "bank": "Tinkoff"}
    )
