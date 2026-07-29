"""Jinja2 с автоэкранированием — замена самописного шаблонизатора v1.

В v1 `render_template` делал `html.replace("{{ key }}", str(value))`
(`app/templates.py:9`): без экранирования, без наследования, без циклов.
Любая пользовательская строка в шаблоне была потенциальным XSS.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fastapi.templating import Jinja2Templates

templates = Jinja2Templates(directory="apps/api/templates")

_STATIC_DIR = Path("apps/api/static")


def static_version(filename: str = "style.css") -> str:
    """Метка версии файла для обхода кэша браузера.

    Без неё браузер продолжает показывать старый CSS после правок — в том
    числе не видит новых тем, — и приходится вручную делать жёсткую
    перезагрузку. Берём время изменения файла: меняется ровно тогда, когда
    меняется содержимое.
    """
    try:
        return str(int((_STATIC_DIR / filename).stat().st_mtime))
    except OSError:
        return "0"


templates.env.globals["static_version"] = static_version


def human_size(value: int | None) -> str:
    if not value:
        return "—"
    size = float(value)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if size < 1024 or unit == "ГБ":
            return f"{size:.0f} {unit}" if unit in ("Б", "КБ") else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} ГБ"


def human_time(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.strftime("%d.%m.%Y %H:%M")


def duration(start: datetime | None, end: datetime | None) -> str:
    if not start or not end:
        return "—"
    total = int((end - start).total_seconds())
    minutes, seconds = divmod(total, 60)
    return f"{minutes} мин {seconds} с" if minutes else f"{seconds} с"


def short_fingerprint(value: str | None) -> str:
    """SHA-256 целиком нечитаем; показываем первые и последние байты."""
    if not value:
        return "—"
    parts = value.split(":")
    if len(parts) < 8:
        return value
    return ":".join(parts[:4]) + "…" + ":".join(parts[-2:])


def plural(count: int, one: str, few: str, many: str) -> str:
    """Русское склонение: 1 артефакт, 2 артефакта, 5 артефактов.

    Формы «мало» и «много» различаются, поэтому двух вариантов не хватает:
    11–14 идут по форме «много» несмотря на последнюю цифру.
    """
    if count % 100 in range(11, 15):
        form = many
    elif count % 10 == 1:
        form = one
    elif count % 10 in (2, 3, 4):
        form = few
    else:
        form = many
    return f"{count} {form}"


templates.env.filters["plural"] = plural
templates.env.filters["human_size"] = human_size
templates.env.filters["human_time"] = human_time
templates.env.filters["duration"] = duration
templates.env.filters["short_fingerprint"] = short_fingerprint
