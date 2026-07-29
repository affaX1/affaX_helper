"""Тесты форматирующих фильтров шаблонов."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from apps.api import templating


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, "0 артефактов"),
        (1, "1 артефакт"),
        (2, "2 артефакта"),
        (4, "4 артефакта"),
        (5, "5 артефактов"),
        (9, "9 артефактов"),
        # 11-14 идут по форме «много» вопреки последней цифре —
        # именно на этом ломаются наивные реализации
        (11, "11 артефактов"),
        (12, "12 артефактов"),
        (13, "13 артефактов"),
        (14, "14 артефактов"),
        (21, "21 артефакт"),
        (22, "22 артефакта"),
        (25, "25 артефактов"),
        (101, "101 артефакт"),
        (111, "111 артефактов"),
        (112, "112 артефактов"),
        (121, "121 артефакт"),
    ],
)
def test_plural(count, expected):
    assert templating.plural(count, "артефакт", "артефакта", "артефактов") == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "—"),
        (0, "—"),
        (512, "512 Б"),
        (2048, "2 КБ"),
        (5 * 1024**2, "5.0 МБ"),
        (3 * 1024**3, "3.0 ГБ"),
    ],
)
def test_human_size(value, expected):
    assert templating.human_size(value) == expected


def test_duration():
    start = datetime(2026, 7, 26, 12, 0, tzinfo=UTC)
    assert templating.duration(start, start + timedelta(seconds=18)) == "18 с"
    assert templating.duration(start, start + timedelta(seconds=95)) == "1 мин 35 с"
    assert templating.duration(start, None) == "—"
    assert templating.duration(None, None) == "—"


def test_short_fingerprint():
    full = ":".join(f"{i:02X}" for i in range(32))
    short = templating.short_fingerprint(full)
    assert short.startswith("00:01:02:03")
    assert short.endswith("1E:1F")
    assert "…" in short
    assert templating.short_fingerprint(None) == "—"


def test_short_fingerprint_leaves_short_values_alone():
    assert templating.short_fingerprint("AB:CD") == "AB:CD"
