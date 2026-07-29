"""Чтение и запись глобальных настроек.

Настройки — одна строка в БД. Отдельный модуль, потому что ими пользуются и
страницы, и создание проекта, и генерация ключа, и сборщик мусора.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.keystore import identity
from packages.core.keystore import service as keystore_service
from packages.db.models import AppSettings

SETTINGS_ID = 1

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
COUNTRY_RE = re.compile(r"^[A-Za-z]{2}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")

# Границы. Взяты не с потолка:
#   срок ключа — Google Play требует валидность заметно дольше жизни приложения
#   длина пароля — минимум Java, ниже keytool просто откажет
MIN_VALIDITY_DAYS = 365
MAX_VALIDITY_DAYS = 36_500  # 100 лет, дальше keytool переполняет дату
MIN_SCALE, MAX_SCALE = 60, 180


class SettingsError(ValueError):
    pass


@dataclass
class SettingsUpdate:
    """Что пришло из формы. Всё строками, потому что форма шлёт строки."""

    icon_bg_color: str
    icon_scale_percent: int
    default_version_name: str
    default_category: str
    keystore_alias: str
    keystore_validity_days: int
    keystore_password_length: int
    dn_organization: str
    dn_org_unit: str
    dn_city: str
    dn_state: str
    dn_country: str
    output_retention_days: int
    work_retention_hours: int
    theme: str
    density: str
    # Чекбоксы: браузер не шлёт снятый чекбокс вовсе, поэтому у них есть
    # значение по умолчанию, а «не пришло» читается как «выключено»
    show_key_field: bool = False
    show_version_field: bool = False
    show_icon_fields: bool = False
    show_category_field: bool = False
    show_keystore_fields: bool = False


async def get_settings(session: AsyncSession) -> AppSettings:
    """Вернуть настройки, создав строку со значениями по умолчанию при первом
    обращении — чтобы не требовать отдельного шага инициализации."""
    settings = await session.get(AppSettings, SETTINGS_ID)
    if settings is None:
        settings = AppSettings(id=SETTINGS_ID)
        session.add(settings)
        await session.flush()
    return settings


async def update_settings(
    session: AsyncSession, data: SettingsUpdate, *, user_id: int | None = None
) -> AppSettings:
    _validate(data)

    settings = await get_settings(session)
    settings.icon_bg_color = data.icon_bg_color.strip().upper()
    settings.icon_scale_percent = data.icon_scale_percent
    settings.default_version_name = data.default_version_name.strip()
    settings.default_category = data.default_category.strip() or None
    settings.keystore_alias = data.keystore_alias.strip()
    settings.keystore_validity_days = data.keystore_validity_days
    settings.keystore_password_length = data.keystore_password_length
    # Пустая строка сохраняется как есть и на этапе генерации ключа означает
    # «взять случайное значение»
    settings.dn_organization = data.dn_organization.strip()
    settings.dn_org_unit = data.dn_org_unit.strip()
    settings.dn_city = data.dn_city.strip()
    settings.dn_state = data.dn_state.strip()
    settings.dn_country = data.dn_country.strip().upper()
    settings.output_retention_days = data.output_retention_days
    settings.work_retention_hours = data.work_retention_hours
    settings.theme = data.theme
    settings.density = data.density
    settings.show_key_field = data.show_key_field
    settings.show_version_field = data.show_version_field
    settings.show_icon_fields = data.show_icon_fields
    settings.show_category_field = data.show_category_field
    settings.show_keystore_fields = data.show_keystore_fields
    settings.updated_by_id = user_id

    await session.flush()
    return settings


def _validate(data: SettingsUpdate) -> None:
    if not HEX_COLOR_RE.fullmatch(data.icon_bg_color.strip()):
        raise SettingsError("Цвет фона иконки — в виде #RRGGBB, например #F3FAF0")

    if not MIN_SCALE <= data.icon_scale_percent <= MAX_SCALE:
        raise SettingsError(f"Масштаб логотипа — от {MIN_SCALE} до {MAX_SCALE} процентов")

    if not VERSION_RE.fullmatch(data.default_version_name.strip()):
        raise SettingsError("Версия по умолчанию — в виде 1.0.0")

    if not data.keystore_alias.strip():
        raise SettingsError("Alias ключа не может быть пустым")

    if not MIN_VALIDITY_DAYS <= data.keystore_validity_days <= MAX_VALIDITY_DAYS:
        raise SettingsError(
            f"Срок действия ключа — от {MIN_VALIDITY_DAYS} до {MAX_VALIDITY_DAYS} дней. "
            f"Google Play требует, чтобы ключ был валиден дольше жизни приложения."
        )

    if data.keystore_password_length < keystore_service.MIN_PASSWORD_LENGTH:
        raise SettingsError(
            f"Длина пароля — не меньше {keystore_service.MIN_PASSWORD_LENGTH} символов, "
            f"это требование Java"
        )

    # Поля DN необязательны: пустое означает «генерировать случайно на каждый
    # ключ». Проверяется только формат непустых значений.
    if data.dn_country.strip() and not COUNTRY_RE.fullmatch(data.dn_country.strip()):
        raise SettingsError("Код страны — две латинские буквы, например UZ. Пусто — случайно.")

    if data.output_retention_days < 1:
        raise SettingsError("Хранить артефакты — минимум 1 день")

    if data.work_retention_hours < 1:
        raise SettingsError("Хранить рабочие каталоги — минимум 1 час")

    if data.theme not in {"light", "dark", "auto"}:
        raise SettingsError("Тема: light, dark или auto")

    if data.density not in {"comfortable", "normal", "compact"}:
        raise SettingsError("Плотность: comfortable, normal или compact")


def resolve_identity(settings: AppSettings) -> identity.Identity:
    """Собрать данные для DN: заданное берём из настроек, пустое — случайное.

    Случайное подбирается на каждый вызов, то есть на каждый ключ. Смысл в том,
    чтобы приложения не связывались между собой одним сертификатом: DN виден
    любому, кто скачает APK.

    Локаль (город, регион, страна) берётся одной тройкой, поэтому даже при
    частично заданных полях не получится сочетания вроде «L=Tokyo, C=BR».
    """
    fallback = identity.random_identity()
    return identity.Identity(
        organization=settings.dn_organization.strip() or fallback.organization,
        org_unit=settings.dn_org_unit.strip() or fallback.org_unit,
        city=settings.dn_city.strip() or fallback.city,
        state=settings.dn_state.strip() or fallback.state,
        country=settings.dn_country.strip() or fallback.country,
    )


def build_dname(settings: AppSettings, app_name: str) -> str:
    """DN для конкретного приложения. Пустые поля настроек — случайные."""
    return identity.build_dname(app_name, resolve_identity(settings))


def has_hidden_form_fields(settings: AppSettings) -> bool:
    """Есть ли что раскрывать кнопкой «Дополнительно» в форме нового проекта.

    Нужно, чтобы не показывать кнопку, которая ничего не раскроет: пустая
    кнопка хуже её отсутствия — по ней жмут и ничего не происходит.
    """
    return not all(
        (
            settings.show_key_field,
            settings.show_version_field,
            settings.show_icon_fields,
            settings.show_category_field,
            settings.show_keystore_fields,
        )
    )


def has_random_fields(settings: AppSettings) -> bool:
    """Есть ли хоть одно поле, которое будет генерироваться случайно."""
    return not all(
        (
            settings.dn_organization.strip(),
            settings.dn_org_unit.strip(),
            settings.dn_city.strip(),
            settings.dn_state.strip(),
            settings.dn_country.strip(),
        )
    )
