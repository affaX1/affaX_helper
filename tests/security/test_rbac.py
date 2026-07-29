"""Матрица прав §5.4a.

Тесты проверяют не «работает ли проверка», а то, что запрещённое остаётся
запрещённым. Матрица — данные, и опечатка в одной клетке молча открывает
доступ к паролям подписи или к документам личности; поймать это можно только
здесь.
"""

from __future__ import annotations

import pytest

from packages.db.models import UserRole
from packages.security import Access, Permission, PermissionDenied, access_for, allows, require


def test_every_role_covers_every_permission():
    """Забытое право читается как `none`, но забыть его всё равно нельзя:
    молчаливый отказ в новом модуле выглядит как поломка, а не как решение."""
    for role in UserRole:
        missing = [p.value for p in Permission if p not in GRANTS_FOR(role)]
        assert not missing, f"{role.value}: не описаны права {missing}"


def GRANTS_FOR(role: UserRole) -> dict:
    from packages.security.rbac import GRANTS

    return GRANTS[role]


def test_super_admin_can_do_everything():
    for permission in Permission:
        assert access_for(UserRole.super_admin, permission) is Access.full


def test_only_super_admin_manages_users():
    """§5.4a: строка «Users — управление ролями» отмечена только у super_admin.
    Иначе admin выдаёт себе super_admin и матрица перестаёт что-либо значить."""
    for role in UserRole:
        if role is UserRole.super_admin:
            continue
        assert not allows(role, Permission.users_manage)


@pytest.mark.parametrize(
    "role",
    [UserRole.developer, UserRole.viewer],
)
def test_roles_without_sensitive_access(role):
    """Разработчик и наблюдатель не получают документы личности и keystore."""
    assert access_for(role, Permission.sensitive_read) is Access.none


def test_auditor_sees_only_metadata_of_documents():
    """§5.4a: у аудитора «только просмотр метаданных». Полный доступ означал
    бы, что проверяющий может выгрузить паспорта, которые проверяет."""
    assert access_for(UserRole.auditor, Permission.sensitive_read) is Access.metadata_only


def test_auditor_cannot_change_anything():
    for permission in (
        Permission.registry_edit,
        Permission.developer_accounts_transition,
        Permission.verifications_submit,
        Permission.publishing_submit,
        Permission.applications_build,
        Permission.settings_manage,
    ):
        assert not allows(UserRole.auditor, permission)


def test_viewer_cannot_read_audit_log():
    """Журнал доступен super_admin, admin и auditor (§5.4a)."""
    assert not allows(UserRole.viewer, Permission.audit_view)
    assert not allows(UserRole.operator, Permission.audit_view)
    assert allows(UserRole.auditor, Permission.audit_view)


def test_developer_is_limited_to_own_projects():
    assert access_for(UserRole.developer, Permission.applications_view) is Access.own
    assert access_for(UserRole.developer, Permission.analytics_view) is Access.own


def test_operator_publishing_is_limited_to_responsible():
    """§5.4a: у оператора отправка публикации «ограничено ролью ответственный»."""
    assert access_for(UserRole.operator, Permission.publishing_submit) is Access.own


def test_admin_settings_are_limited():
    assert access_for(UserRole.admin, Permission.settings_manage) is Access.limited


def test_unknown_role_gets_nothing():
    """Новая роль, забытая в матрице, должна закрывать доступ, а не открывать."""
    assert access_for(None, Permission.registry_view) is Access.none


def test_require_raises_and_names_the_permission():
    with pytest.raises(PermissionDenied) as exc:
        require(UserRole.viewer, Permission.registry_edit)

    assert exc.value.permission is Permission.registry_edit
    assert exc.value.role is UserRole.viewer


def test_require_returns_level_for_limited_access():
    """Уровень возвращается, а не проглатывается: `own` без фильтрации по
    владельцу равносилен полному доступу."""
    assert require(UserRole.developer, Permission.applications_view) is Access.own


def test_none_is_falsy_and_others_are_truthy():
    assert not Access.none
    assert Access.full and Access.own and Access.metadata_only and Access.limited
