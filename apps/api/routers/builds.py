"""API сборок: запуск, статус, живой лог, скачивание артефактов."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api import services
from apps.api.uploads import require_extension, save_upload
from packages.core.settings import get_settings
from packages.db.models import Artifact, JobLog
from packages.db.session import get_session

router = APIRouter(prefix="/api/builds", tags=["builds"])


@router.post("", status_code=303)
async def start_build(
    request: Request,
    project_id: int = Form(...),
    project_zip: UploadFile = File(...),
    logo: UploadFile | None = File(None),
    version_name: str = Form(""),
    version_code: str = Form(""),
    session: AsyncSession = Depends(get_session),
):
    project = await services.get_project(session, project_id, user=request.state.user)
    if project is None:
        raise HTTPException(status_code=404, detail="Проект не найден")

    require_extension(project_zip, (".zip",), "ZIP Flutter-проекта")

    settings = get_settings()
    upload_dir = settings.data_dir / "uploads" / project.key
    if upload_dir.exists():
        shutil.rmtree(upload_dir)

    zip_path = await save_upload(project_zip, upload_dir / "project.zip")
    logo_path = None
    if logo and logo.filename:
        require_extension(logo, (".png",), "Логотип")
        logo_path = await save_upload(logo, upload_dir / "logo.png")

    # Пустые поля версии означают «оставить как есть» и «+1» соответственно
    parsed_code: int | None = None
    if version_code.strip():
        try:
            parsed_code = int(version_code.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="version_code должен быть числом") from exc

    try:
        job = await services.queue_build(
            session,
            project,
            zip_path=zip_path,
            logo_path=logo_path,
            backend=getattr(request.app.state, "queue_backend", "inline"),
            version_name=version_name.strip() or None,
            version_code=parsed_code,
        )
    except services.ServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return RedirectResponse(f"/jobs/{job.id}", status_code=303)


@router.get("/{job_id}/status")
async def job_status(
    job_id: int, request: Request, after: int = 0, session: AsyncSession = Depends(get_session)
) -> dict:
    """Статус и новые строки лога. Страница задачи опрашивает это раз в секунду.

    `after` — id последней уже показанной строки, чтобы не гонять весь лог заново.
    """
    job = await services.get_job(session, job_id, user=request.state.user)
    if job is None:
        raise HTTPException(status_code=404, detail="Задача не найдена")

    rows = await session.scalars(
        select(JobLog).where(JobLog.job_id == job_id, JobLog.id > after).order_by(JobLog.id).limit(500)
    )
    lines = [{"id": r.id, "level": r.level, "line": r.line} for r in rows]

    return {
        "status": job.status.value,
        "step": job.current_step,
        "percent": job.progress_percent,
        "message": job.message,
        "finished": job.status.value in {"success", "failed", "cancelled"},
        "lines": lines,
        "last_id": lines[-1]["id"] if lines else after,
    }


@router.get("/{job_id}/artifacts/{kind}")
async def download_artifact(
    job_id: int, kind: str, request: Request, session: AsyncSession = Depends(get_session)
) -> FileResponse:
    # Артефакт ищется только среди задач, доступных этому человеку:
    # иначе подобранный job_id отдавал бы чужой подписанный APK
    if await services.get_job(session, job_id, user=request.state.user) is None:
        raise HTTPException(status_code=404, detail="Артефакт не найден")

    artifact = await session.scalar(
        select(Artifact).where(Artifact.job_id == job_id, Artifact.kind == kind)
    )
    if artifact is None or not artifact.local_path:
        raise HTTPException(status_code=404, detail="Артефакт не найден")

    path = Path(artifact.local_path)
    if not path.is_file():
        raise HTTPException(status_code=410, detail="Файл удалён с локального диска")

    return FileResponse(path, filename=artifact.filename)
