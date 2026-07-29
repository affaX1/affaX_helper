"""Доступ к секретам через внешнее хранилище (ТЗ §27.1, §12.2).

Секреты — пароли Google-аккаунтов, TOTP seed и резервные коды — не хранятся в
основной базе. В базе лежит только ссылка вида `vault://accounts/12/totp`, а
значение достаётся отсюда.

Реализация подключаемая. По умолчанию работает локальный провайдер на том же
Fernet, что и остальные секреты: он не даёт свойств настоящего Vault
(ротация мастер-ключа, аудит на стороне хранилища, разделение доступа), и
скрывать это нельзя — `is_external` честно возвращает False, а `/health`
показывает, какой провайдер включён.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from functools import lru_cache
from pathlib import Path

from packages.core.settings import get_settings

REF_SCHEME = "vault://"


class VaultError(RuntimeError):
    pass


class SecretNotFound(VaultError):
    pass


def is_vault_ref(value: str | None) -> bool:
    return bool(value) and value.startswith(REF_SCHEME)


def make_ref(*parts: str | int) -> str:
    return REF_SCHEME + "/".join(str(p).strip("/") for p in parts)


class VaultProvider(ABC):
    """Контракт хранилища секретов."""

    name: str = "abstract"

    @property
    def is_external(self) -> bool:
        """Настоящее ли это внешнее хранилище.

        Локальный файл внешним не является: мастер-ключ тот же, что у
        приложения, и компрометация сервера означает компрометацию секретов.
        §27.1 требует именно отдельного хранилища, и подменять его локальным
        файлом молча — значит считать требование выполненным, когда оно нет.
        """
        return False

    @abstractmethod
    async def read(self, ref: str) -> dict: ...

    @abstractmethod
    async def write(self, ref: str, payload: dict) -> None: ...

    @abstractmethod
    async def delete(self, ref: str) -> None: ...


class LocalFernetVault(VaultProvider):
    """Локальное хранилище на файловой системе, зашифрованное Fernet.

    Годится для разработки и для установок, где отдельный Vault ещё не
    поднят. В проде §27.1 требует внешнего хранилища — при `env=prod` и этом
    провайдере приложение пишет предупреждение в лог при старте.
    """

    name = "local-fernet"

    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, ref: str) -> Path:
        if not is_vault_ref(ref):
            raise VaultError(f"Не ссылка на хранилище: {ref!r}")
        # Путь строится из нормализованных сегментов: «..» в ссылке не должен
        # выводить за пределы каталога хранилища
        parts = [p for p in ref[len(REF_SCHEME) :].split("/") if p not in ("", ".", "..")]
        if not parts:
            raise VaultError(f"Пустая ссылка: {ref!r}")
        return self._root.joinpath(*parts).with_suffix(".secret")

    async def read(self, ref: str) -> dict:
        from packages.core import crypto

        path = self._path(ref)
        if not path.is_file():
            raise SecretNotFound(f"Секрет не найден: {ref}")
        return json.loads(crypto.decrypt(path.read_bytes()))

    async def write(self, ref: str, payload: dict) -> None:
        from packages.core import crypto

        path = self._path(ref)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(crypto.encrypt(json.dumps(payload, ensure_ascii=False)))
        path.chmod(0o600)

    async def delete(self, ref: str) -> None:
        self._path(ref).unlink(missing_ok=True)


class NullVault(VaultProvider):
    """Хранилище выключено.

    Любое обращение — ошибка с внятным текстом, а не тихий None: секрет,
    которого «как бы нет», приводит к падению глубже по стеку и без указания
    причины.
    """

    name = "disabled"

    async def read(self, ref: str) -> dict:
        raise VaultError(
            "Хранилище секретов не настроено: задайте VAULT_BACKEND и VAULT_PATH"
        )

    async def write(self, ref: str, payload: dict) -> None:
        raise VaultError("Хранилище секретов не настроено")

    async def delete(self, ref: str) -> None:
        raise VaultError("Хранилище секретов не настроено")


@lru_cache
def get_vault() -> VaultProvider:
    settings = get_settings()
    backend = (settings.vault_backend or "local").lower()

    if backend in ("none", "off", "disabled"):
        return NullVault()
    if backend == "local":
        return LocalFernetVault(Path(settings.vault_path))
    raise VaultError(
        f"Неизвестный VAULT_BACKEND={backend!r}. Поддерживается local и none; "
        "HashiCorp Vault и облачный KMS подключаются реализацией VaultProvider."
    )


def warn_if_not_external() -> str | None:
    """Сообщение для лога при старте, если в проде нет внешнего хранилища."""
    settings = get_settings()
    vault = get_vault()
    if settings.is_prod and not vault.is_external:
        return (
            f"Хранилище секретов «{vault.name}» не является внешним. §27.1 требует "
            "отдельного Secret Vault: компрометация сервера сейчас означает "
            "компрометацию секретов Google-аккаунтов."
        )
    return None
