"""Тесты Keystore Service. Вызывают настоящий keytool — это интеграционные тесты,
и они должны быть настоящими: генерация ключа подписи слишком критична, чтобы
проверять её моками.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("SECRET_KEY_MASTER", "")

from packages.core.keystore import service  # noqa: E402


def test_build_dname_escapes_commas():
    # Запятая в названии приложения без экранирования разорвёт DN на лишние поля
    dname = service.build_dname("Baby Care, Pro")
    assert "CN=Baby Care\\, Pro" in dname
    assert dname.endswith("C=UZ")


def test_build_dname_falls_back_on_empty_name():
    assert "CN=App" in service.build_dname("   ")


def test_generate_password_is_random():
    assert service.generate_password() != service.generate_password()


def test_generate_creates_usable_keystore(tmp_path: Path):
    result = service.generate(
        "affax_apps99",
        "Test App",
        keystore_dir=tmp_path,
    )

    assert result.path.exists()
    assert result.path.name == "affax_apps99.jks"
    # Ключ подписи не должен читаться никем кроме владельца процесса
    assert oct(result.path.stat().st_mode)[-3:] == "600"

    assert result.alias == "upload"
    # keytool отдаёт SHA-256 как 32 байта через двоеточие
    assert len(result.sha256_fingerprint.split(":")) == 32
    assert result.valid_until is not None
    # 30 лет от сегодня
    assert result.valid_until.year >= 2050


def test_generated_key_is_actually_readable_for_signing(tmp_path: Path):
    """Регрессия: PKCS12 игнорирует отдельный -keypass и приравнивает его к
    паролю хранилища. Раньше мы генерировали два разных пароля, писали их в
    key.properties, и Gradle падал на подписи с «Get Key failed: Given final
    block not properly padded» — уже после нескольких минут сборки.

    Открыть хранилище мало: нужно убедиться, что приватный ключ читается
    именно тем паролем, который уедет в key.properties.
    """
    result = service.generate("affax_apps96", "Signable", keystore_dir=tmp_path)

    assert service.verify_key_readable(
        result.path, result.store_password, result.key_password, result.alias
    ), "Приватный ключ не читается своим key password — сборка упадёт на подписи"


def test_pkcs12_uses_one_password_for_store_and_key(tmp_path: Path):
    """Это и есть инвариант, защищающий от ловушки PKCS12.

    Проверить «неправильный key password отвергается» невозможно: keytool
    для PKCS12 игнорирует -keypass и при чтении тоже, всегда используя пароль
    хранилища. Поэтому единственная надёжная гарантия — генерировать один
    пароль на оба поля, чтобы key.properties совпадал с реальностью.
    """
    result = service.generate("affax_apps95", "Signable", keystore_dir=tmp_path)
    assert result.store_password == result.key_password


def test_generated_password_is_short_and_readable(tmp_path: Path):
    password = service.generate_password()
    assert len(password) == service.DEFAULT_PASSWORD_LENGTH
    # Символы, которые легко перепутать при чтении глазами, исключены
    assert not set(password) & set("0O1lI")


def test_password_length_is_floored_at_java_minimum():
    assert len(service.generate_password(2)) == service.MIN_PASSWORD_LENGTH


def test_user_password_is_used_as_given(tmp_path: Path):
    result = service.generate(
        "affax_apps94", "Custom", keystore_dir=tmp_path, password="mypass123"
    )
    assert result.store_password == "mypass123"
    assert result.key_password == "mypass123"
    assert service.verify_password(result.path, "mypass123")


def test_short_user_password_is_rejected_before_keytool(tmp_path: Path):
    """Java требует минимум 6 символов; лучше сказать это сразу, чем ловить
    невнятную ошибку keytool."""
    with pytest.raises(service.KeystoreError, match="6 символов"):
        service.generate("affax_apps93", "Short", keystore_dir=tmp_path, password="abc")


def test_generate_refuses_to_overwrite(tmp_path: Path):
    service.generate("affax_apps98", "First", keystore_dir=tmp_path)
    with pytest.raises(service.KeystoreError, match="уже существует"):
        service.generate("affax_apps98", "Second", keystore_dir=tmp_path)


def test_verify_password_accepts_correct_and_rejects_wrong(tmp_path: Path):
    result = service.generate("affax_apps97", "Verify Me", keystore_dir=tmp_path)
    assert service.verify_password(result.path, result.store_password) is True
    assert service.verify_password(result.path, "definitely-wrong") is False


def test_keytool_errors_never_leak_the_password(tmp_path: Path):
    """Если keytool падает, пароль не должен оказаться в тексте исключения —
    иначе он попадёт в лог задачи и в сообщение пользователю."""
    secret = "super-secret-password-value"
    missing = tmp_path / "does-not-exist.jks"
    with pytest.raises(service.KeystoreError) as exc_info:
        service.inspect(missing, secret)
    assert secret not in str(exc_info.value)


def test_write_key_properties_has_restrictive_permissions(tmp_path: Path):
    path = service.write_key_properties(
        tmp_path / "android",
        store_password="storepass",
        key_password="keypass",
        alias="upload",
    )
    assert oct(path.stat().st_mode)[-3:] == "600"
    assert "keyAlias=upload" in path.read_text()


def test_cleanup_removes_every_piece_of_signing_material(tmp_path: Path):
    """Прямая проверка исправления утечки v1: после очистки в проекте не должно
    остаться ни .jks, ни key.properties — иначе они уедут в архив исходников."""
    project = tmp_path / "project"
    app_dir = project / "android" / "app"
    app_dir.mkdir(parents=True)
    (project / "android" / "key.properties").write_text("storePassword=leak")
    (app_dir / "upload-keystore.jks").write_bytes(b"fake-key")
    (app_dir / "extra.p12").write_bytes(b"another-key")

    removed = service.cleanup_signing_material(project)

    assert len(removed) == 3
    assert not (project / "android" / "key.properties").exists()
    assert not (app_dir / "upload-keystore.jks").exists()
    assert not (app_dir / "extra.p12").exists()
    # Ничего похожего на ключ не осталось нигде в дереве
    assert list(project.rglob("*.jks")) == []
    assert list(project.rglob("*.p12")) == []
    assert list(project.rglob("key.properties")) == []


def test_cleanup_is_safe_on_project_without_android(tmp_path: Path):
    project = tmp_path / "empty"
    project.mkdir()
    assert service.cleanup_signing_material(project) == []
