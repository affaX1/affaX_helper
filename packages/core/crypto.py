"""Шифрование секретов (пароли подписи, Google refresh-токен).

Fernet = AES-128-CBC + HMAC-SHA256, аутентифицированное шифрование. Подмена
шифротекста не пройдёт молча — расшифровка выбросит InvalidToken.

Правило работы с паролями подписи во всей системе:
расшифровка допустима только внутри воркера, в момент записи key.properties,
и значение немедленно затирается после сборки. Ни в логи, ни в артефакты,
ни в API-ответы открытый пароль не попадает.
"""

from __future__ import annotations

from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from packages.core.settings import get_settings


class SecretsError(RuntimeError):
    pass


@lru_cache
def _fernet() -> Fernet:
    key = get_settings().secret_key_master
    if not key:
        raise SecretsError(
            "SECRET_KEY_MASTER не задан. Сгенерировать:\n"
            '  python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"\n'
            "и положить в .env. Копию хранить в менеджере паролей отдельно от сервера — "
            "без этого ключа пароли подписи не восстановить."
        )
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise SecretsError(f"SECRET_KEY_MASTER невалиден (нужен base64 из 32 байт): {exc}") from exc


def encrypt(plaintext: str) -> bytes:
    return _fernet().encrypt(plaintext.encode("utf-8"))


def decrypt(ciphertext: bytes) -> str:
    try:
        return _fernet().decrypt(ciphertext).decode("utf-8")
    except InvalidToken as exc:
        raise SecretsError(
            "Не удалось расшифровать секрет: мастер-ключ не тот, которым шифровали, "
            "либо данные повреждены"
        ) from exc


def mask(secret: str, visible: int = 2) -> str:
    """Для логов и UI: 'p4ssw0rd' -> 'p4****rd'. Полное значение не показывается нигде."""
    if not secret:
        return ""
    if len(secret) <= visible * 2:
        return "*" * len(secret)
    return f"{secret[:visible]}{'*' * (len(secret) - visible * 2)}{secret[-visible:]}"
