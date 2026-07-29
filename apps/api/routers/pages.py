"""HTML-страницы."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from apps.api import app_settings, services
from apps.api.shell import page_shell
from apps.api.templating import templates
from apps.api.uploads import require_extension, save_upload
from packages.core.settings import get_settings
from packages.db.models import Job, JobLog, JobStatus
from packages.db.session import get_session

router = APIRouter(include_in_schema=False)


def _error(request: Request, code: int, message: str) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "error.html", {"code": code, "message": message, "nav": ""}, status_code=code
    )


@router.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request, q: str = "", session: AsyncSession = Depends(get_session)
):
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            **await page_shell(request, session, "projects"),
            # Список отдаётся целиком, без серверной фильтрации: поиск идёт в
            # браузере по мере набора. Отдай мы урезанный набор — стерев букву,
            # человек не увидел бы обратно скрытые строки, их бы просто не было
            # на странице. Начальное значение q применяется на месте, поэтому
            # ссылка вида /?q=affax по-прежнему открывает готовую выборку.
            "projects": await services.list_projects(session, user=request.state.user),
            "jobs": await services.recent_jobs(session, limit=10, user=request.state.user),
            "query": q.strip(),
        },
    )


@router.get("/projects/new", response_class=HTMLResponse)
async def new_project_form(request: Request, session: AsyncSession = Depends(get_session)):
    defaults = await app_settings.get_settings(session)
    return templates.TemplateResponse(
        request,
        "project_new.html",
        {
            **await page_shell(request, session, "new"),
            "form": {},
            "defaults": defaults,
            "has_hidden": app_settings.has_hidden_form_fields(defaults),
        },
    )


@router.post("/projects/new", response_class=HTMLResponse)
async def create_project_from_form(
    request: Request,
    name: str = Form(...),
    # Пусто — ключ соберётся из названия
    key: str = Form(""),
    package_name: str = Form(...),
    # Пустые значения по умолчанию, а не конкретные: пустое поле означает
    # «взять из настроек». Если поставить сюда "1.0.0" и "#F3FAF0", то в сервис
    # придут именно они, и настройки никогда не применятся.
    version_name: str = Form(""),
    icon_bg_color: str = Form(""),
    icon_scale_percent: str = Form(""),
    category: str = Form(""),
    keystore_password: str = Form(""),
    keystore_alias: str = Form(""),
    keystore_mode: str = Form("generate"),
    keystore_file: UploadFile | None = File(None),
    project_zip: UploadFile | None = File(None),
    logo: UploadFile | None = File(None),
    session: AsyncSession = Depends(get_session),
):
    """Создание проекта из HTML-формы.

    Отдельно от JSON-API именно ради ошибок: раньше форма постилась в
    /api/projects, и любая неудача выбрасывала на страницу с сырым JSON,
    теряя всё заполненное. Здесь ошибка возвращается в ту же форму,
    а введённые значения остаются на местах.
    """
    submitted = {
        "key": key,
        "name": name,
        "package_name": package_name,
        "version_name": version_name,
        "icon_bg_color": icon_bg_color,
        "icon_scale_percent": icon_scale_percent,
        "category": category,
        "keystore_alias": keystore_alias,
        "keystore_mode": keystore_mode,
    }

    async def fail(message: str) -> HTMLResponse:
        defaults = await app_settings.get_settings(session)
        return templates.TemplateResponse(
            request,
            "project_new.html",
            {
                **await page_shell(request, session, "new"),
                "form": submitted,
                "error": message,
                "defaults": defaults,
                "has_hidden": app_settings.has_hidden_form_fields(defaults),
            },
            status_code=400,
        )

    importing = keystore_mode == "import"
    settings = get_settings()
    temp_keystore: Path | None = None

    try:
        if project_zip and project_zip.filename:
            require_extension(project_zip, (".zip",), "ZIP Flutter-проекта")
        if logo and logo.filename:
            require_extension(logo, (".png",), "Логотип")

        if importing:
            if not (keystore_file and keystore_file.filename):
                return await fail("Выбран импорт ключа, но файл keystore не приложен")
            if not keystore_password.strip():
                return await fail("Для импорта ключа нужен пароль хранилища")
            temp_keystore = settings.data_dir / "tmp" / f"{key or name}_upload.jks"
            await save_upload(keystore_file, temp_keystore)

        zip_path = logo_path = None
        if project_zip and project_zip.filename:
            upload_dir = settings.data_dir / "uploads" / "_new"
            zip_path = await save_upload(project_zip, upload_dir / "project.zip")
            if logo and logo.filename:
                logo_path = await save_upload(logo, upload_dir / "logo.png")

        try:
            scale = int(icon_scale_percent) if icon_scale_percent.strip() else None
        except ValueError:
            return await fail("Масштаб логотипа должен быть числом")

        project, job = await services.create_project_flow(
            session,
            services.NewProject(
                key=key,
                name=name,
                package_name=package_name,
                # Пустое поле — значение возьмётся из настроек
                version_name=version_name.strip() or None,
                icon_bg_color=icon_bg_color.strip() or None,
                icon_scale_percent=scale,
                category=category.strip() or None,
                keystore_password=keystore_password.strip() or None,
                keystore_alias=keystore_alias.strip() or None,
                generate_keystore=not importing,
                owner_id=request.state.user.id,
            ),
            keystore_path=temp_keystore,
            zip_path=zip_path,
            logo_path=logo_path,
            backend=getattr(request.app.state, "queue_backend", "inline"),
        )
    except (services.ServiceError, HTTPException) as exc:
        return await fail(exc.detail if isinstance(exc, HTTPException) else str(exc))
    finally:
        if temp_keystore is not None:
            temp_keystore.unlink(missing_ok=True)

    return RedirectResponse(f"/jobs/{job.id}" if job else f"/projects/{project.id}", status_code=303)


async def _render_project(
    request: Request,
    session: AsyncSession,
    project,
    *,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    # Артефакты грузим вместе со своей сборкой: плоский список из десятка
    # одинаковых app-release.apk не даёт понять, к какой версии что относится
    jobs = list(
        await session.scalars(
            select(Job)
            .where(Job.project_id == project.id)
            .options(selectinload(Job.artifacts))
            .order_by(Job.created_at.desc())
        )
    )

    last_built = await session.scalar(
        select(func.max(Job.version_code)).where(
            Job.project_id == project.id, Job.status == JobStatus.success
        )
    )

    return templates.TemplateResponse(
        request,
        "project.html",
        {
            **await page_shell(request, session, "projects"),
            "project": project,
            "jobs": jobs,
            "artifact_count": sum(len(job.artifacts) for job in jobs),
            "last_built_version": f"{project.version_name}+{last_built}" if last_built else None,
            "next_version_code": (last_built + 1) if last_built else max(project.version_code, 1),
            "error": error,
        },
        status_code=status_code,
    )


@router.get("/projects/{project_id}", response_class=HTMLResponse)
async def project_page(
    project_id: int, request: Request, session: AsyncSession = Depends(get_session)
):
    project = await services.get_project(session, project_id, user=request.state.user)
    if project is None:
        return _error(request, 404, "Проект не найден")
    return await _render_project(request, session, project)


@router.post("/projects/{project_id}/build", response_class=HTMLResponse)
async def start_build_from_form(
    project_id: int,
    request: Request,
    project_zip: UploadFile = File(...),
    logo: UploadFile | None = File(None),
    version_name: str = Form(""),
    version_code: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    """Запуск сборки из формы на странице проекта — с ошибками на месте,
    а не выбросом на JSON."""
    project = await services.get_project(session, project_id, user=request.state.user)
    if project is None:
        return _error(request, 404, "Проект не найден")

    async def fail(message: str) -> HTMLResponse:
        return await _render_project(request, session, project, error=message)

    try:
        require_extension(project_zip, (".zip",), "ZIP Flutter-проекта")
        if logo and logo.filename:
            require_extension(logo, (".png",), "Логотип")

        parsed_code: int | None = None
        if version_code.strip():
            try:
                parsed_code = int(version_code.strip())
            except ValueError:
                return await fail("version_code должен быть целым числом")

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
            version_name=version_name.strip() or None,
            version_code=parsed_code,
        )
    except (services.ServiceError, HTTPException) as exc:
        return await fail(exc.detail if isinstance(exc, HTTPException) else str(exc))

    return RedirectResponse(f"/jobs/{job.id}", status_code=303)


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, session: AsyncSession = Depends(get_session)):
    current = await app_settings.get_settings(session)
    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            **await page_shell(request, session, "settings"),
            "s": current,
            "dn_preview": app_settings.build_dname(current, "Название приложения"),
            "random_dn": app_settings.has_random_fields(current),
        },
    )


@router.post("/settings", response_class=HTMLResponse)
async def save_settings(
    request: Request,
    icon_bg_color: str = Form(...),
    icon_scale_percent: int = Form(...),
    default_version_name: str = Form(...),
    default_category: str = Form(""),
    keystore_alias: str = Form(...),
    keystore_validity_days: int = Form(...),
    keystore_password_length: int = Form(...),
    # Form("") — не Form(...): пустое поле DN означает «генерировать случайно»,
    # а обязательный параметр на пустое значение отвечает 422 и роняет
    # сохранение всей формы, включая поля, к DN отношения не имеющие
    dn_organization: str = Form(""),
    dn_org_unit: str = Form(""),
    dn_city: str = Form(""),
    dn_state: str = Form(""),
    dn_country: str = Form(""),
    output_retention_days: int = Form(...),
    work_retention_hours: int = Form(...),
    theme: str = Form("auto"),
    density: str = Form("normal"),
    # Снятый чекбокс браузер не отправляет вообще — отсюда default False,
    # а не Form(...): иначе снятие галочки давало бы 422
    show_key_field: bool = Form(False),
    show_version_field: bool = Form(False),
    show_icon_fields: bool = Form(False),
    show_category_field: bool = Form(False),
    show_keystore_fields: bool = Form(False),
    session: AsyncSession = Depends(get_session),
):
    update = app_settings.SettingsUpdate(
        icon_bg_color=icon_bg_color,
        icon_scale_percent=icon_scale_percent,
        default_version_name=default_version_name,
        default_category=default_category,
        keystore_alias=keystore_alias,
        keystore_validity_days=keystore_validity_days,
        keystore_password_length=keystore_password_length,
        dn_organization=dn_organization,
        dn_org_unit=dn_org_unit,
        dn_city=dn_city,
        dn_state=dn_state,
        dn_country=dn_country,
        output_retention_days=output_retention_days,
        work_retention_hours=work_retention_hours,
        theme=theme,
        density=density,
        show_key_field=show_key_field,
        show_version_field=show_version_field,
        show_icon_fields=show_icon_fields,
        show_category_field=show_category_field,
        show_keystore_fields=show_keystore_fields,
    )

    try:
        saved = await app_settings.update_settings(session, update)
    except app_settings.SettingsError as exc:
        # Ошибка возвращается в ту же форму с уже введёнными значениями,
        # а не выбрасывает на страницу с JSON
        current = await app_settings.get_settings(session)
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                **await page_shell(request, session, "settings"),
                "s": current,
                "form": update,
                "error": str(exc),
                "dn_preview": app_settings.build_dname(current, "Название приложения"),
                "random_dn": app_settings.has_random_fields(current),
            },
            status_code=400,
        )

    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            **await page_shell(request, session, "settings"),
            "s": saved,
            "saved": True,
            "dn_preview": app_settings.build_dname(saved, "Название приложения"),
            "random_dn": app_settings.has_random_fields(saved),
        },
    )


@router.get("/docs", response_class=HTMLResponse)
async def api_docs(request: Request, session: AsyncSession = Depends(get_session)):
    """Свой Swagger UI внутри общего каркаса — встроенный в FastAPI рисует
    отдельную страницу, на которой боковая навигация пропадает."""
    return templates.TemplateResponse(
        request, "api_docs.html", await page_shell(request, session, "api")
    )


@router.get("/jobs", response_class=HTMLResponse)
async def jobs_page(request: Request, session: AsyncSession = Depends(get_session)):
    return templates.TemplateResponse(
        request,
        "jobs.html",
        {
            **await page_shell(request, session, "jobs"),
            "jobs": await services.recent_jobs(session, limit=100, user=request.state.user),
        },
    )


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
async def job_page(
    job_id: int,
    request: Request,
    next: str = "/jobs",
    session: AsyncSession = Depends(get_session),
):
    job = await services.get_job(session, job_id, user=request.state.user)
    if job is None:
        return _error(request, 404, "Задача не найдена")

    logs = await session.scalars(
        select(JobLog).where(JobLog.job_id == job_id).order_by(JobLog.id).limit(3000)
    )
    return templates.TemplateResponse(
        request,
        "job.html",
        {
            **await page_shell(request, session, "jobs"),
            "job": job,
            "logs": list(logs),
            "back_url": (
                next
                if next in {"/", "/jobs"} or re.fullmatch(r"/projects/\d+", next)
                else "/jobs"
            ),
        },
    )
