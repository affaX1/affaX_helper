"""Проверки после сборки (ТЗ §15.5).

Двенадцать пунктов списка. В отличие от §13.4 и §17.5, здесь проверяется не
согласованность данных, а сам собранный файл — поэтому часть проверок
требует доступа к артефакту, а часть выполнима только на устройстве.

Проверка, которую нельзя выполнить в текущем окружении, возвращает `skipped`,
а не `passed`. Разница принципиальная: пропущенная проверка ничего не
подтверждает, и pre-publish checklist §17.5 обязан это видеть.
"""

from __future__ import annotations

from dataclasses import dataclass

from packages.checklist.core import CheckReport, CheckResult, Level, Verdict


@dataclass
class BuildOutcome:
    """Что известно про завершившуюся сборку."""

    exit_code: int | None = None
    artifact_exists: bool = False
    artifact_readable: bool = False
    package_name_actual: str | None = None
    package_name_expected: str | None = None
    version_code_actual: int | None = None
    version_code_expected: int | None = None
    version_name_actual: str | None = None
    version_name_expected: str | None = None
    signing_fingerprint_actual: str | None = None
    signing_fingerprint_expected: str | None = None
    target_sdk_actual: int | None = None
    target_sdk_required: int | None = None
    permissions: list[str] | None = None
    forbidden_permissions: set[str] | None = None
    debuggable: bool | None = None
    endpoints: list[str] | None = None
    icons_generated: bool | None = None
    install_verified: bool | None = None
    smoke_test_passed: bool | None = None


DEFAULT_FORBIDDEN_PERMISSIONS = frozenset(
    {
        "android.permission.REQUEST_INSTALL_PACKAGES",
        "android.permission.QUERY_ALL_PACKAGES",
        "android.permission.READ_SMS",
        "android.permission.RECEIVE_SMS",
        "android.permission.SEND_SMS",
        "android.permission.READ_CALL_LOG",
        "android.permission.WRITE_CALL_LOG",
        "android.permission.MANAGE_EXTERNAL_STORAGE",
    }
)
"""Разрешения, требующие отдельного обоснования в Play Console. Наличие
любого из них без декларации — почти гарантированный отказ, а узнать об этом
после загрузки дороже, чем до неё."""

NON_PRODUCTION_MARKERS = ("localhost", "127.0.0.1", "10.0.2.2", "ngrok.io", "test.", "staging.")
"""Адреса, которых не должно быть в релизной сборке. `10.0.2.2` — это хост
машины из эмулятора Android: строка, которая работает только в разработке."""


def run(outcome: BuildOutcome) -> CheckReport:
    """Выполнить двенадцать проверок §15.5."""
    return CheckReport(
        [
            _artifact_readable(outcome),
            _package_name(outcome),
            _version_code(outcome),
            _version_name(outcome),
            _signature(outcome),
            _target_sdk(outcome),
            _forbidden_permissions(outcome),
            _debug_disabled(outcome),
            _production_endpoints(outcome),
            _icons(outcome),
            _installs(outcome),
            _smoke_test(outcome),
        ]
    )


def _result(code: str, verdict: Verdict, message: str, expected=None, actual=None) -> CheckResult:
    return CheckResult(code, Level.critical, verdict, message)


def _compare(code: str, expected, actual, label: str) -> CheckResult:
    if expected is None or actual is None:
        return _result(code, Verdict.unknown, f"{label}: нечего сравнить")
    if expected != actual:
        return _result(code, Verdict.failed, f"{label}: ожидалось {expected}, получено {actual}")
    return _result(code, Verdict.passed, f"{label} совпадает: {actual}")


def _artifact_readable(o: BuildOutcome) -> CheckResult:
    code = "artifact_readable"
    if o.exit_code not in (0, None):
        return _result(code, Verdict.failed, f"Сборка завершилась с кодом {o.exit_code}")
    if not o.artifact_exists:
        return _result(code, Verdict.failed, "Файл сборки не найден")
    if not o.artifact_readable:
        return _result(code, Verdict.failed, "Файл сборки не читается")
    return _result(code, Verdict.passed, "Файл сборки существует и читается")


def _package_name(o: BuildOutcome) -> CheckResult:
    return _compare("package_name", o.package_name_expected, o.package_name_actual, "Package name")


def _version_code(o: BuildOutcome) -> CheckResult:
    return _compare("version_code", o.version_code_expected, o.version_code_actual, "versionCode")


def _version_name(o: BuildOutcome) -> CheckResult:
    return _compare("version_name", o.version_name_expected, o.version_name_actual, "versionName")


def _signature(o: BuildOutcome) -> CheckResult:
    code = "signature"
    if o.signing_fingerprint_expected is None or o.signing_fingerprint_actual is None:
        return _result(code, Verdict.unknown, "Отпечаток подписи неизвестен")
    if o.signing_fingerprint_expected.lower() != o.signing_fingerprint_actual.lower():
        return _result(
            code,
            Verdict.failed,
            "Сборка подписана не назначенным ключом — обновление в Play не пройдёт",
        )
    return _result(code, Verdict.passed, "Подпись соответствует назначенному ключу")


def _target_sdk(o: BuildOutcome) -> CheckResult:
    code = "target_sdk"
    if o.target_sdk_actual is None or o.target_sdk_required is None:
        return _result(code, Verdict.unknown, "target SDK неизвестен")
    if o.target_sdk_actual < o.target_sdk_required:
        return _result(
            code,
            Verdict.failed,
            f"target SDK {o.target_sdk_actual} ниже требуемого {o.target_sdk_required}",
        )
    return _result(code, Verdict.passed, f"target SDK {o.target_sdk_actual}")


def _forbidden_permissions(o: BuildOutcome) -> CheckResult:
    code = "permissions"
    if o.permissions is None:
        return _result(code, Verdict.unknown, "Список разрешений не прочитан")
    forbidden = set(o.forbidden_permissions or DEFAULT_FORBIDDEN_PERMISSIONS)
    found = sorted(set(o.permissions) & forbidden)
    if found:
        return _result(
            code,
            Verdict.failed,
            "Разрешения, требующие отдельного обоснования: " + ", ".join(found),
        )
    return _result(code, Verdict.passed, "Запрещённых разрешений нет")


def _debug_disabled(o: BuildOutcome) -> CheckResult:
    code = "debug_disabled"
    if o.debuggable is None:
        return _result(code, Verdict.unknown, "Флаг debuggable не прочитан")
    if o.debuggable:
        return _result(code, Verdict.failed, "Сборка помечена debuggable")
    return _result(code, Verdict.passed, "Debug-режим выключен")


def _production_endpoints(o: BuildOutcome) -> CheckResult:
    code = "production_endpoints"
    if o.endpoints is None:
        return _result(code, Verdict.unknown, "Адреса окружения не проверялись")
    suspicious = sorted(
        {e for e in o.endpoints if any(marker in e.lower() for marker in NON_PRODUCTION_MARKERS)}
    )
    if suspicious:
        return _result(
            code, Verdict.failed, "Непроизводственные адреса в сборке: " + ", ".join(suspicious)
        )
    return _result(code, Verdict.passed, "Непроизводственных адресов не найдено")


def _icons(o: BuildOutcome) -> CheckResult:
    code = "icons_generated"
    if o.icons_generated is None:
        return _result(code, Verdict.unknown, "Наличие иконок не проверялось")
    if not o.icons_generated:
        return _result(code, Verdict.failed, "Иконки не сгенерированы")
    return _result(code, Verdict.passed, "Иконки на месте")


def _installs(o: BuildOutcome) -> CheckResult:
    code = "installs"
    if o.install_verified is None:
        # Установка требует устройства или эмулятора; в контейнере сборки их
        # нет. `skipped`, а не `passed` — пропущенная проверка ничего не
        # подтверждает
        return CheckResult(
            code, Level.warning, Verdict.unknown, "Установка не проверялась: нет устройства"
        )
    if not o.install_verified:
        return _result(code, Verdict.failed, "Приложение не устанавливается")
    return _result(code, Verdict.passed, "Приложение устанавливается")


def _smoke_test(o: BuildOutcome) -> CheckResult:
    code = "smoke_test"
    if o.smoke_test_passed is None:
        return CheckResult(
            code, Level.warning, Verdict.unknown, "Smoke-тест не выполнялся"
        )
    if not o.smoke_test_passed:
        return _result(code, Verdict.failed, "Smoke-тест не пройден")
    return _result(code, Verdict.passed, "Smoke-тест пройден")
