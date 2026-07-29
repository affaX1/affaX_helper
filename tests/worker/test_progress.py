"""Тесты маскирования секретов в логах задач.

Лог задачи читает пользователь в боте и в админке — пароль подписи не должен
туда попадать ни при каких обстоятельствах.
"""

from __future__ import annotations

import pytest

from apps.worker.progress import scrub


@pytest.mark.parametrize(
    "line",
    [
        "storePassword=hunter2-real-password",
        "keyPassword: hunter2-real-password",
        "storepass=hunter2-real-password",
        "keytool -genkeypair -storepass hunter2-real-password -alias upload",
        "keytool -list -keypass hunter2-real-password",
        "ANTHROPIC_API_KEY=hunter2-real-password",
        "token: hunter2-real-password",
        "client_secret = hunter2-real-password",
    ],
)
def test_secrets_never_survive_scrub(line: str):
    assert "hunter2-real-password" not in scrub(line)


def test_ordinary_output_is_untouched():
    line = "Running Gradle task 'assembleRelease'... 42.3s"
    assert scrub(line) == line


def test_gradle_paths_are_not_mangled():
    line = "> Task :app:packageRelease UP-TO-DATE"
    assert scrub(line) == line


def test_multiple_secrets_in_one_line():
    result = scrub("storePassword=aaa keyPassword=bbb")
    assert "aaa" not in result
    assert "bbb" not in result
