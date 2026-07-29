"""Тесты генератора случайных данных для DN сертификата."""

from __future__ import annotations

import pytest

from packages.core.keystore import identity


def test_locale_is_consistent():
    """Город, регион и страна берутся одной тройкой.

    Сочетание вроде «L=Tokyo, C=BR» выглядит подделкой сильнее любой
    осмысленной пары и привлекает внимание вместо того, чтобы его избегать.
    """
    known = {(city, state, country) for city, state, country in identity.LOCALES}

    for _ in range(50):
        got = identity.random_identity()
        assert (got.city, got.state, got.country) in known


def test_country_is_two_letters():
    for _ in range(30):
        assert len(identity.random_identity().country) == 2
        assert identity.random_identity().country.isupper()


def test_organization_looks_like_a_company():
    got = identity.random_identity()
    assert " " in got.organization
    stem, suffix = got.organization.split(" ", 1)
    assert stem and suffix


def test_values_vary_between_calls():
    """Смысл всей затеи: приложения не должны связываться одним сертификатом."""
    identities = {
        (i.organization, i.city) for i in (identity.random_identity() for _ in range(40))
    }
    assert len(identities) > 5, "генератор выдаёт слишком однообразные значения"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Baby Care", "Baby Care"),
        ("Baby, Care", "Baby\\, Care"),
        ("A+B", "A\\+B"),
        ('Say "hi"', 'Say \\"hi\\"'),
        ("a=b", "a\\=b"),
        ("x;y", "x\\;y"),
        ("back\\slash", "back\\\\slash"),
    ],
)
def test_escapes_dn_special_characters(raw, expected):
    """Незаэкранированная запятая разорвёт DN на лишние поля."""
    assert identity.escape_dn_value(raw) == expected


def test_build_dname_has_all_fields_in_order():
    ident = identity.Identity(
        organization="Nexo Labs",
        org_unit="Mobile",
        city="Almaty",
        state="Almaty",
        country="kz",
    )
    dn = identity.build_dname("Baby Care", ident)

    assert dn == "CN=Baby Care, OU=Mobile, O=Nexo Labs, L=Almaty, ST=Almaty, C=KZ"


def test_build_dname_escapes_app_name():
    ident = identity.random_identity()
    assert "CN=Baby\\, Care" in identity.build_dname("Baby, Care", ident)


def test_build_dname_falls_back_on_empty_name():
    assert identity.build_dname("   ", identity.random_identity()).startswith("CN=App,")
