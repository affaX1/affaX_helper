"""Приём загруженных файлов.

Общее для роутеров проектов и сборок: и создание проекта, и запуск сборки
принимают ZIP с логотипом, поэтому логика лежит отдельно от обоих.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException, UploadFile

MAX_UPLOAD_BYTES = 500 * 1024 * 1024
CHUNK = 1024 * 1024


async def save_upload(upload: UploadFile, destination: Path) -> Path:
    """Сохранить файл потоком, не поднимая его целиком в память.

    ZIP Flutter-проекта — это десятки мегабайт, а несколько параллельных
    загрузок в память съели бы весь процесс API.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    written = 0

    with destination.open("wb") as out:
        while chunk := await upload.read(CHUNK):
            written += len(chunk)
            if written > MAX_UPLOAD_BYTES:
                out.close()
                destination.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=413,
                    detail=f"Файл больше {MAX_UPLOAD_BYTES // 1024**2} МБ",
                )
            out.write(chunk)

    return destination


def require_extension(upload: UploadFile, extensions: tuple[str, ...], what: str) -> None:
    name = (upload.filename or "").lower()
    if not name.endswith(extensions):
        raise HTTPException(
            status_code=400,
            detail=f"{what}: ожидается {' или '.join(extensions)}, получен «{upload.filename}»",
        )
