"""Права доступа и проверки, общие для API, бота и воркеров."""

from packages.security.rbac import (
    Access,
    Permission,
    PermissionDenied,
    access_for,
    allows,
    require,
)
from packages.security.vault import (
    SecretNotFound,
    VaultError,
    VaultProvider,
    get_vault,
    is_vault_ref,
    make_ref,
    warn_if_not_external,
)

__all__ = [
    "warn_if_not_external",
    "make_ref",
    "is_vault_ref",
    "get_vault",
    "VaultProvider",
    "VaultError",
    "SecretNotFound",
    "Access",
    "Permission",
    "PermissionDenied",
    "access_for",
    "allows",
    "require",
]
