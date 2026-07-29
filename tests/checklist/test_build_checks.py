"""Постсборочные проверки §15.5.

Ключевое отличие от §13.4 и §17.5: часть проверок невыполнима в контейнере
сборки (установка на устройство, smoke-тест). Они возвращают `unknown` и
уровень warning — пропущенная проверка ничего не подтверждает, но и
блокировать из-за отсутствия устройства нечестно.
"""

from __future__ import annotations

import pytest

from packages.checklist import BuildOutcome, Level, Outcome, Verdict
from packages.checklist import run_build_checks as run
from packages.checklist.build import DEFAULT_FORBIDDEN_PERMISSIONS, NON_PRODUCTION_MARKERS


def outcome(**overrides) -> BuildOutcome:
    values = {
        "exit_code": 0,
        "artifact_exists": True,
        "artifact_readable": True,
        "package_name_actual": "com.affax.tales",
        "package_name_expected": "com.affax.tales",
        "version_code_actual": 5,
        "version_code_expected": 5,
        "version_name_actual": "1.0.0",
        "version_name_expected": "1.0.0",
        "signing_fingerprint_actual": "ab:cd",
        "signing_fingerprint_expected": "AB:CD",
        "target_sdk_actual": 34,
        "target_sdk_required": 34,
        "permissions": ["android.permission.INTERNET"],
        "debuggable": False,
        "endpoints": ["https://api.example.com"],
        "icons_generated": True,
        "install_verified": True,
        "smoke_test_passed": True,
    }
    values.update(overrides)
    return BuildOutcome(**values)


def result(report, code):
    return next(r for r in report.results if r.code == code)


def test_all_twelve_checks_run():
    assert len(run(outcome()).results) == 12


def test_good_build_is_ready():
    assert run(outcome()).outcome is Outcome.ready


def test_nonzero_exit_code_fails():
    assert result(run(outcome(exit_code=1)), "artifact_readable").verdict is Verdict.failed


def test_missing_artifact_fails():
    assert result(run(outcome(artifact_exists=False)), "artifact_readable").blocks


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("package_name_actual", "com.other.app", "package_name"),
        ("version_code_actual", 4, "version_code"),
        ("version_name_actual", "0.9.0", "version_name"),
    ],
)
def test_metadata_mismatch_fails(field, value, code):
    assert result(run(outcome(**{field: value})), code).blocks


def test_fingerprint_comparison_ignores_case():
    """Отпечаток печатают то в верхнем, то в нижнем регистре — это не
    расхождение."""
    assert result(run(outcome()), "signature").passed


def test_wrong_signature_fails():
    report = run(outcome(signing_fingerprint_actual="FF:EE"))
    assert result(report, "signature").blocks


def test_low_target_sdk_fails():
    assert result(run(outcome(target_sdk_actual=30)), "target_sdk").blocks


@pytest.mark.parametrize("permission", sorted(DEFAULT_FORBIDDEN_PERMISSIONS)[:3])
def test_forbidden_permission_fails(permission):
    report = run(outcome(permissions=["android.permission.INTERNET", permission]))
    assert result(report, "permissions").blocks


def test_debuggable_build_fails():
    assert result(run(outcome(debuggable=True)), "debug_disabled").blocks


@pytest.mark.parametrize("endpoint", [f"https://{m}service" for m in NON_PRODUCTION_MARKERS])
def test_non_production_endpoint_fails(endpoint):
    """`10.0.2.2` — хост машины из эмулятора: строка, работающая только в
    разработке."""
    assert result(run(outcome(endpoints=[endpoint])), "production_endpoints").blocks


def test_missing_icons_fails():
    assert result(run(outcome(icons_generated=False)), "icons_generated").blocks


def test_unknown_values_do_not_pass_silently():
    """Непрочитанный package name — это не «совпал»."""
    check = result(run(outcome(package_name_actual=None)), "package_name")
    assert check.verdict is Verdict.unknown
    assert check.blocks


def test_install_check_is_warning_when_no_device():
    """Пропущенная из-за отсутствия устройства проверка не блокирует, но и
    не считается пройденной."""
    check = result(run(outcome(install_verified=None)), "installs")
    assert check.level is Level.warning
    assert check.verdict is Verdict.unknown
    assert not check.blocks


def test_failed_install_blocks():
    assert result(run(outcome(install_verified=False)), "installs").blocks


def test_smoke_test_skipped_is_warning():
    check = result(run(outcome(smoke_test_passed=None)), "smoke_test")
    assert check.level is Level.warning
    assert not check.blocks


def test_build_without_device_is_warning_not_blocked():
    report = run(outcome(install_verified=None, smoke_test_passed=None))
    assert report.outcome is Outcome.warning
