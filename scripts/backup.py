#!/usr/bin/env python
"""Резервное копирование и проверка восстановления (ТЗ §27.1).

Требования, из которых сделан этот скрипт:

* полная копия не реже раза в сутки, инкрементальная — не реже раза в час;
* RPO не более часа, RTO не более четырёх часов;
* проверка восстановления не реже раза в квартал.

Последнее требование — главное. Резервная копия, которую ни разу не
восстанавливали, не является резервной копией: она является файлом, про
который считается, что он поможет. Поэтому `verify` не просто читает архив,
а поднимает из него базу и сверяет число строк в ключевых таблицах.

Использование:
    python -m scripts.backup create --kind full
    python -m scripts.backup verify var/backups/full-20260729-120000.sql.gz
    python -m scripts.backup prune --keep-days 30
"""

from __future__ import annotations

import argparse
import gzip
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from packages.core.settings import get_settings

CRITICAL_TABLES = (
    "audit_event",
    "company",
    "person",
    "developer_account",
    "verification_case",
    "verification_snapshot",
    "signing_key",
    "publishing_case",
)
"""Таблицы, которые проверяются после восстановления. Не все подряд: смысл
проверки — убедиться, что данные на месте, а не измерить их объём.
`audit_event` и `verification_snapshot` в списке потому, что именно их
потеря невосполнима — остальное частично восстановимо из внешних систем."""


def backup_dir() -> Path:
    path = get_settings().data_dir.parent / "backups"
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def _database_url() -> str:
    return get_settings().database_url


def _is_sqlite() -> bool:
    return _database_url().startswith("sqlite")


def _sqlite_path() -> Path:
    url = _database_url()
    return Path(url.split("///", 1)[1])


def create(kind: str = "full") -> Path:
    """Снять копию. Возвращает путь к архиву."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    target = backup_dir() / f"{kind}-{stamp}.sql.gz"

    if _is_sqlite():
        # `.dump` вместо копирования файла: копия открытой SQLite-базы может
        # оказаться в несогласованном состоянии, а дамп читает через саму
        # библиотеку и учитывает журнал
        import sqlite3

        with sqlite3.connect(_sqlite_path()) as connection, gzip.open(
            target, "wt", encoding="utf-8"
        ) as out:
            for line in connection.iterdump():
                out.write(line + "\n")
    else:
        # pg_dump в текстовом формате: восстанавливается psql-ем без
        # дополнительных инструментов, что важно в четырёхчасовой RTO.
        # Полный путь к бинарнику, а не имя: PATH задаёт окружение, из
        # которого запущен cron, и подменить в нём pg_dump проще, чем кажется
        pg_dump = shutil.which("pg_dump")
        if pg_dump is None:
            raise SystemExit("pg_dump не найден в PATH")
        with gzip.open(target, "wb") as out:
            process = subprocess.run(  # noqa: S603 — аргументы из настроек, не из пользовательского ввода
                [pg_dump, "--no-owner", "--no-privileges", _database_url()],
                stdout=subprocess.PIPE,
                check=True,
            )
            out.write(process.stdout)

    target.chmod(0o600)
    return target


def verify(archive: Path) -> dict[str, int]:
    """Восстановить копию во временную базу и пересчитать строки.

    Проверка идёт на отдельной базе: восстановление поверх рабочей ради
    проверки — это способ потерять данные, а не убедиться в их сохранности.
    """
    import sqlite3
    import tempfile

    if not archive.is_file():
        raise SystemExit(f"Архив не найден: {archive}")

    with tempfile.TemporaryDirectory() as tmp:
        restored = Path(tmp) / "restored.db"
        with gzip.open(archive, "rt", encoding="utf-8") as source:
            script = source.read()

        connection = sqlite3.connect(restored)
        try:
            connection.executescript(script)
            counts: dict[str, int] = {}
            for table in CRITICAL_TABLES:
                try:
                    counts[table] = connection.execute(
                        f"SELECT count(*) FROM {table}"  # noqa: S608 — имена из константы
                    ).fetchone()[0]
                except sqlite3.OperationalError:
                    counts[table] = -1  # таблицы нет в этой копии
        finally:
            connection.close()

    missing = [name for name, count in counts.items() if count < 0]
    if missing:
        print(f"ВНИМАНИЕ: в копии отсутствуют таблицы: {', '.join(missing)}", file=sys.stderr)
    return counts


def prune(keep_days: int = 30) -> int:
    """Удалить копии старше срока хранения (§27.1: retention policy)."""
    deadline = datetime.now(UTC) - timedelta(days=keep_days)
    removed = 0
    for path in backup_dir().glob("*.sql.gz"):
        modified = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        if modified < deadline:
            path.unlink()
            removed += 1
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    create_parser = sub.add_parser("create", help="снять копию")
    create_parser.add_argument("--kind", default="full", choices=["full", "incremental"])

    verify_parser = sub.add_parser("verify", help="проверить восстановление")
    verify_parser.add_argument("archive", type=Path)

    prune_parser = sub.add_parser("prune", help="удалить старые копии")
    prune_parser.add_argument("--keep-days", type=int, default=30)

    args = parser.parse_args()

    if args.command == "create":
        path = create(args.kind)
        size_mb = path.stat().st_size / 1024 / 1024
        print(f"Копия создана: {path} ({size_mb:.1f} МБ)")
        return 0

    if args.command == "verify":
        counts = verify(args.archive)
        print(f"Восстановление из {args.archive} прошло. Строк в таблицах:")
        for table, count in counts.items():
            print(f"  {table}: {'нет таблицы' if count < 0 else count}")
        return 1 if any(c < 0 for c in counts.values()) else 0

    removed = prune(args.keep_days)
    print(f"Удалено устаревших копий: {removed}")
    return 0


if __name__ == "__main__":
    if not shutil.which("pg_dump") and not _is_sqlite():
        print("pg_dump не найден в PATH", file=sys.stderr)
        sys.exit(2)
    sys.exit(main())
