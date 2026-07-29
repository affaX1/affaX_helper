"""Отчёт о прогрессе задачи: пишет в БД, а не в текстовый файл.

В v1 статус задачи восстанавливался после рестарта поиском подстроки "ERROR:"
в build.log — приложение, которое само печатало ERROR:, помечалось упавшим
(`app/jobs.py:29-45`). Здесь статус и уровень строки задаются явно.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from sqlalchemy import update

from packages.db.models import Job, JobLog, JobStatus
from packages.db.session import session_scope

# Всё, что похоже на секрет, не должно попадать в лог задачи: его читает
# пользователь в боте и в админке.
_KEYWORDS = r"(?:storePassword|keyPassword|storepass|keypass|password|api[_-]?key|token|secret)"

# Каждое правило — свой шаблон и своя замена. Разделители разные: в
# key.properties это `=`, а у keytool аргументы разделены пробелом
# (`-storepass ЗНАЧЕНИЕ`), и единая подстановка их не покрывает.
_SECRET_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # key=value и key: value — ведущие символы подхватывают префиксы
    # вроде ANTHROPIC_API_KEY и client_secret
    (re.compile(rf"([\w.-]*{_KEYWORDS})\s*[=:]\s*\S+", re.IGNORECASE), r"\1=***"),
    # Аргументы командной строки keytool
    (
        re.compile(r"(-(?:src|dest)?(?:store|key)pass)\s+\S+", re.IGNORECASE),
        r"\1 ***",
    ),
)


def scrub(line: str) -> str:
    """Замаскировать секреты в строке лога."""
    for pattern, replacement in _SECRET_RULES:
        line = pattern.sub(replacement, line)
    return line


class JobReporter:
    """Обновляет статус, шаг и прогресс задачи по ходу выполнения."""

    def __init__(self, job_id: int) -> None:
        self.job_id = job_id

    async def start(self, worker_id: str = "") -> None:
        async with session_scope() as session:
            await session.execute(
                update(Job)
                .where(Job.id == self.job_id)
                .values(
                    status=JobStatus.running,
                    started_at=datetime.now(UTC),
                    worker_id=worker_id,
                    progress_percent=0,
                )
            )

    async def step(self, name: str, percent: int) -> None:
        async with session_scope() as session:
            await session.execute(
                update(Job)
                .where(Job.id == self.job_id)
                .values(current_step=name, progress_percent=max(0, min(percent, 100)))
            )
            session.add(JobLog(job_id=self.job_id, level="step", line=scrub(name)))

    async def progress(self, percent: int) -> None:
        """Обновить только процент без добавления шумной строки в лог."""
        async with session_scope() as session:
            await session.execute(
                update(Job).where(Job.id == self.job_id).values(progress_percent=max(0, min(percent, 100)))
            )

    async def log(self, line: str, level: str = "info") -> None:
        cleaned = scrub(line.rstrip())
        if cleaned:
            async with session_scope() as session:
                session.add(JobLog(job_id=self.job_id, level=level, line=cleaned))

    async def finish(self, *, result: dict | None = None) -> None:
        async with session_scope() as session:
            await session.execute(
                update(Job)
                .where(Job.id == self.job_id)
                .values(
                    status=JobStatus.success,
                    finished_at=datetime.now(UTC),
                    progress_percent=100,
                    current_step="Готово",
                    message="Готово",
                    result_json=result or {},
                )
            )

    async def fail(self, message: str) -> None:
        cleaned = scrub(message)
        async with session_scope() as session:
            await session.execute(
                update(Job)
                .where(Job.id == self.job_id)
                .values(
                    status=JobStatus.failed,
                    finished_at=datetime.now(UTC),
                    message=cleaned[:2000],
                )
            )
            session.add(JobLog(job_id=self.job_id, level="error", line=cleaned))
