"""Тесты шифрования секретов."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from packages.core import crypto
from packages.core.settings import get_settings


@pytest.fixture(autouse=True)
def _master_key(monkeypatch):
    """Подставить рабочий мастер-ключ и сбросить кэши lru_cache."""
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("SECRET_KEY_MASTER", key)
    get_settings.cache_clear()
    crypto._fernet.cache_clear()
    yield
    get_settings.cache_clear()
    crypto._fernet.cache_clear()


def test_roundtrip():
    secret = "s3cr3t-store-password"
    assert crypto.decrypt(crypto.encrypt(secret)) == secret


def test_ciphertext_differs_between_calls():
    """Fernet подмешивает случайный IV — одинаковый пароль даёт разный шифротекст.
    Иначе по совпадению шифротекстов было бы видно, что у двух проектов один пароль."""
    a = crypto.encrypt("same-password")
    b = crypto.encrypt("same-password")
    assert a != b
    assert crypto.decrypt(a) == crypto.decrypt(b) == "same-password"


def test_plaintext_never_appears_in_ciphertext():
    secret = "recognizable-password-string"
    assert secret.encode() not in crypto.encrypt(secret)


def test_decrypt_with_wrong_key_fails_loudly(monkeypatch):
    ciphertext = crypto.encrypt("value")
    monkeypatch.setenv("SECRET_KEY_MASTER", Fernet.generate_key().decode())
    get_settings.cache_clear()
    crypto._fernet.cache_clear()
    with pytest.raises(crypto.SecretsError, match="не тот"):
        crypto.decrypt(ciphertext)


def test_tampered_ciphertext_is_rejected():
    """Fernet аутентифицирует данные: подмена байта не расшифруется молча."""
    ciphertext = bytearray(crypto.encrypt("value"))
    ciphertext[-1] ^= 0xFF
    with pytest.raises(crypto.SecretsError):
        crypto.decrypt(bytes(ciphertext))


def test_missing_master_key_gives_actionable_error(monkeypatch):
    monkeypatch.setenv("SECRET_KEY_MASTER", "")
    get_settings.cache_clear()
    crypto._fernet.cache_clear()
    with pytest.raises(crypto.SecretsError, match="Fernet.generate_key"):
        crypto.encrypt("value")


@pytest.mark.parametrize(
    ("secret", "expected"),
    [
        ("p4ssw0rd", "p4****rd"),
        ("abc", "***"),
        ("", ""),
    ],
)
def test_mask(secret, expected):
    assert crypto.mask(secret) == expected
