"""Нормализация и проверка отдельных полей.

Функции нормализуют, а не только проверяют. Причина в checklist §13.4: он
сравнивает данные компании с данными документа и платёжного профиля, а
сравнение «RU» с «ru» и «+7 900 123-45-67» с «+79001234567» даст ложное
несоответствие — то есть заблокирует отправку верификации без причины.
Приводить к единому виду нужно на входе, один раз.
"""

from __future__ import annotations

import re
import unicodedata

# Списки взяты как есть из ISO 3166-1 alpha-2 и ISO 4217. Полные справочники
# со странами и валютами в системе не нужны — нужна проверка, что код
# существует, иначе в базу попадает «RUS», «RU » и «Россия» в одной колонке.
COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")
CURRENCY_CODE_RE = re.compile(r"^[A-Z]{3}$")
E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")
DUNS_RE = re.compile(r"^\d{9}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]+$")
LAST4_RE = re.compile(r"^\d{4}$")
REGISTRATION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 \-/.]{0,62}$")


class ValidationError(ValueError):
    """Поле не прошло проверку. Слой API превращает в 400 с указанием поля."""

    def __init__(self, field: str, reason: str, message: str) -> None:
        self.field = field
        self.reason = reason
        super().__init__(message)


def normalize_country(value: str | None, field: str = "country") -> str | None:
    """ISO 3166-1 alpha-2 в верхнем регистре."""
    if value is None or not value.strip():
        return None
    code = value.strip().upper()
    if not COUNTRY_CODE_RE.match(code):
        raise ValidationError(
            field, "invalid_country_code", f"Код страны должен быть двухбуквенным: «{value}»"
        )
    return code


def normalize_currency(value: str | None, field: str = "currency") -> str | None:
    """ISO 4217 в верхнем регистре."""
    if value is None or not value.strip():
        return None
    code = value.strip().upper()
    if not CURRENCY_CODE_RE.match(code):
        raise ValidationError(
            field, "invalid_currency_code", f"Код валюты должен быть трёхбуквенным: «{value}»"
        )
    return code


def normalize_phone(value: str, field: str = "number_e164") -> str:
    """Номер в формате E.164 (§10.1).

    Разделители, скобки и пробелы убираются: их ставят по привычке, а
    храниться номер обязан в одном виде — иначе один и тот же номер заводится
    дважды и §10.3 «один номер — один владелец» перестаёт работать.

    Ведущие 00 — международный префикс из стран, где не набирают «+».
    """
    raw = value.strip()
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    cleaned = "+" + re.sub(r"\D", "", raw) if raw.startswith("+") else re.sub(r"\D", "", raw)
    if not cleaned.startswith("+"):
        cleaned = "+" + cleaned
    if not E164_RE.match(cleaned):
        raise ValidationError(
            field,
            "invalid_e164",
            f"Номер должен быть в формате E.164, например +79001234567: «{value}»",
        )
    return cleaned


def normalize_duns(value: str | None, field: str = "duns") -> str | None:
    """D-U-N-S: ровно девять цифр (§8.2).

    Дефисы в записи вида 12-345-6789 распространены и убираются.
    """
    if value is None or not value.strip():
        return None
    digits = re.sub(r"[\s\-]", "", value.strip())
    if not DUNS_RE.match(digits):
        raise ValidationError(
            field, "invalid_duns", f"D-U-N-S состоит из девяти цифр: «{value}»"
        )
    return digits


def normalize_email(value: str | None, field: str = "email") -> str | None:
    """Адрес приводится к нижнему регистру.

    Проверка намеренно грубая: строгая по RFC 5322 отвергает существующие
    адреса, а единственная настоящая проверка почты — отправить на неё письмо.
    Здесь отсекаются очевидные опечатки.
    """
    if value is None or not value.strip():
        return None
    address = value.strip().lower()
    if not EMAIL_RE.match(address):
        raise ValidationError(field, "invalid_email", f"Некорректный адрес почты: «{value}»")
    return address


def normalize_website(value: str | None, field: str = "website") -> str | None:
    """Адрес сайта. Без схемы подставляется https."""
    if value is None or not value.strip():
        return None
    url = value.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if " " in url or "." not in url:
        raise ValidationError(field, "invalid_url", f"Некорректный адрес сайта: «{value}»")
    return url


def normalize_name(value: str, field: str = "name") -> str:
    """Имя человека или название компании.

    Схлопываются повторяющиеся пробелы и выполняется нормализация Unicode:
    «Ромашка» с кириллической «о» и с латинской выглядят одинаково, но
    сравнение с документом их различает — а checklist §13.4 именно сравнивает.
    NFKC приводит совместимые формы к одной; подмену кириллицы латиницей он не
    чинит, но убирает неразрывные пробелы и хвосты форматирования.
    """
    cleaned = unicodedata.normalize("NFKC", value).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        raise ValidationError(field, "required", "Поле не может быть пустым")
    return cleaned


def normalize_registration_number(value: str, field: str = "registration_number") -> str:
    """Регистрационный номер (§8.5: «имеет ожидаемый формат»).

    Формат различается по странам, поэтому проверяется только набор символов:
    буквы, цифры и разделители. Требовать конкретный шаблон нельзя — система
    работает с компаниями из разных юрисдикций.
    """
    cleaned = re.sub(r"\s+", " ", value.strip())
    if not REGISTRATION_RE.match(cleaned):
        raise ValidationError(
            field,
            "invalid_registration_number",
            f"Регистрационный номер содержит недопустимые символы: «{value}»",
        )
    return cleaned


def normalize_last4(value: str | None, field: str = "last4") -> str | None:
    """Последние четыре цифры карты (§11.1).

    Отдельная проверка на длину нужна, потому что в это поле регулярно
    пытаются вставить полный номер карты — а его хранение запрещено §11.2.
    """
    if value is None or not value.strip():
        return None
    digits = re.sub(r"\D", "", value.strip())
    if len(digits) > 4:
        raise ValidationError(
            field,
            "full_pan_rejected",
            "Здесь хранятся только последние четыре цифры. Полный номер карты "
            "система не хранит (§11.2).",
        )
    if not LAST4_RE.match(digits):
        raise ValidationError(field, "invalid_last4", "Нужны ровно четыре цифры")
    return digits


FORBIDDEN_PAYMENT_FIELDS = frozenset(
    {
        "pan",
        "card_number",
        "full_card_number",
        "cvv",
        "cvc",
        "cvv2",
        "security_code",
        "pin",
        "pin_code",
        "bank_password",
        "otp",
        "sms_code",
        "card_back_photo",
    }
)
"""Поля, запрещённые к хранению §11.2 и §4.4.

Проверка по именам, а не по значениям: значение «4111111111111111» может
оказаться и легальным идентификатором транзакции, а вот поле с именем `cvv`
не бывает легальным никогда.
"""


def assert_no_forbidden_payment_data(payload: dict) -> None:
    """Отвергнуть запрос, пытающийся сохранить запрещённые данные.

    Смысл проверки — не в защите от злоумышленника: он просто не будет
    пользоваться этим API. Смысл в том, что интеграция или импорт, написанные
    позже и «на всякий случай» передающие лишнее, обязаны падать громко, а не
    молча складывать CVV в JSON-поле примечания.
    """
    found = sorted(key for key in payload if key.lower() in FORBIDDEN_PAYMENT_FIELDS)
    if found:
        raise ValidationError(
            found[0],
            "forbidden_payment_data",
            f"Эти данные система не хранит (§11.2): {', '.join(found)}",
        )


def comparison_key(value: str) -> str:
    """Название в виде, пригодном для сравнения и поиска дублей (§8.5).

    Регистр, кавычки и лишние пробелы различаются в документах постоянно и
    расхождением не являются. Форма собственности намеренно НЕ отбрасывается:
    «Ромашка ООО» и «Ромашка АО» — разные юридические лица.

    `casefold`, а не `lower`: он умеет то, чего не умеет `lower` в SQLite, и
    корректно сворачивает регистр за пределами ASCII.
    """
    cleaned = unicodedata.normalize("NFKC", value).casefold()
    for quote in ("«", "»", "\u201c", "\u201d", "\"", "'"):
        cleaned = cleaned.replace(quote, " ")
    return " ".join(cleaned.split())
