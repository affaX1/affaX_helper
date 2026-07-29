"""Видимость полей в форме нового проекта и разметка живого поиска.

Тесты рендерят настоящие шаблоны. Проверять здесь есть что: скрытие поля —
это атрибут в разметке, а не ветка в Python, и обычный тест сервиса его не
заметит. Ошибка же дорогая: скрытое поле, которое на самом деле осталось
видимым, возвращает ровно ту форму, от которой уходили.
"""

from __future__ import annotations

import inspect
import re

import pytest

from apps.api.routers import pages
from apps.api.templating import templates
from packages.db.models import AppSettings, Project


def _settings(**flags) -> AppSettings:
    """Строка настроек в памяти. В БД её класть незачем — шаблону нужны
    только значения атрибутов."""
    base = {
        "icon_bg_color": "#F3FAF0",
        "icon_scale_percent": 70,
        "default_version_name": "1.0.0",
        "default_category": None,
        "keystore_alias": "upload",
        "keystore_validity_days": 10_950,
        "show_key_field": False,
        "show_version_field": False,
        "show_icon_fields": False,
        "show_category_field": False,
        "show_keystore_fields": False,
    }
    return AppSettings(**{**base, **flags})


def _render_new_project(**flags) -> str:
    return templates.get_template("project_new.html").render(
        defaults=_settings(**flags), has_hidden=not all(flags.values()) or not flags, form={}
    )


def _block(html: str, marker: str) -> str:
    """Кусок разметки от открывающего тега блока до поля-маркера внутри него.

    Нужен, чтобы проверить hidden именно у нужного .adv, а не «где-то на
    странице есть слово hidden».
    """
    start = html.rindex('<div class="field-grid', 0, html.index(marker))
    return html[start : html.index(marker)]


# --- форма нового проекта --------------------------------------------------- #


@pytest.mark.parametrize(
    ("flag", "marker"),
    [
        ("show_icon_fields", 'name="icon_bg_color"'),
        ("show_category_field", 'name="category"'),
        ("show_keystore_fields", 'name="keystore_password"'),
    ],
)
def test_field_hidden_when_flag_off(flag, marker):
    assert "hidden" in _block(_render_new_project(**{flag: False}), marker)


@pytest.mark.parametrize(
    ("flag", "marker"),
    [
        ("show_icon_fields", 'name="icon_bg_color"'),
        ("show_category_field", 'name="category"'),
        ("show_keystore_fields", 'name="keystore_password"'),
    ],
)
def test_field_visible_when_flag_on(flag, marker):
    assert "hidden" not in _block(_render_new_project(**{flag: True}), marker)


def test_version_field_follows_its_own_flag():
    """Версия лежит в общей сетке с package name, поэтому проверяется
    отдельно: у неё hidden стоит на самом .field, а не на сетке."""
    hidden = _render_new_project(show_version_field=False)
    shown = _render_new_project(show_version_field=True)

    assert '<div class="field adv" hidden>' in hidden
    assert '<div class="field adv" >' in shown or '<div class="field adv">' in shown


def test_hidden_field_still_submitted():
    """Скрытое поле не отключается: пустое значение на сервере означает
    «взять из настроек», а disabled-поле не отправилось бы вовсе и
    отличить «не трогали» от «очистили» стало бы нельзя."""
    html = _render_new_project()

    for name in ("icon_bg_color", "category", "keystore_password", "version_name"):
        field = re.search(rf'<input[^>]*name="{name}"[^>]*>', html)
        assert field, f"поле {name} пропало из формы"
        assert "disabled" not in field.group(0)


def test_toggle_button_absent_when_nothing_hidden():
    """Кнопка, которая ничего не раскроет, хуже отсутствующей: по ней жмут,
    и не происходит ничего."""
    html = templates.get_template("project_new.html").render(
        defaults=_settings(
            show_key_field=True,
            show_version_field=True,
            show_icon_fields=True,
            show_category_field=True,
            show_keystore_fields=True,
        ),
        has_hidden=False,
        form={},
    )
    assert 'id="adv-toggle"' not in html


def test_toggle_button_present_when_something_hidden():
    assert 'id="adv-toggle"' in _render_new_project()


# --- сворачиваемые разделы настроек ------------------------------------------ #


def _render_settings() -> str:
    return templates.get_template("settings.html").render(s=_settings(), form=None, dn_preview="")


def test_every_settings_panel_is_collapsible():
    html = _render_settings()

    assert html.count('class="panel collapsible"') == 5
    assert html.count('class="panel-toggle"') == 5


def test_only_first_panel_open_initially():
    """Раскрытые сразу все разделы — экран, по которому надо крутить, чтобы
    найти нужное; ровно от этого и уходили."""
    html = _render_settings()

    assert html.count('aria-expanded="true"') == 1
    assert html.count('aria-expanded="false"') == 4


def test_collapsed_panel_hides_all_its_bodies():
    """У «Ключей подписи» два .panel-body — поля ключа и поля DN. Спрятать
    только первый значило бы оставить половину раздела торчать наружу."""
    html = _render_settings()
    keys = html[html.index('data-panel="keys"') : html.index('data-panel="storage"')]

    bodies = re.findall(r'<div class="panel-body"([^>]*)>', keys)
    assert len(bodies) == 2
    assert all("hidden" in attrs for attrs in bodies)


def test_open_panel_body_not_hidden():
    html = _render_settings()
    build = html[html.index('data-panel="build"') : html.index('data-panel="keys"')]

    assert '<div class="panel-body" >' in build or '<div class="panel-body">' in build


# --- сигнатура формы настроек ------------------------------------------------ #


@pytest.mark.parametrize(
    "param",
    ["dn_organization", "dn_org_unit", "dn_city", "dn_state", "dn_country", "default_category"],
)
def test_optional_form_params_are_not_required(param):
    """Необязательное поле не должно быть Form(...).

    Проверяется именно сигнатура, потому что ошибка живёт там, а не в
    валидаторе: FastAPI отвечает 422 ещё до вызова тела функции, и до
    SettingsError дело не доходит. Внешне это выглядит как «форма не
    сохраняется вообще», причём падают и поля, к DN отношения не имеющие.
    """
    field = inspect.signature(pages.save_settings).parameters[param].default

    # Именно is_required(): Form(...) кладёт в default не Ellipsis, а
    # PydanticUndefined, и сравнение с Ellipsis прошло бы для обоих случаев
    assert not field.is_required(), f"{param} обязателен, хотя пустое значение допустимо"


@pytest.mark.parametrize(
    "param",
    ["show_version_field", "show_icon_fields", "show_category_field", "show_keystore_fields"],
)
def test_checkbox_params_default_to_false(param):
    """Снятый чекбокс браузер не отправляет вообще, поэтому «не пришло»
    обязано читаться как «выключено», а не как ошибка запроса."""
    default = inspect.signature(pages.save_settings).parameters[param].default

    assert default.default is False


# --- разметка поиска -------------------------------------------------------- #


def _render_dashboard(projects) -> str:
    return templates.get_template("dashboard.html").render(
        projects=projects, jobs=[], query="", queue_backend="inline"
    )


def test_search_haystack_is_lowercased():
    """Фильтр в браузере сравнивает с уже приведённым к нижнему регистру
    запросом, поэтому регистр снимается на сервере — иначе поиск «RND»
    не нашёл бы ничего."""
    html = _render_dashboard([Project(id=1, key="App_291", name="Baby Care", package_name="Com.X")])

    assert 'data-search="app_291 baby care com.x"' in html


def test_search_haystack_covers_key_name_and_package():
    html = _render_dashboard(
        [Project(id=1, key="water", name="Water Reminder", package_name="io.water.remind")]
    )
    haystack = re.search(r'data-search="([^"]*)"', html).group(1)

    assert "water" in haystack
    assert "water reminder" in haystack
    assert "io.water.remind" in haystack


def test_search_haystack_excludes_status_and_version():
    """В стог не должны попадать статус и версия: иначе запрос «draft»
    молча выбирал бы все черновики, а «1.0» — вообще всё."""
    project = Project(id=1, key="app", name="App", package_name="com.app", version_name="1.0.0")
    haystack = re.search(r'data-search="([^"]*)"', _render_dashboard([project])).group(1)

    assert "1.0.0" not in haystack
    assert "draft" not in haystack
