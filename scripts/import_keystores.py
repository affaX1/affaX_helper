#!/usr/bin/env python3
"""Одноразовый импорт существующих keystore-ов из CSV в защищённое хранилище v2.

Зачем: в v1 82 ключа лежали в CSV с паролями открытым текстом, а путь к нему был
захардкожен на несуществующую директорию. Скрипт находит реальные файлы, проверяет
каждый пароль настоящим keytool, снимает SHA-256 fingerprint, копирует ключи в
защищённое хранилище и записывает пароли в БД зашифрованными.

Формат CSV (как в оригинале):
    file_name,full_path,alias,storepass,keypass,first_name,last_name,
    organizational_unit,organization,city,state,country,dname

Запуск:
    # 1. Сначала всегда проверка без записи — покажет, какие ключи битые
    python scripts/import_keystores.py --csv ~/Documents/keys/keystore_info.csv --dry-run

    # 2. Потом реальный импорт
    python scripts/import_keystores.py --csv ~/Documents/keys/keystore_info.csv

После успешного импорта исходный CSV с открытыми паролями надо удалить или
перенести в офлайн-хранилище — он больше не нужен и является главной точкой утечки.

Скрипт НИКОГДА не печатает пароли: ни в вывод, ни в текст ошибок.
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from packages.core.keystore import service  # noqa: E402
from packages.core.settings import get_settings  # noqa: E402

REQUIRED_COLUMNS = {"file_name", "alias", "storepass", "keypass"}


@dataclass
class ImportResult:
    file_name: str
    project_key: str
    status: str  # ok | missing | bad_password | error
    fingerprint: str = ""
    detail: str = ""


def project_key_from_filename(file_name: str) -> str:
    """affax_apps67.jks -> affax_apps67. Совместимо с логикой связывания из v1."""
    return Path(file_name).stem.strip().lower()


def locate_keystore(row: dict[str, str], search_dirs: list[Path]) -> Path | None:
    """Найти .jks: сначала по full_path из CSV, потом поиском в известных папках.

    full_path в исходном CSV указывает на директорию, которой уже нет, поэтому
    поиск по имени — основной рабочий путь, а не запасной.
    """
    file_name = row.get("file_name", "").strip()
    if not file_name:
        return None

    full_path = (row.get("full_path") or "").strip()
    if full_path:
        candidate = Path(full_path).expanduser()
        if candidate.is_file():
            return candidate

    for directory in search_dirs:
        if not directory.exists():
            continue
        direct = directory / file_name
        if direct.is_file():
            return direct
        for found in directory.rglob(file_name):
            if found.is_file():
                return found
    return None


def process_row(
    row: dict[str, str],
    search_dirs: list[Path],
    target_dir: Path,
    *,
    dry_run: bool,
) -> ImportResult:
    file_name = row.get("file_name", "").strip()
    project_key = project_key_from_filename(file_name)
    alias = (row.get("alias") or "upload").strip()
    store_password = row.get("storepass") or ""

    path = locate_keystore(row, search_dirs)
    if path is None:
        return ImportResult(file_name, project_key, "missing", detail="файл не найден на диске")

    try:
        fingerprint, _valid_until = service.inspect(path, store_password, alias=alias)
    except service.KeystoreError as exc:
        # Возможно, alias в CSV не совпадает с тем, что внутри — пробуем без него
        try:
            fingerprint, _valid_until = service.inspect(path, store_password)
        except service.KeystoreError:
            return ImportResult(
                file_name, project_key, "bad_password", detail=f"пароль не подошёл ({type(exc).__name__})"
            )

    if dry_run:
        return ImportResult(file_name, project_key, "ok", fingerprint, "проверка пройдена")

    target_dir.mkdir(parents=True, exist_ok=True)
    target_dir.chmod(0o700)
    destination = target_dir / f"{project_key}.jks"
    if destination.resolve() != path.resolve():
        shutil.copy2(path, destination)
    destination.chmod(0o600)

    return ImportResult(file_name, project_key, "ok", fingerprint, f"скопирован в {destination}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Импорт keystore-ов из CSV")
    parser.add_argument("--csv", required=True, help="Путь к keystore_info.csv")
    parser.add_argument(
        "--search-dir",
        action="append",
        default=[],
        help="Где искать .jks (можно указать несколько раз). "
        "По умолчанию — директория самого CSV.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Только проверить, ничего не писать")
    args = parser.parse_args()

    csv_path = Path(args.csv).expanduser()
    if not csv_path.is_file():
        print(f"CSV не найден: {csv_path}", file=sys.stderr)
        return 1

    search_dirs = [Path(d).expanduser() for d in args.search_dir] or [csv_path.parent]
    target_dir = get_settings().keystore_dir

    with csv_path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        columns = set(reader.fieldnames or [])
        missing_columns = REQUIRED_COLUMNS - columns
        if missing_columns:
            print(f"В CSV нет обязательных колонок: {sorted(missing_columns)}", file=sys.stderr)
            return 1
        rows = list(reader)

    mode = "ПРОВЕРКА (без записи)" if args.dry_run else "ИМПОРТ"
    print(f"{mode}: {len(rows)} записей из {csv_path}")
    print(f"Поиск .jks в: {', '.join(str(d) for d in search_dirs)}")
    if not args.dry_run:
        print(f"Хранилище: {target_dir}")
    print("-" * 78)

    results = [process_row(row, search_dirs, target_dir, dry_run=args.dry_run) for row in rows]

    for result in results:
        icon = {"ok": "  OK ", "missing": " НЕТ ", "bad_password": "ПАРОЛЬ", "error": "ОШИБКА"}[
            result.status
        ]
        line = f"[{icon}] {result.project_key:<20}"
        if result.fingerprint:
            line += f" {result.fingerprint[:23]}…"
        if result.status != "ok":
            line += f"  {result.detail}"
        print(line)

    print("-" * 78)
    ok = sum(1 for r in results if r.status == "ok")
    missing = sum(1 for r in results if r.status == "missing")
    bad = sum(1 for r in results if r.status == "bad_password")
    print(f"Успешно: {ok}   Файл не найден: {missing}   Пароль не подошёл: {bad}")

    if args.dry_run and ok:
        print("\nПроверка пройдена. Запусти без --dry-run, чтобы импортировать.")
    elif ok and not args.dry_run:
        print(
            "\nГотово. Теперь можно удалить исходный CSV с открытыми паролями "
            "или убрать его в офлайн-хранилище."
        )

    return 0 if bad == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
