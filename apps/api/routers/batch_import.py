"""Массовый импорт проектов из файла."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api import batch, services
from apps.api.shell import page_shell
from apps.api.templating import templates
from packages.core.settings import get_settings
from packages.db.session import get_session

router = APIRouter(include_in_schema=False)
logger = logging.getLogger("affax.api")

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
"""Пять мегабайт — это десятки тысяч строк текста. Всё, что больше, точно
не список приложений, и читать его в память незачем."""


async def _page(request: Request, session: AsyncSession, **extra) -> HTMLResponse:
    status = extra.pop("status_code", 200)
    return templates.TemplateResponse(
        request,
        "project_import.html",
        {
            **await page_shell(request, session, "new"),
            # Путь показывается на странице: без него «положи файлы в
            # папку» — совет, которому невозможно последовать
            "inbox_path": batch.inbox_dir().resolve(),
            **extra,
        },
        status_code=status,
    )


@router.get("/projects/import", response_class=HTMLResponse)
async def import_form(request: Request, session: AsyncSession = Depends(get_session)):
    return await _page(
        request,
        session,
        inbox=batch.list_inbox(),
        example=batch.TEMPLATE_EXAMPLE,
        header=batch.TEMPLATE_HEADER,
    )


@router.get("/projects/import/template.xlsx")
async def template_xlsx() -> Response:
    return Response(
        batch.template_xlsx(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="affax_import.xlsx"'},
    )


@router.get("/projects/import/template.csv")
async def template_csv() -> Response:
    return Response(
        batch.template_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="affax_import.csv"'},
    )


@router.post("/projects/import", response_class=HTMLResponse)
async def preview(
    request: Request,
    table: UploadFile = File(...),
    sources: list[UploadFile] = File(default_factory=list),
    session: AsyncSession = Depends(get_session),
):
    """Разобрать файл и показать построчный разбор.

    Создание отделено от разбора намеренно: на каждый проект генерируется
    ключ подписи, это секунды и необратимо. Человек должен увидеть, что
    именно заведётся, до того как это произойдёт.
    """
    data = await table.read()
    if len(data) > MAX_UPLOAD_BYTES:
        return await _page(
            request,
            session,
            error=f"Файл больше {MAX_UPLOAD_BYTES // 1024 // 1024} МБ",
            example=batch.TEMPLATE_EXAMPLE,
            header=batch.TEMPLATE_HEADER,
            status_code=400,
        )

    try:
        result = batch.parse_table(batch.read_table(data, table.filename or ""))
    except batch.BatchError as exc:
        return await _page(
            request,
            session,
            error=str(exc),
            example=batch.TEMPLATE_EXAMPLE,
            header=batch.TEMPLATE_HEADER,
            status_code=400,
        )

    await batch.mark_existing(session, result.rows)

    # Загруженные архивы кладутся в ту же папку, что и положенные руками, и
    # дальше обрабатываются одинаково. Это заодно снимает вопрос уборки
    # временных файлов: у папки есть свой понятный жизненный цикл.
    for upload in sources:
        if upload.filename:
            await _save_source(upload)

    # Архив-контейнер (внутри другие архивы и логотипы) раскладываем до
    # сопоставления: дальше его содержимое ничем не отличается от файлов,
    # положенных по одному
    try:
        batch.expand_containers()
    except batch.BatchError as exc:
        return await _page(
            request,
            session,
            error=str(exc),
            example=batch.TEMPLATE_EXAMPLE,
            header=batch.TEMPLATE_HEADER,
            status_code=400,
        )

    # Раскладываем по всем строкам, а не только по годным: если строка
    # отклонена, но архив к ней нашёлся, это надо показать — иначе выглядит
    # так, будто файл не подошёл, хотя причина совсем в другом
    unmatched = batch.attach_files(result.rows, batch.list_inbox())

    return await _page(
        request,
        session,
        result=result,
        filename=table.filename,
        payload=batch.to_payload(result.valid),
        unmatched=unmatched,
        example=batch.TEMPLATE_EXAMPLE,
        header=batch.TEMPLATE_HEADER,
    )


async def _save_source(upload: UploadFile) -> None:
    """Положить загруженный файл в папку импорта.

    Имя берётся только базовое: в filename из браузера может приехать путь
    вида ../../.env, и записать по нему значило бы дать возможность
    перезаписать что угодно.
    """
    name = Path(upload.filename or "").name
    if not name or Path(name).suffix.lower() not in batch.ZIP_SUFFIXES + batch.LOGO_SUFFIXES:
        return
    target = batch.inbox_dir() / name
    with target.open("wb") as handle:
        while chunk := await upload.read(1024 * 1024):
            handle.write(chunk)


async def _queue_if_source_present(
    session: AsyncSession, project, row: batch.ImportRow, backend: str
) -> bool:
    """Поставить сборку, если к строке подошёл архив.

    Проект без архива — это нормально: его создали, чтобы загрузить код
    позже. Поэтому отсутствие архива не ошибка, а просто отсутствие сборки.
    """
    zip_path = batch.safe_source(row.zip_path)
    if zip_path is None:
        return False

    # Файлы переносятся к проекту ДО постановки задачи. Сборка читает архив
    # позже и своим процессом, поэтому путь в папку импорта в задаче хранить
    # нельзя: к моменту распаковки файла там уже не будет.
    upload_dir = get_settings().data_dir / "uploads" / project.key
    staged_zip = batch.stage(zip_path, upload_dir / "project.zip")

    logo_source = batch.safe_source(row.logo_path)
    staged_logo = batch.stage(logo_source, upload_dir / "logo.png") if logo_source else None

    try:
        await services.queue_build(
            session,
            project,
            zip_path=staged_zip,
            logo_path=staged_logo,
            backend=backend,
        )
    except services.ServiceError as exc:
        # Проект уже создан и остаётся, архив лежит рядом с ним — сборку
        # можно запустить со страницы проекта
        logger.warning("Импорт: сборка для %s не поставлена — %s", project.key, exc)
        return False

    return True


@router.post("/projects/import/confirm", response_class=HTMLResponse)
async def confirm(
    request: Request,
    payload: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    """Создать проекты из подтверждённого списка.

    Список приходит из формы, поэтому проверяется заново: между показом
    предпросмотра и нажатием кнопки проходит время, за которое кто-то мог
    завести проект с тем же package, — да и доверять пришедшему из браузера
    просто нельзя.
    """
    rows = batch.from_payload(payload)
    if not rows:
        return await _page(
            request,
            session,
            error="Нечего создавать",
            example=batch.TEMPLATE_EXAMPLE,
            header=batch.TEMPLATE_HEADER,
            status_code=400,
        )

    await batch.mark_existing(session, rows)

    backend = getattr(request.app.state, "queue_backend", "inline")
    created, failed, queued = [], [], 0

    for row in rows:
        if not row.ok:
            failed.append(row)
            continue
        try:
            project = await services.create_project(
                session,
                services.NewProject(
                    name=row.name,
                    package_name=row.package_name,
                    key=row.key,
                    category=row.category or None,
                    version_name=row.version_name or None,
                    owner_id=request.state.user.id,
                ),
            )
        except services.ServiceError as exc:
            # Одна неудачная строка не должна отменять уже созданные:
            # ключи подписи для них уже сгенерированы, и откат оставил бы
            # файлы без проектов
            row.error = str(exc)
            failed.append(row)
            logger.warning("Импорт: строка %s не создана — %s", row.line, exc)
            continue

        created.append(project)
        await session.flush()

        if await _queue_if_source_present(session, project, row, backend):
            queued += 1

    if created and not failed:
        return RedirectResponse("/jobs" if queued else "/", status_code=303)

    return await _page(
        request,
        session,
        created=created,
        failed=failed,
        queued=queued,
        example=batch.TEMPLATE_EXAMPLE,
        header=batch.TEMPLATE_HEADER,
    )
