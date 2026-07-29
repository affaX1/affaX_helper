"""Тесты доменной логики: нормализация ключа проекта."""

from __future__ import annotations

import pytest

from apps.api import services


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Пробел перед номером схлопывается — так вводят руками
        ("Affax Apps 67", "affax_apps67"),
        ("affax apps 67", "affax_apps67"),
        ("App 291", "app291"),
        # Подчёркивание пользователь поставил осознанно и оно сохраняется:
        # существующие ключи названы именно так (app_291.jks)
        ("app_291", "app_291"),
        ("affax_apps67", "affax_apps67"),
        ("affax_apps_67", "affax_apps_67"),
        # Прочий мусор превращается в подчёркивания
        ("Baby Care!", "baby_care"),
        ("  spaced  out  ", "spaced_out"),
        ("dots.and.dots", "dots_and_dots"),
        ("MiXeD CaSe", "mixed_case"),
        ("trailing___", "trailing"),
    ],
)
def test_normalize_key(raw, expected):
    assert services.normalize_key(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "!!!", "_", "-"])
def test_normalize_key_rejects_unusable_input(raw):
    with pytest.raises(services.ServiceError, match="ключ проекта"):
        services.normalize_key(raw)


@pytest.mark.parametrize("raw", ["a", "1", "A"])
def test_normalize_key_accepts_single_character(raw):
    """Односимвольный ключ валиден: коротким удобно быстро проверить сборку,
    а запрет на него ничего не защищал."""
    assert services.normalize_key(raw) == raw.lower()
