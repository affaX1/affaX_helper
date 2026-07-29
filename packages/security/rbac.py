"""Матрица прав доступа по ролям (ТЗ §5.4a).

Матрица описана данными, а не разбросанными по коду `if role == ...`: ТЗ
задаёт её таблицей, и таблицей же она должна проверяться — иначе расхождение
между документом и поведением обнаруживается только на проде.

Клетки таблицы бывают не только «да/нет»: разработчик видит Developer Accounts
«ограничено своими проектами», аудитор — «только просмотр метаданных»
документов. Поэтому проверка возвращает не bool, а уровень доступа: вызывающий
код обязан явно решить, что делать с ограниченным доступом, и не может
случайно принять его за полный.
"""

from __future__ import annotations

import enum

from packages.db.models import UserRole


class Access(str, enum.Enum):
    """Уровень доступа к действию."""

    none = "none"
    full = "full"

    own = "own"
    """Только объекты, где пользователь — владелец или ответственный
    (в ТЗ: «ограничено своими проектами», «ограничено ролью ответственный»)."""

    metadata_only = "metadata_only"
    """Видны поля карточки, но не содержимое файла. Для аудитора: проверить
    факт наличия документа можно, прочитать паспорт — нет."""

    limited = "limited"
    """Часть настроек. У admin в ТЗ Settings помечены «ограничено»: менять
    пороги дашборда можно, трогать параметры безопасности — нет."""

    def __bool__(self) -> bool:
        return self is not Access.none


class Permission(str, enum.Enum):
    """Строки матрицы §5.4a."""

    registry_view = "registry.view"
    """Companies, People, Phones, Payment Methods — просмотр."""
    registry_edit = "registry.edit"

    developer_accounts_view = "developer_accounts.view"
    developer_accounts_transition = "developer_accounts.transition"

    verifications_submit = "verifications.submit"
    """Запуск и отправка Verification Cases."""

    applications_view = "applications.view"
    """Карточки приложений и проектов сборки.

    Отдельная строка, которой нет в таблице §5.4a: там перечислены Developer
    Accounts и «Applications, Builds — создание и запуск сборок», но не
    просмотр приложений. Взять для него права от Developer Accounts нельзя —
    у оператора там полный доступ, а в карточке проекта лежит пароль ключа
    подписи, то есть возможность выложить чужое обновление в Play. Поэтому
    оператор и разработчик видят свои проекты, а роли, существующие ради
    надзора, — все.
    """

    applications_build = "applications.build"
    """Applications, Builds — создание и запуск сборок."""

    publishing_submit = "publishing.submit"

    sensitive_read = "sensitive.read"
    """Просмотр и скачивание документов личности и keystore."""

    settings_manage = "settings.manage"
    users_manage = "users.manage"

    audit_view = "audit.view"
    audit_export = "audit.export"

    analytics_view = "analytics.view"


_F = Access.full
_N = Access.none
_O = Access.own
_M = Access.metadata_only
_L = Access.limited

GRANTS: dict[UserRole, dict[Permission, Access]] = {
    UserRole.super_admin: dict.fromkeys(Permission, _F),
    UserRole.admin: {
        Permission.applications_view: _F,
        Permission.registry_view: _F,
        Permission.registry_edit: _F,
        Permission.developer_accounts_view: _F,
        Permission.developer_accounts_transition: _F,
        Permission.verifications_submit: _F,
        Permission.applications_build: _F,
        Permission.publishing_submit: _F,
        Permission.sensitive_read: _F,
        Permission.settings_manage: _L,
        Permission.users_manage: _N,
        Permission.audit_view: _F,
        Permission.audit_export: _F,
        Permission.analytics_view: _F,
    },
    UserRole.operator: {
        Permission.applications_view: _O,
        Permission.registry_view: _F,
        Permission.registry_edit: _F,
        Permission.developer_accounts_view: _F,
        Permission.developer_accounts_transition: _F,
        Permission.verifications_submit: _F,
        Permission.applications_build: _F,
        Permission.publishing_submit: _O,
        Permission.sensitive_read: _O,
        Permission.settings_manage: _N,
        Permission.users_manage: _N,
        Permission.audit_view: _N,
        Permission.audit_export: _N,
        Permission.analytics_view: _F,
    },
    UserRole.developer: {
        Permission.applications_view: _O,
        Permission.registry_view: _N,
        Permission.registry_edit: _N,
        Permission.developer_accounts_view: _O,
        Permission.developer_accounts_transition: _N,
        Permission.verifications_submit: _N,
        Permission.applications_build: _F,
        Permission.publishing_submit: _N,
        Permission.sensitive_read: _N,
        Permission.settings_manage: _N,
        Permission.users_manage: _N,
        Permission.audit_view: _N,
        Permission.audit_export: _N,
        Permission.analytics_view: _O,
    },
    UserRole.auditor: {
        Permission.applications_view: _F,
        Permission.registry_view: _F,
        Permission.registry_edit: _N,
        Permission.developer_accounts_view: _F,
        Permission.developer_accounts_transition: _N,
        Permission.verifications_submit: _N,
        Permission.applications_build: _N,
        Permission.publishing_submit: _N,
        Permission.sensitive_read: _M,
        Permission.settings_manage: _N,
        Permission.users_manage: _N,
        Permission.audit_view: _F,
        Permission.audit_export: _F,
        Permission.analytics_view: _F,
    },
    UserRole.viewer: {
        Permission.applications_view: _F,
        Permission.registry_view: _F,
        Permission.registry_edit: _N,
        Permission.developer_accounts_view: _F,
        Permission.developer_accounts_transition: _N,
        Permission.verifications_submit: _N,
        Permission.applications_build: _N,
        Permission.publishing_submit: _N,
        Permission.sensitive_read: _N,
        Permission.settings_manage: _N,
        Permission.users_manage: _N,
        Permission.audit_view: _N,
        Permission.audit_export: _N,
        Permission.analytics_view: _F,
    },
}


class PermissionDenied(Exception):
    """Роли не хватает прав. Ловится слоем API и превращается в 403."""

    def __init__(self, permission: Permission, role: UserRole) -> None:
        self.permission = permission
        self.role = role
        super().__init__(f"Роль {role.value} не имеет права {permission.value}")


def access_for(role: UserRole | None, permission: Permission) -> Access:
    """Уровень доступа роли к действию.

    Неизвестная роль и отсутствие пользователя дают `none`: новая роль,
    забытая в матрице, должна закрывать доступ, а не открывать его.
    """
    if role is None:
        return Access.none
    return GRANTS.get(role, {}).get(permission, Access.none)


def allows(role: UserRole | None, permission: Permission) -> bool:
    """Есть ли хоть какой-то доступ. Для скрытия пунктов меню.

    Интерфейс скрывает недоступное, но защитой не является (ТЗ §5.4a):
    решение принимает `require` на сервере.
    """
    return bool(access_for(role, permission))


def require(role: UserRole | None, permission: Permission) -> Access:
    """Проверить право и вернуть его уровень, иначе исключение.

    Возвращаемый уровень обязателен к использованию там, где матрица знает
    ограниченный доступ: `own` без последующей фильтрации по владельцу
    равносилен полному доступу.
    """
    access = access_for(role, permission)
    if not access:
        raise PermissionDenied(permission, role or UserRole.viewer)
    return access
