"""Applications, версии и ключи подписи (ТЗ §14–§16)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from packages import audit, validation
from packages.audit import ActorContext
from packages.core.flutter.project import PACKAGE_RE
from packages.db.models import (
    Application,
    ApplicationDeclaration,
    ApplicationLocalization,
    ApplicationStatus,
    ApplicationStoreAsset,
    ApplicationVersion,
    DataSafetyStatus,
    DeclarationKind,
    DeclarationState,
    DeveloperAccount,
    Keystore,
    Project,
    PublishingCase,
    QaStatus,
    SigningKey,
    SigningKeySource,
    SigningKeyStatus,
    StoreAssetKind,
    TargetAudience,
)
from packages.validation import ValidationError

VERSION_NAME_RE = re.compile(r"^\d+(\.\d+){1,3}$")
"""Вид 1.0.0 или 1.0.0.1. Google Play показывает version_name пользователю,
и «v1.0-beta final» в магазине выглядит именно так, как написано."""


class ApplicationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass
class ApplicationInput:
    internal_name: str
    package_name: str
    store_title: str | None = None
    project_id: int | None = None
    category: str | None = None
    subcategory: str | None = None
    target_audience: str | None = None
    content_rating: str | None = None
    has_ads: bool = False
    has_in_app_purchases: bool = False
    has_user_accounts: bool = False
    collects_personal_data: bool = False
    privacy_policy_url: str | None = None
    terms_url: str | None = None
    data_safety_status: str | None = None
    developer_account_id: int | None = None
    company_id: int | None = None
    responsible_developer_id: int | None = None


@dataclass
class VersionInput:
    version_name: str
    version_code: int | None = None
    changelog: str | None = None
    commit_hash: str | None = None
    flutter_version: str | None = None
    dart_version: str | None = None
    agp_version: str | None = None
    target_sdk: int | None = None
    min_sdk: int | None = None
    permissions: list[str] | None = None


@dataclass
class LocalizationInput:
    locale: str
    title: str
    short_description: str
    full_description: str
    release_notes: str | None = None
    privacy_policy_url: str | None = None


@dataclass
class DeclarationInput:
    kind: str
    state: str
    payload: dict | None = None
    note: str | None = None


@dataclass
class SigningKeyInput:
    package_name: str
    alias: str
    source: str
    application_id: int | None = None
    keystore_id: int | None = None
    company_id: int | None = None
    created_on: date | None = None
    valid_until: date | None = None
    sha1_fingerprint: str | None = None
    sha256_fingerprint: str | None = None
    vault_ref: str | None = None
    note: str | None = None


# Переходы статусов приложения (§14.2). Свободные внутри разработки и
# жёсткие ближе к публикации: пока идёт работа, порядок этапов — дело
# команды, а вот «published» обязано быть следствием реальной публикации
ALLOWED_TRANSITIONS: dict[ApplicationStatus, set[ApplicationStatus]] = {
    ApplicationStatus.idea: {ApplicationStatus.requirements, ApplicationStatus.archived},
    ApplicationStatus.requirements: {
        ApplicationStatus.development,
        ApplicationStatus.idea,
        ApplicationStatus.archived,
    },
    ApplicationStatus.development: {
        ApplicationStatus.qa,
        ApplicationStatus.requirements,
        ApplicationStatus.archived,
    },
    ApplicationStatus.qa: {
        ApplicationStatus.store_assets,
        ApplicationStatus.development,
        ApplicationStatus.archived,
    },
    ApplicationStatus.store_assets: {
        ApplicationStatus.compliance_review,
        ApplicationStatus.qa,
        ApplicationStatus.archived,
    },
    ApplicationStatus.compliance_review: {
        ApplicationStatus.ready_for_build,
        ApplicationStatus.store_assets,
        ApplicationStatus.archived,
    },
    ApplicationStatus.ready_for_build: {
        ApplicationStatus.ready_for_publish,
        ApplicationStatus.development,
        ApplicationStatus.archived,
    },
    ApplicationStatus.ready_for_publish: {
        ApplicationStatus.in_review,
        ApplicationStatus.ready_for_build,
        ApplicationStatus.archived,
    },
    ApplicationStatus.in_review: {ApplicationStatus.published, ApplicationStatus.rejected},
    ApplicationStatus.published: {ApplicationStatus.suspended, ApplicationStatus.archived},
    ApplicationStatus.rejected: {ApplicationStatus.development, ApplicationStatus.archived},
    ApplicationStatus.suspended: {ApplicationStatus.published, ApplicationStatus.archived},
    ApplicationStatus.archived: set(),
}


async def create_application(
    session: AsyncSession, data: ApplicationInput, *, actor: ActorContext | None = None
) -> Application:
    fields = await _normalize(session, data)

    existing = await session.scalar(
        select(Application).where(Application.package_name == fields["package_name"])
    )
    if existing is not None:
        raise ApplicationError(
            "APPLICATION_DUPLICATE",
            f"Приложение с package name {fields['package_name']} уже заведено: #{existing.id}. "
            "В Google Play package name занимается навсегда.",
        )

    application = Application(**fields, status=ApplicationStatus.idea)
    application.versions = []
    application.localizations = []
    application.declarations = []
    application.assets = []
    session.add(application)
    await session.flush()

    await audit.record(
        session,
        "application.created",
        actor=actor,
        entity_type="application",
        entity_id=application.id,
        new_values={"package_name": application.package_name, "name": application.internal_name},
        links={
            "developer_account_id": application.developer_account_id,
            "project_id": application.project_id,
        },
    )
    return application


async def update_application(
    session: AsyncSession,
    application: Application,
    data: ApplicationInput,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> Application:
    fields = await _normalize(session, data, current=application)
    if fields["package_name"] != application.package_name:
        raise ApplicationError(
            "PACKAGE_NAME_IMMUTABLE",
            "Package name менять нельзя: в Google Play это идентификатор "
            "приложения, и смена означает другое приложение",
        )

    before = {key: _plain(getattr(application, key)) for key in fields}
    for key, value in fields.items():
        setattr(application, key, value)
    after = {key: _plain(value) for key, value in fields.items()}

    old_values, new_values = audit.diff(before, after)
    if old_values:
        await audit.record(
            session,
            "application.updated",
            actor=actor,
            entity_type="application",
            entity_id=application.id,
            old_values=old_values,
            new_values=new_values,
            reason=reason,
        )
    await session.flush()
    return application


async def change_status(
    session: AsyncSession,
    application: Application,
    target: ApplicationStatus,
    *,
    reason: str | None = None,
    actor: ActorContext | None = None,
) -> Application:
    if target not in ALLOWED_TRANSITIONS[application.status]:
        allowed = ", ".join(sorted(s.value for s in ALLOWED_TRANSITIONS[application.status]))
        raise ApplicationError(
            "APPLICATION_TRANSITION_NOT_ALLOWED",
            f"Переход {application.status.value} → {target.value} не разрешён. "
            f"Доступны: {allowed or '—'}",
        )

    previous = application.status
    application.status = target
    await audit.record(
        session,
        "application.status_changed",
        actor=actor,
        entity_type="application",
        entity_id=application.id,
        old_values={"status": previous.value},
        new_values={"status": target.value},
        reason=reason,
    )
    await session.flush()
    return application


async def add_version(
    session: AsyncSession,
    application: Application,
    data: VersionInput,
    *,
    actor: ActorContext | None = None,
) -> ApplicationVersion:
    """Создать версию (§15.1).

    `version_code` по умолчанию считается от максимума существующих, а не от
    их количества: удалённая или пропущенная версия не должна приводить к
    повторному номеру, который Google Play не примет.
    """
    if not VERSION_NAME_RE.match(data.version_name.strip()):
        raise ValidationError(
            "version_name",
            "invalid_version_name",
            f"Ожидается вид 1.0.0: «{data.version_name}»",
        )

    used = [v.version_code for v in application.versions]
    version_code = data.version_code or (max(used, default=0) + 1)
    if version_code in used:
        raise ApplicationError(
            "VERSION_CODE_TAKEN",
            f"versionCode {version_code} уже использован в этом приложении",
        )

    version = ApplicationVersion(
        application_id=application.id,
        version_name=data.version_name.strip(),
        version_code=version_code,
        changelog=(data.changelog or "").strip() or None,
        commit_hash=(data.commit_hash or "").strip() or None,
        flutter_version=data.flutter_version,
        dart_version=data.dart_version,
        agp_version=data.agp_version,
        target_sdk=data.target_sdk,
        min_sdk=data.min_sdk,
        permissions=data.permissions or [],
        qa_status=QaStatus.not_tested,
    )
    application.versions.append(version)
    await session.flush()
    application.current_version_id = version.id

    await audit.record(
        session,
        "application.version_added",
        actor=actor,
        entity_type="application",
        entity_id=application.id,
        new_values={"version_name": version.version_name, "version_code": version.version_code},
    )
    return version


async def set_qa_status(
    session: AsyncSession,
    version: ApplicationVersion,
    status: QaStatus,
    *,
    actor: ActorContext | None = None,
) -> ApplicationVersion:
    previous = version.qa_status
    version.qa_status = status
    await audit.record(
        session,
        "application.version_qa_changed",
        actor=actor,
        entity_type="application_version",
        entity_id=version.id,
        old_values={"qa_status": previous.value},
        new_values={"qa_status": status.value},
    )
    await session.flush()
    return version


async def set_localization(
    session: AsyncSession,
    application: Application,
    data: LocalizationInput,
    *,
    actor: ActorContext | None = None,
) -> ApplicationLocalization:
    """Создать или обновить листинг на языке (§14.3)."""
    _check_listing_limits(data)

    existing = next((loc for loc in application.localizations if loc.locale == data.locale), None)
    if existing is None:
        existing = ApplicationLocalization(application_id=application.id, locale=data.locale)
        application.localizations.append(existing)

    existing.title = data.title.strip()
    existing.short_description = data.short_description.strip()
    existing.full_description = data.full_description.strip()
    existing.release_notes = (data.release_notes or "").strip() or None
    existing.privacy_policy_url = validation.normalize_website(data.privacy_policy_url)
    await session.flush()

    await audit.record(
        session,
        "application.localization_updated",
        actor=actor,
        entity_type="application",
        entity_id=application.id,
        new_values={"locale": data.locale},
    )
    return existing


async def set_declaration(
    session: AsyncSession,
    application: Application,
    data: DeclarationInput,
    *,
    actor: ActorContext | None = None,
) -> ApplicationDeclaration:
    """Заполнить декларацию §14.4."""
    try:
        kind = DeclarationKind(data.kind)
        state = DeclarationState(data.state)
    except ValueError as exc:
        raise ValidationError("kind", "unknown_declaration", str(exc)) from exc

    existing = next((d for d in application.declarations if d.kind is kind), None)
    if existing is None:
        existing = ApplicationDeclaration(application_id=application.id, kind=kind)
        application.declarations.append(existing)

    existing.state = state
    existing.payload = data.payload or {}
    existing.note = (data.note or "").strip() or None
    if state is DeclarationState.completed:
        existing.completed_at = datetime.now(UTC)
        existing.completed_by_id = actor.user_id if actor else None

    # Data Safety дублируется в карточку приложения: pre-publish checklist
    # смотрит именно туда, и два источника правды разошлись бы
    if kind is DeclarationKind.data_safety:
        application.data_safety_status = (
            DataSafetyStatus.completed
            if state is DeclarationState.completed
            else DataSafetyStatus.draft
        )

    await session.flush()
    await audit.record(
        session,
        "application.declaration_updated",
        actor=actor,
        entity_type="application",
        entity_id=application.id,
        new_values={"kind": kind.value, "state": state.value},
    )
    return existing


async def add_asset(
    session: AsyncSession,
    application: Application,
    *,
    kind: str,
    locale: str | None = None,
    artifact_id: int | None = None,
    url: str | None = None,
    position: int = 0,
    actor: ActorContext | None = None,
) -> ApplicationStoreAsset:
    try:
        asset_kind = StoreAssetKind(kind)
    except ValueError as exc:
        raise ValidationError("kind", "unknown_asset_kind", f"Неизвестный тип: «{kind}»") from exc

    asset = ApplicationStoreAsset(
        application_id=application.id,
        kind=asset_kind,
        locale=locale,
        artifact_id=artifact_id,
        url=url,
        position=position,
    )
    application.assets.append(asset)
    await session.flush()
    return asset


# --- ключи подписи §16 --------------------------------------------------------- #


async def register_signing_key(
    session: AsyncSession, data: SigningKeyInput, *, actor: ActorContext | None = None
) -> SigningKey:
    """Зарегистрировать ключ в реестре §16.1.

    Прежний активный ключ для того же package name помечается `rotated` и
    связывается с новым: §16.2 требует хранить историю ключей на один
    package name.
    """
    previous = await session.scalar(
        select(SigningKey).where(
            SigningKey.package_name == data.package_name,
            SigningKey.status == SigningKeyStatus.active,
        )
    )

    key = SigningKey(
        package_name=data.package_name,
        application_id=data.application_id,
        keystore_id=data.keystore_id,
        company_id=data.company_id,
        alias=data.alias,
        created_on=data.created_on or date.today(),
        valid_until=data.valid_until,
        sha1_fingerprint=data.sha1_fingerprint,
        sha256_fingerprint=data.sha256_fingerprint,
        source=SigningKeySource(data.source),
        status=SigningKeyStatus.active,
        vault_ref=data.vault_ref,
        note=(data.note or "").strip() or None,
    )
    session.add(key)
    await session.flush()

    if previous is not None:
        previous.status = SigningKeyStatus.rotated
        previous.replaced_by_id = key.id
        await audit.record(
            session,
            "signing_key.rotated",
            actor=actor,
            entity_type="signing_key",
            entity_id=previous.id,
            old_values={"status": SigningKeyStatus.active.value},
            new_values={"status": SigningKeyStatus.rotated.value, "replaced_by": key.id},
        )

    await audit.record(
        session,
        "signing_key.registered",
        actor=actor,
        entity_type="signing_key",
        entity_id=key.id,
        new_values={
            "package_name": key.package_name,
            "alias": key.alias,
            "source": key.source.value,
        },
    )
    return key


async def signing_key_history(session: AsyncSession, package_name: str) -> list[SigningKey]:
    return list(
        await session.scalars(
            select(SigningKey)
            .where(SigningKey.package_name == package_name)
            .order_by(SigningKey.id)
        )
    )


async def can_delete_signing_key(session: AsyncSession, key: SigningKey) -> tuple[bool, str]:
    """§16.2: удаление запрещено, пока существуют связанные публикации.

    Возвращает причину отказа, а не только флаг: «нельзя» без объяснения
    выглядит как поломка.
    """
    used = await session.scalar(
        select(func.count(PublishingCase.id)).where(PublishingCase.signing_key_id == key.id)
    )
    if used:
        return False, f"Ключ использован в {used} публикациях — удаление запрещено (§16.2)"
    return True, ""


async def import_keys_from_keystores(session: AsyncSession) -> int:
    """Перенести существующие keystore в реестр §16.

    Одноразовая операция для установок, работавших до появления реестра:
    без неё история ключей начинается с пустого места, хотя ключи есть.
    """
    imported = 0
    rows = await session.scalars(
        select(Keystore).options(selectinload(Keystore.project))
    )
    for keystore in rows:
        if keystore.project is None:
            continue
        exists = await session.scalar(
            select(SigningKey).where(SigningKey.keystore_id == keystore.id)
        )
        if exists is not None:
            continue
        session.add(
            SigningKey(
                package_name=keystore.project.package_name,
                keystore_id=keystore.id,
                alias=keystore.alias,
                sha256_fingerprint=keystore.sha256_fingerprint,
                valid_until=keystore.valid_until.date() if keystore.valid_until else None,
                source=SigningKeySource.generated,
                status=SigningKeyStatus.active if keystore.is_active else SigningKeyStatus.rotated,
                note="Перенесено из keystore при появлении реестра §16",
            )
        )
        imported += 1
    await session.flush()
    return imported


# --- чтение --------------------------------------------------------------------- #


async def get_application(session: AsyncSession, application_id: int) -> Application | None:
    return await session.scalar(
        select(Application)
        .options(
            selectinload(Application.versions),
            selectinload(Application.localizations),
            selectinload(Application.declarations),
            selectinload(Application.assets),
        )
        .where(Application.id == application_id)
    )


async def list_applications(
    session: AsyncSession,
    *,
    query: str | None = None,
    status: ApplicationStatus | None = None,
    developer_account_id: int | None = None,
    responsible_developer_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Application], int]:
    conditions = []
    if status is not None:
        conditions.append(Application.status == status)
    if developer_account_id is not None:
        conditions.append(Application.developer_account_id == developer_account_id)
    if responsible_developer_id is not None:
        conditions.append(Application.responsible_developer_id == responsible_developer_id)
    if query:
        pattern = f"%{query.strip().lower()}%"
        conditions.append(
            or_(
                func.lower(Application.internal_name).like(pattern),
                func.lower(Application.package_name).like(pattern),
                func.lower(Application.store_title).like(pattern),
            )
        )

    total = await session.scalar(select(func.count(Application.id)).where(*conditions)) or 0
    rows = await session.scalars(
        select(Application)
        .where(*conditions)
        .options(selectinload(Application.versions))
        .order_by(Application.internal_name)
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total


# --- вспомогательное ------------------------------------------------------------- #


def _check_listing_limits(data: LocalizationInput) -> None:
    """Лимиты Google Play. Проверяются здесь, чтобы невалидное значение не
    доехало до Play и не вернулось оттуда отказом."""
    for field, value, limit in (
        ("title", data.title, 30),
        ("short_description", data.short_description, 80),
        ("full_description", data.full_description, 4000),
    ):
        if not (value or "").strip():
            raise ValidationError(field, "required", "Поле обязательно")
        if len(value.strip()) > limit:
            raise ValidationError(
                field,
                "too_long",
                f"Google Play принимает не более {limit} символов, получено {len(value.strip())}",
            )


async def _normalize(
    session: AsyncSession, data: ApplicationInput, *, current: Application | None = None
) -> dict:
    package_name = (data.package_name or "").strip().lower()
    if not PACKAGE_RE.match(package_name):
        raise ValidationError(
            "package_name", "invalid_package_name", f"Невалидный package name: «{package_name}»"
        )

    audience = None
    if data.target_audience:
        try:
            audience = TargetAudience(data.target_audience)
        except ValueError as exc:
            raise ValidationError(
                "target_audience", "unknown_audience", f"Неизвестно: «{data.target_audience}»"
            ) from exc

    safety = (
        DataSafetyStatus(data.data_safety_status)
        if data.data_safety_status
        else (current.data_safety_status if current else DataSafetyStatus.not_started)
    )

    if data.developer_account_id is not None:
        account = await session.get(DeveloperAccount, data.developer_account_id)
        if account is None:
            raise ApplicationError("ACCOUNT_NOT_FOUND", "Developer Account не найден")
    if data.project_id is not None and await session.get(Project, data.project_id) is None:
        raise ApplicationError("PROJECT_NOT_FOUND", "Проект сборки не найден")

    project_key = None
    if data.project_id is not None:
        project = await session.get(Project, data.project_id)
        project_key = project.key if project else None

    return {
        "internal_name": validation.normalize_name(data.internal_name, "internal_name"),
        "store_title": (data.store_title or "").strip() or None,
        "package_name": package_name,
        "project_id": data.project_id,
        "project_key": project_key,
        "category": (data.category or "").strip() or None,
        "subcategory": (data.subcategory or "").strip() or None,
        "target_audience": audience,
        "content_rating": (data.content_rating or "").strip() or None,
        "has_ads": bool(data.has_ads),
        "has_in_app_purchases": bool(data.has_in_app_purchases),
        "has_user_accounts": bool(data.has_user_accounts),
        "collects_personal_data": bool(data.collects_personal_data),
        "privacy_policy_url": validation.normalize_website(
            data.privacy_policy_url, "privacy_policy_url"
        ),
        "terms_url": validation.normalize_website(data.terms_url, "terms_url"),
        "data_safety_status": safety,
        "developer_account_id": data.developer_account_id,
        "company_id": data.company_id,
        "responsible_developer_id": data.responsible_developer_id,
    }


def _plain(value):
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, date | datetime):
        return value.isoformat()
    return value


def as_dict(application: Application, *, with_details: bool = True) -> dict:
    payload = {
        "id": application.id,
        "internal_name": application.internal_name,
        "store_title": application.store_title,
        "package_name": application.package_name,
        "project_id": application.project_id,
        "project_key": application.project_key,
        "category": application.category,
        "subcategory": application.subcategory,
        "target_audience": (
            application.target_audience.value if application.target_audience else None
        ),
        "content_rating": application.content_rating,
        "has_ads": application.has_ads,
        "has_in_app_purchases": application.has_in_app_purchases,
        "has_user_accounts": application.has_user_accounts,
        "collects_personal_data": application.collects_personal_data,
        "privacy_policy_url": application.privacy_policy_url,
        "terms_url": application.terms_url,
        "data_safety_status": application.data_safety_status.value,
        "developer_account_id": application.developer_account_id,
        "company_id": application.company_id,
        "responsible_developer_id": application.responsible_developer_id,
        "status": application.status.value,
        "current_version_id": application.current_version_id,
        "allowed_transitions": sorted(
            s.value for s in ALLOWED_TRANSITIONS[application.status]
        ),
    }
    if with_details:
        payload["versions"] = [version_as_dict(v) for v in application.versions]
        payload["localizations"] = [
            {
                "locale": loc.locale,
                "title": loc.title,
                "short_description": loc.short_description,
                "full_description": loc.full_description,
                "release_notes": loc.release_notes,
            }
            for loc in application.localizations
        ]
        payload["declarations"] = [
            {"kind": d.kind.value, "state": d.state.value, "note": d.note}
            for d in application.declarations
        ]
        payload["assets"] = [
            {"id": a.id, "kind": a.kind.value, "locale": a.locale, "url": a.url}
            for a in application.assets
        ]
    return payload


def version_as_dict(version: ApplicationVersion) -> dict:
    return {
        "id": version.id,
        "version_name": version.version_name,
        "version_code": version.version_code,
        "changelog": version.changelog,
        "commit_hash": version.commit_hash,
        "flutter_version": version.flutter_version,
        "target_sdk": version.target_sdk,
        "min_sdk": version.min_sdk,
        "permissions": list(version.permissions or []),
        "qa_status": version.qa_status.value,
    }


def signing_key_as_dict(key: SigningKey) -> dict:
    """Ссылка на vault наружу не выводится — по ней всё равно нужен доступ
    к хранилищу, а в списке она только повышает риск (§16.2)."""
    return {
        "id": key.id,
        "package_name": key.package_name,
        "application_id": key.application_id,
        "alias": key.alias,
        "created_on": key.created_on.isoformat() if key.created_on else None,
        "valid_until": key.valid_until.isoformat() if key.valid_until else None,
        "sha1_fingerprint": key.sha1_fingerprint,
        "sha256_fingerprint": key.sha256_fingerprint,
        "source": key.source.value,
        "status": key.status.value,
        "has_vault_ref": bool(key.vault_ref),
        "replaced_by_id": key.replaced_by_id,
        "note": key.note,
    }
