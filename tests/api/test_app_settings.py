"""Тесты глобальных настроек: значения по умолчанию, валидация, сборка DN."""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.api import app_settings
from packages.core.keystore import identity
from packages.db.models import AppSettings, Base


@pytest_asyncio.fixture
async def session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/s.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        yield db
    await engine.dispose()


def _update(**overrides) -> app_settings.SettingsUpdate:
    base = {
        "icon_bg_color": "#F3FAF0",
        "icon_scale_percent": 70,
        "default_version_name": "1.0.0",
        "default_category": "",
        "keystore_alias": "upload",
        "keystore_validity_days": 10_950,
        "keystore_password_length": 8,
        "dn_organization": "affaX",
        "dn_org_unit": "Mobile",
        "dn_city": "Tashkent",
        "dn_state": "Tashkent",
        "dn_country": "UZ",
        "output_retention_days": 7,
        "work_retention_hours": 24,
        "theme": "auto",
        "density": "normal",
    }
    return app_settings.SettingsUpdate(**{**base, **overrides})


# --- создание и чтение ------------------------------------------------------ #


async def test_first_read_creates_row_with_defaults(session):
    """Отдельного шага инициализации нет: строка создаётся при первом обращении."""
    settings = await app_settings.get_settings(session)

    assert settings.id == app_settings.SETTINGS_ID
    assert settings.icon_bg_color == "#F3FAF0"
    assert settings.keystore_alias == "upload"
    assert settings.keystore_validity_days == 10_950  # 30 лет
    # Поля DN по умолчанию пустые: это означает «случайно на каждый ключ»,
    # чтобы приложения не связывались одним сертификатом
    assert settings.dn_country == ""
    assert settings.dn_organization == ""


async def test_repeated_read_returns_same_row(session):
    first = await app_settings.get_settings(session)
    first.icon_bg_color = "#123456"
    await session.flush()

    second = await app_settings.get_settings(session)
    assert second.icon_bg_color == "#123456"
    # Строка ровно одна: повторное чтение не должно плодить настройки
    rows = list(await session.scalars(select(AppSettings)))
    assert len(rows) == 1


async def test_update_persists_and_normalizes(session):
    saved = await app_settings.update_settings(
        session, _update(icon_bg_color="#aabbcc", dn_country="uz", default_category="  Игры  ")
    )
    assert saved.icon_bg_color == "#AABBCC"  # приводится к верхнему регистру
    assert saved.dn_country == "UZ"
    assert saved.default_category == "Игры"


async def test_empty_category_becomes_none(session):
    saved = await app_settings.update_settings(session, _update(default_category="   "))
    assert saved.default_category is None


# --- валидация -------------------------------------------------------------- #


@pytest.mark.parametrize("bad", ["F3FAF0", "#GGG", "#12345", "", "красный"])
async def test_rejects_bad_color(session, bad):
    with pytest.raises(app_settings.SettingsError, match="RRGGBB"):
        await app_settings.update_settings(session, _update(icon_bg_color=bad))


@pytest.mark.parametrize("bad", [10, 59, 181, 500])
async def test_rejects_scale_out_of_range(session, bad):
    with pytest.raises(app_settings.SettingsError, match="Масштаб"):
        await app_settings.update_settings(session, _update(icon_scale_percent=bad))


@pytest.mark.parametrize("bad", ["1.0", "v1.0.0", "1", ""])
async def test_rejects_bad_version(session, bad):
    with pytest.raises(app_settings.SettingsError, match="1.0.0"):
        await app_settings.update_settings(session, _update(default_version_name=bad))


async def test_rejects_too_short_key_validity(session):
    """Слишком короткий срок — приложение перестанет обновляться раньше времени."""
    with pytest.raises(app_settings.SettingsError, match="Срок действия"):
        await app_settings.update_settings(session, _update(keystore_validity_days=30))


async def test_rejects_absurd_key_validity(session):
    with pytest.raises(app_settings.SettingsError, match="Срок действия"):
        await app_settings.update_settings(session, _update(keystore_validity_days=999_999))


async def test_rejects_password_shorter_than_java_minimum(session):
    with pytest.raises(app_settings.SettingsError, match="6 символов"):
        await app_settings.update_settings(session, _update(keystore_password_length=4))


@pytest.mark.parametrize("bad", ["U", "UZB", "1Z", "12"])
async def test_rejects_bad_country_code(session, bad):
    with pytest.raises(app_settings.SettingsError, match="страны"):
        await app_settings.update_settings(session, _update(dn_country=bad))


@pytest.mark.parametrize(
    "field", ["dn_organization", "dn_org_unit", "dn_city", "dn_state", "dn_country"]
)
async def test_accepts_empty_dn_field(session, field):
    """Пустое поле DN — это не ошибка, а указание генерировать случайно."""
    saved = await app_settings.update_settings(session, _update(**{field: "   "}))
    assert getattr(saved, field) == ""


async def test_empty_dn_fields_are_filled_randomly(session):
    """Разные ключи получают разный DN — иначе приложения связываются
    между собой одним сертификатом."""
    settings = await app_settings.update_settings(
        session, _update(dn_organization="", dn_city="", dn_state="", dn_country="")
    )
    seen = {app_settings.resolve_identity(settings).organization for _ in range(30)}
    assert len(seen) > 3


async def test_filled_dn_fields_are_stable(session):
    """Заданное вручную не подменяется случайным."""
    settings = await app_settings.update_settings(session, _update(dn_organization="MyCo"))
    for _ in range(10):
        assert app_settings.resolve_identity(settings).organization == "MyCo"


async def test_random_locale_stays_consistent(session):
    """Даже при частично заданных полях не выйдет «Ташкент, Бразилия»:
    город, регион и страна берутся одной тройкой."""
    settings = await app_settings.update_settings(
        session, _update(dn_city="", dn_state="", dn_country="")
    )
    known = set(identity.LOCALES)
    for _ in range(20):
        got = app_settings.resolve_identity(settings)
        assert (got.city, got.state, got.country) in known


async def test_has_random_fields_detects_empty(session):
    partial = await app_settings.update_settings(session, _update(dn_city=""))
    assert app_settings.has_random_fields(partial) is True

    full = await app_settings.update_settings(session, _update())
    assert app_settings.has_random_fields(full) is False


# --- видимость полей формы --------------------------------------------------- #


async def test_form_fields_hidden_by_default(session):
    """Всё это уже задано в самих настройках — повторять его в форме незачем."""
    settings = await app_settings.get_settings(session)

    assert settings.show_version_field is False
    assert settings.show_icon_fields is False
    assert settings.show_category_field is False
    assert settings.show_keystore_fields is False


async def test_form_field_flags_persist(session):
    saved = await app_settings.update_settings(
        session, _update(show_icon_fields=True, show_category_field=True)
    )
    assert saved.show_icon_fields is True
    assert saved.show_category_field is True
    assert saved.show_version_field is False


async def test_has_hidden_form_fields(session):
    partial = await app_settings.update_settings(session, _update(show_icon_fields=True))
    assert app_settings.has_hidden_form_fields(partial) is True

    everything = await app_settings.update_settings(
        session,
        _update(
            show_key_field=True,
            show_version_field=True,
            show_icon_fields=True,
            show_category_field=True,
            show_keystore_fields=True,
        ),
    )
    assert app_settings.has_hidden_form_fields(everything) is False


async def test_rejects_zero_retention(session):
    with pytest.raises(app_settings.SettingsError, match="минимум 1 день"):
        await app_settings.update_settings(session, _update(output_retention_days=0))


@pytest.mark.parametrize("bad", ["blue", "", "DARK"])
async def test_rejects_unknown_theme(session, bad):
    with pytest.raises(app_settings.SettingsError, match="Тема"):
        await app_settings.update_settings(session, _update(theme=bad))


async def test_invalid_update_does_not_touch_stored_values(session):
    """Валидация идёт до записи: неудачное сохранение не должно оставить
    настройки наполовину применёнными."""
    await app_settings.update_settings(session, _update(dn_city="Ташкент"))

    with pytest.raises(app_settings.SettingsError):
        await app_settings.update_settings(session, _update(dn_city="Самарканд", dn_country="XXX"))

    assert (await app_settings.get_settings(session)).dn_city == "Ташкент"


# --- DN --------------------------------------------------------------------- #


async def test_build_dname_uses_settings(session):
    settings = await app_settings.update_settings(
        session,
        _update(dn_organization="MyCo", dn_org_unit="Apps", dn_city="Almaty",
                dn_state="Almaty", dn_country="kz"),
    )
    dn = app_settings.build_dname(settings, "Baby Care")

    assert dn == "CN=Baby Care, OU=Apps, O=MyCo, L=Almaty, ST=Almaty, C=KZ"


async def test_build_dname_escapes_comma_in_app_name(session):
    """Незаэкранированная запятая разорвала бы DN на лишние поля."""
    settings = await app_settings.get_settings(session)
    assert "CN=Baby Care\\, Pro" in app_settings.build_dname(settings, "Baby Care, Pro")


async def test_build_dname_falls_back_on_empty_name(session):
    settings = await app_settings.get_settings(session)
    assert "CN=App," in app_settings.build_dname(settings, "   ")
