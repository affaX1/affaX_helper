"""API проектов: создание, список, детали, пароли подписи."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api import services
from apps.api.context import actor_from
from apps.api.uploads import require_extension, save_upload
from packages import audit
from packages.core import crypto
from packages.core.settings import get_settings
from packages.db.models import Keystore
from packages.db.session import get_session

router = APIRouter(prefix="/api/projects", tags=["projects"])


@router.get("")
async def list_projects(
    request: Request, session: AsyncSession = Depends(get_session)
) -> list[dict]:
    projects = await services.list_projects(session, user=request.state.user)
    return [
        {
            "id": p.id,
            "key": p.key,
            "name": p.name,
            "package_name": p.package_name,
            "version": f"{p.version_name}+{p.version_code}",
            "status": p.status.value,
            "fingerprint": p.keystore.sha256_fingerprint if p.keystore else None,
        }
        for p in projects
    ]


@router.post("", status_code=201)
async def create_project(
    name: str = Form(...),
    key: str = Form(""),
    package_name: str = Form(...),
    version_name: str = Form("1.0.0"),
    icon_bg_color: str = Form("#F3FAF0"),
    icon_scale_percent: int = Form(70),
    category: str = Form(""),
    keystore_password: str = Form(""),
    keystore_alias: str = Form("upload"),
    keystore_mode: str = Form("generate"),
    keystore_file: UploadFile | None = File(None),
    project_zip: UploadFile | None = File(None),
    logo: UploadFile | None = File(None),
    request: Request = None,
    session: AsyncSession = Depends(get_session),
):
    importing = keystore_mode == "import"
    has_zip = bool(project_zip and project_zip.filename)

    # Файлы проверяем ДО создания проекта: иначе при кривом архиве в базе
    # останется пустой проект со сгенерированным ключом, который придётся
    # удалять руками
    if has_zip:
        require_extension(project_zip, (".zip",), "ZIP Flutter-проекта")
    if logo and logo.filename:
        require_extension(logo, (".png",), "Логотип")

    try:
        project = await services.create_project(
            session,
            services.NewProject(
                key=key,
                name=name,
                package_name=package_name,
                version_name=version_name,
                icon_bg_color=icon_bg_color,
                icon_scale_percent=icon_scale_percent,
                category=category or None,
                keystore_password=keystore_password.strip() or None,
                keystore_alias=keystore_alias.strip() or "upload",
                generate_keystore=not importing,
                owner_id=request.state.user.id,
            ),
        )

        if importing:
            if not (keystore_file and keystore_file.filename):
                raise services.ServiceError("Выбран импорт, но файл keystore не приложен")
            if not keystore_password.strip():
                raise services.ServiceError("Для импорта нужен пароль хранилища")

            temp_path = await _save_temp_keystore(keystore_file, project.key)
            try:
                await services.attach_existing_keystore(
                    session,
                    project,
                    source_path=temp_path,
                    alias=keystore_alias.strip() or "upload",
                    store_password=keystore_password.strip(),
                )
            finally:
                temp_path.unlink(missing_ok=True)

        # Архив приложен — сразу ставим сборку, чтобы не заставлять человека
        # заходить в проект и загружать его повторно
        if has_zip:
            settings = get_settings()
            upload_dir = settings.data_dir / "uploads" / project.key
            zip_path = await save_upload(project_zip, upload_dir / "project.zip")
            logo_path = None
            if logo and logo.filename:
                logo_path = await save_upload(logo, upload_dir / "logo.png")

            job = await services.queue_build(
                session,
                project,
                zip_path=zip_path,
                logo_path=logo_path,
                backend=getattr(request.app.state, "queue_backend", "inline"),
            )
            return RedirectResponse(f"/jobs/{job.id}", status_code=303)

    except services.ServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return RedirectResponse(f"/projects/{project.id}", status_code=303)


async def _save_temp_keystore(upload: UploadFile, project_key: str) -> Path:
    """Сохранить загруженный .jks во временный файл для проверки пароля."""
    settings = get_settings()
    temp_dir = settings.data_dir / "tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    path = temp_dir / f"{project_key}_upload.jks"
    path.write_bytes(await upload.read())
    path.chmod(0o600)
    return path


@router.post("/{project_id}/keystore")
async def replace_keystore(
    project_id: int,
    request: Request,
    keystore_file: UploadFile = File(...),
    keystore_alias: str = Form("upload"),
    store_password: str = Form(...),
    key_password: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    """Заменить ключ подписи у существующего проекта.

    Нужно, когда приложение уже в Play: обновлять его можно только исходным
    ключом, поэтому сгенерированный автоматически здесь не подойдёт.
    """
    project = await services.get_project(session, project_id, user=request.state.user)
    if project is None:
        raise HTTPException(status_code=404, detail="Проект не найден")

    temp_path = await _save_temp_keystore(keystore_file, project.key)
    try:
        await services.attach_existing_keystore(
            session,
            project,
            source_path=temp_path,
            alias=keystore_alias.strip() or "upload",
            store_password=store_password,
            key_password=key_password.strip() or None,
        )
    except services.ServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        temp_path.unlink(missing_ok=True)

    return RedirectResponse(f"/projects/{project_id}", status_code=303)


@router.get("/{project_id}")
async def get_project(
    project_id: int, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    project = await services.get_project(session, project_id, user=request.state.user)
    if project is None:
        raise HTTPException(status_code=404, detail="Проект не найден")

    return {
        "id": project.id,
        "key": project.key,
        "name": project.name,
        "package_name": project.package_name,
        "version_name": project.version_name,
        "version_code": project.version_code,
        "status": project.status.value,
        "keystore": {
            "alias": project.keystore.alias,
            "fingerprint": project.keystore.sha256_fingerprint,
            "valid_until": project.keystore.valid_until.isoformat()
            if project.keystore.valid_until
            else None,
        }
        if project.keystore
        else None,
    }


@router.post("/{project_id}/reveal-key")
async def reveal_key(
    project_id: int, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    """Показать пароли подписи. Каждый вызов пишется в аудит.

    Это единственное место во всей системе, где пароль выходит наружу
    расшифрованным, поэтому оно и логируется отдельно.
    """
    user = request.state.user

    # Доступ проверяется по проекту, а не по ключу: ключ ищется по project_id,
    # и без этой строки подобранный id отдавал бы чужой пароль подписи —
    # то есть возможность выложить чужое обновление в Google Play
    if await services.get_project(session, project_id, user=user) is None:
        raise HTTPException(status_code=404, detail="Проект не найден")

    keystore = await session.scalar(select(Keystore).where(Keystore.project_id == project_id))
    if keystore is None:
        raise HTTPException(status_code=404, detail="У проекта нет ключа подписи")

    await audit.record(
        session,
        "keystore.reveal",
        actor=actor_from(request),
        entity_type="keystore",
        entity_id=keystore.id,
        links={"project_id": project_id},
    )

    return {
        "alias": keystore.alias,
        "store_password": crypto.decrypt(keystore.store_password_enc),
        "key_password": crypto.decrypt(keystore.key_password_enc),
        "file_path": keystore.file_path,
        "fingerprint": keystore.sha256_fingerprint,
    }
