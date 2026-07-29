"""Сборщик мусора. В v1 его не было — накопилось 2.3 ГБ в data/ и output/.

Правило: локальную копию можно удалять только если артефакт уже уехал в Drive
(drive_file_id заполнен). Иначе единственная копия исчезнет.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from arq import cron
from sqlalchemy import select, update

from packages.core.settings import get_settings
from packages.core.storage import archive
from packages.db.models import Artifact
from packages.db.session import session_scope


async def collect_garbage(ctx: dict) -> dict[str, int]:
    settings = get_settings()
    freed_bytes = 0
    removed_dirs = 0
    removed_artifacts = 0

    # 1. Рабочие каталоги: временные по определению, чистим по возрасту
    work_deadline = time.time() - settings.work_retention_hours * 3600
    for path in _child_dirs(settings.work_dir):
        if path.stat().st_mtime < work_deadline:
            freed_bytes += _dir_size(path)
            archive.remove_path_if_exists(path)
            removed_dirs += 1

    # 2. Артефакты: только те, что уже в Drive
    output_deadline = datetime.now(UTC) - timedelta(days=settings.output_retention_days)
    async with session_scope() as session:
        rows = await session.execute(
            select(Artifact).where(
                Artifact.created_at < output_deadline,
                Artifact.drive_file_id.is_not(None),
                Artifact.local_path.is_not(None),
            )
        )
        stale = list(rows.scalars())

        for record in stale:
            local = Path(record.local_path or "")
            if local.exists():
                freed_bytes += local.stat().st_size
                archive.remove_path_if_exists(local)
            removed_artifacts += 1

        if stale:
            await session.execute(
                update(Artifact)
                .where(Artifact.id.in_([r.id for r in stale]))
                .values(local_path=None)
            )

    return {
        "freed_mb": round(freed_bytes / 1024**2),
        "removed_work_dirs": removed_dirs,
        "removed_artifacts": removed_artifacts,
    }


def _child_dirs(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return [p for p in root.iterdir() if p.is_dir()]


def _dir_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


# Каждую ночь в 04:00
nightly_cleanup = cron(collect_garbage, hour=4, minute=0, run_at_startup=False)
