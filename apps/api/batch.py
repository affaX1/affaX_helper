"""Разбор файла массового импорта проектов.

Принимает то, в чём люди на самом деле ведут списки: Excel, CSV, обычный
текст. Каждая строка проверяется отдельно и получает свой вердикт — задача
не в том, чтобы принять файл целиком или отвергнуть целиком, а в том, чтобы
показать построчно, что заведётся, а что нет, до того как начнут создаваться
ключи подписи.
"""

from __future__ import annotations

import csv
import io
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import Workbook, load_workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.services import PROJECT_KEY_RE, ServiceError, normalize_key
from packages.core.flutter.project import PACKAGE_RE, sanitize_package_name
from packages.db.models import Project

MAX_ROWS = 500
"""Больше пятисот за раз — почти наверняка не тот файл. Каждая строка это
ещё и генерация ключа подписи, то есть отдельный запуск keytool."""

MAX_NAME = 120  # столько же, сколько в модели

# Что как называют в шапке таблицы. Совпадение по вхождению, а не по равенству:
# «Название приложения» и «name (app)» должны находиться одинаково.
#
# Порядок здесь — часть логики, а не оформление. «name» входит в «packagename»,
# а «app» — в «applicationid», поэтому широкие псевдонимы названия проверяются
# последними: иначе колонка Package name опознаётся как название, шапка
# перестаёт быть шапкой и весь файл читается со сдвигом.
COLUMN_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("package_name", ("пакет", "package", "bundle", "applicationid")),
    ("key", ("ключ", "key", "slug")),
    ("category", ("категор", "category", "genre", "жанр")),
    ("version_name", ("верси", "version")),
    # Логотип проверяется раньше архива: «Файл логотипа» содержит и «файл»,
    # и «логотип», и при обратном порядке уехал бы в колонку архива
    ("logo_name", ("логотип", "лого", "logo", "icon", "иконка")),
    ("zip_name", ("файл", "архив", "file", "zip", "проект")),
    ("name", ("назван", "имя", "приложен", "name", "title", "app")),
)

# Порядок колонок, когда шапки нет. Совпадает с порядком в шаблоне.
POSITIONAL = (
    "name", "package_name", "key", "category", "version_name", "zip_name", "logo_name",
)


@dataclass
class ImportRow:
    line: int
    name: str = ""
    package_name: str = ""
    key: str = ""
    category: str = ""
    version_name: str = ""
    zip_name: str = ""
    logo_name: str = ""
    """Имена файлов из таблицы — способ указать соответствие явно, когда
    файл назван не как приложение."""
    index: int = 0
    """Порядковый номер приложения в списке, с единицы. По нему работает
    сопоставление по нумерации: 3.zip — третье приложение."""
    error: str = ""

    # Заполняются после сопоставления с папкой, в самой таблице их нет
    zip_path: str = ""
    logo_path: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


@dataclass
class ParseResult:
    rows: list[ImportRow] = field(default_factory=list)
    skipped_header: bool = False

    @property
    def valid(self) -> list[ImportRow]:
        return [r for r in self.rows if r.ok]

    @property
    def invalid(self) -> list[ImportRow]:
        return [r for r in self.rows if not r.ok]


class BatchError(ValueError):
    """Ошибка, из-за которой не разобрался весь файл, а не одна строка."""


# --- чтение файла ------------------------------------------------------------ #


def read_table(data: bytes, filename: str) -> list[list[str]]:
    """Файл -> таблица строк. Формат определяется по расширению."""
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    if suffix == "xlsx":
        return _read_xlsx(data)
    if suffix in ("csv", "txt", "tsv"):
        return _read_text(data)
    raise BatchError(
        "Поддерживаются .xlsx, .csv, .txt и .tsv. "
        "Файлы .xls (старый Excel) нужно пересохранить как .xlsx."
    )


def _read_xlsx(data: bytes) -> list[list[str]]:
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl бросает разное на битых файлах
        raise BatchError(f"Не удалось прочитать книгу Excel: {exc}") from exc

    sheet = book.worksheets[0]
    table = []
    for cells in sheet.iter_rows(values_only=True):
        # Числа и даты приводим к строке: package name бывает записан так,
        # что Excel считает его числом, и тогда придёт float
        row = ["" if c is None else str(c).strip() for c in cells]
        if any(row):
            table.append(row)
    book.close()
    return table


def _read_text(data: bytes) -> list[list[str]]:
    text = _decode(data)

    # Разделитель определяем сами, а не через csv.Sniffer: тот на файле из
    # одного столбца или из двух строк уверенно ошибается. Считаем, какой
    # символ встречается в строках стабильнее всего.
    sample = [line for line in text.splitlines() if line.strip()][:20]
    delimiter = max(
        (";", "\t", ",", "|"),
        key=lambda d: sum(line.count(d) for line in sample),
    )
    if not any(d in text for d in (";", "\t", ",", "|")):
        delimiter = ";"  # одна колонка — разделитель не важен

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [[cell.strip() for cell in row] for row in reader if any(c.strip() for c in row)]


def _decode(data: bytes) -> str:
    """Текст в той кодировке, в которой его сохранили.

    utf-8-sig первым не случайно: Excel пишет BOM, и без его снятия первый
    заголовок приезжает с невидимым символом в начале и не совпадает ни с
    одним псевдонимом. cp1251 — то, что получается при «Сохранить как CSV»
    в русском Excel.
    """
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise BatchError("Не удалось определить кодировку файла. Сохрани его в UTF-8 или как .xlsx.")


# --- раскладка колонок --------------------------------------------------------- #


def _match_header(cells: list[str]) -> dict[str, int] | None:
    """Сопоставить шапку с полями. None — если это не шапка, а данные.

    Шапкой считаем строку, в которой опознаны и название, и package: одного
    совпадения мало, иначе строка с приложением «Name Tracker» съелась бы
    как заголовок.
    """
    mapping: dict[str, int] = {}
    for index, cell in enumerate(cells):
        low = cell.strip().lower().replace(" ", "").replace("_", "")
        for field_name, aliases in COLUMN_ALIASES:
            if field_name not in mapping and any(a in low for a in aliases):
                mapping[field_name] = index
                break

    return mapping if {"name", "package_name"} <= mapping.keys() else None


def parse_table(table: list[list[str]]) -> ParseResult:
    if not table:
        raise BatchError("Файл пустой")

    mapping = _match_header(table[0])
    result = ParseResult(skipped_header=mapping is not None)
    if mapping is None:
        mapping = {name: i for i, name in enumerate(POSITIONAL)}
        body = table
        offset = 1
    else:
        body = table[1:]
        offset = 2

    if len(body) > MAX_ROWS:
        raise BatchError(
            f"В файле {len(body)} строк, а за один раз обрабатывается не больше {MAX_ROWS}. "
            f"Раздели файл на части."
        )

    def cell(row: list[str], name: str) -> str:
        index = mapping.get(name)
        return row[index].strip() if index is not None and index < len(row) else ""

    for number, raw in enumerate(body, start=offset):
        result.rows.append(
            _validate(
                ImportRow(
                    line=number,
                    name=cell(raw, "name"),
                    package_name=cell(raw, "package_name"),
                    key=cell(raw, "key"),
                    category=cell(raw, "category"),
                    version_name=cell(raw, "version_name"),
                    zip_name=cell(raw, "zip_name"),
                    logo_name=cell(raw, "logo_name"),
                    index=number - offset + 1,
                )
            )
        )

    _mark_duplicates_within_file(result.rows)
    return result


def _validate(row: ImportRow) -> ImportRow:
    if not row.name:
        row.error = "пустое название"
        return row
    if len(row.name) > MAX_NAME:
        row.error = f"название длиннее {MAX_NAME} символов"
        return row

    if not row.package_name:
        row.error = "пустой package name"
        return row

    row.package_name = sanitize_package_name(row.package_name)
    if not PACKAGE_RE.match(row.package_name):
        row.error = "package name не в виде com.company.app"
        return row

    if row.key:
        try:
            row.key = normalize_key(row.key)
        except ServiceError:
            row.error = "ключ не собирается — оставь пустым, соберётся из названия"
            return row
        if not PROJECT_KEY_RE.match(row.key):
            row.error = "недопустимый ключ"
            return row

    if row.version_name and not _looks_like_version(row.version_name):
        row.error = "версия не в виде 1.0.0"
        return row

    return row


def _looks_like_version(value: str) -> bool:
    parts = value.split(".")
    return len(parts) == 3 and all(p.isdigit() for p in parts)


def _mark_duplicates_within_file(rows: list[ImportRow]) -> None:
    """Повтор package внутри файла — почти всегда копипаста.

    Отмечается второе и последующие вхождения, первое остаётся рабочим:
    так человеку не приходится гадать, какую из двух одинаковых строк
    оставили.
    """
    seen_packages: dict[str, int] = {}
    seen_keys: dict[str, int] = {}

    for row in rows:
        if not row.ok:
            continue
        first = seen_packages.get(row.package_name)
        if first is not None:
            row.error = f"package повторяет строку {first}"
            continue
        seen_packages[row.package_name] = row.line

        if row.key:
            first_key = seen_keys.get(row.key)
            if first_key is not None:
                row.error = f"ключ повторяет строку {first_key}"
                continue
            seen_keys[row.key] = row.line


async def mark_existing(session: AsyncSession, rows: list[ImportRow]) -> None:
    """Отметить строки, которые уже есть в базе.

    Отдельным шагом после разбора, потому что требует базы: сам разбор
    остаётся чистой функцией и тестируется без неё.
    """
    packages = {r.package_name for r in rows if r.ok}
    keys = {r.key for r in rows if r.ok and r.key}

    taken_packages = set()
    if packages:
        taken_packages = set(
            await session.scalars(
                select(Project.package_name).where(Project.package_name.in_(packages))
            )
        )
    taken_keys = set()
    if keys:
        taken_keys = set(await session.scalars(select(Project.key).where(Project.key.in_(keys))))

    for row in rows:
        if not row.ok:
            continue
        if row.package_name in taken_packages:
            row.error = "проект с таким package уже есть"
        elif row.key and row.key in taken_keys:
            row.error = "проект с таким ключом уже есть"


# --- сопоставление с файлами ------------------------------------------------------- #

ZIP_SUFFIXES = (".zip",)
LOGO_SUFFIXES = (".png",)

MAX_CONTAINER_BYTES = 4 * 1024**3
"""Потолок на распаковку архива-контейнера. Без него присланный zip-бомба
на несколько мегабайт разворачивается в терабайты и забивает диск."""


def inbox_dir() -> Path:
    from packages.core.settings import get_settings

    path = get_settings().data_dir / "inbox"
    path.mkdir(parents=True, exist_ok=True)
    return path


def list_inbox() -> list[Path]:
    """Что сейчас лежит в папке. Только файлы верхнего уровня."""
    return sorted(
        p for p in inbox_dir().iterdir()
        if p.is_file() and p.suffix.lower() in ZIP_SUFFIXES + LOGO_SUFFIXES
    )


def member_name(member: zipfile.ZipInfo) -> str:
    """Настоящее имя файла из архива, а не то, что о нём подумал zipfile.

    В ZIP имя хранится либо в UTF-8 — тогда взведён флаг 0x800, — либо «в
    кодировке операционной системы». Во втором случае Python декодирует его
    как cp437, и кириллица превращается в «╨£╨╛╨╣». А флаг не ставят ни zip
    в macOS, ни проводник Windows, то есть ровно те, кем архивы и делают.

    Обратное кодирование в cp437 не теряет данных: эта кодировка отображает
    все 256 байт, поэтому мы получаем исходные байты и разбираем их заново.
    """
    if member.flag_bits & 0x800:
        return member.filename

    raw = member.filename.encode("cp437")
    for encoding in ("utf-8", "cp866", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return member.filename


def is_container(path: Path) -> bool:
    """Архив-контейнер: внутри лежат другие архивы и логотипы, а не проект.

    Отличаем по pubspec.yaml — файлу, который есть в любом Flutter-проекте и
    которого не бывает в папке со сложенными архивами. Проверять по одному
    лишь наличию .zip внутри нельзя: проект вполне может таскать архив с
    ассетами, и распаковать его как контейнер значило бы потерять проект.
    """
    try:
        with zipfile.ZipFile(path) as archive:
            names = [member_name(m) for m in archive.infolist()]
    except (zipfile.BadZipFile, OSError):
        return False

    if any(Path(n).name == "pubspec.yaml" for n in names):
        return False
    return any(Path(n).suffix.lower() in ZIP_SUFFIXES + LOGO_SUFFIXES for n in names)


def expand_container(path: Path) -> list[Path]:
    """Разложить контейнер по папке импорта и убрать сам контейнер.

    Позволяет загрузить пятнадцать приложений одним файлом вместо тридцати:
    складываешь архивы и логотипы в один zip и отдаёшь его целиком.

    Вложенность игнорируется — берётся только имя файла. Раскладка по
    подпапкам у всех своя, а сопоставление всё равно идёт по имени.
    """
    extracted: list[Path] = []
    total = 0

    with zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            name = Path(member_name(member)).name
            if (
                member.is_dir()
                or not name
                or name.startswith(".")  # __MACOSX и прочий служебный мусор
                or Path(name).suffix.lower() not in ZIP_SUFFIXES + LOGO_SUFFIXES
                or (member.external_attr >> 16) & 0o170000 == 0o120000  # симлинк
            ):
                continue

            total += member.file_size
            if total > MAX_CONTAINER_BYTES:
                raise BatchError(
                    f"Содержимое архива больше {MAX_CONTAINER_BYTES // 1024**3} ГБ. "
                    f"Раздели его на части или положи файлы в папку."
                )

            # Имя берётся без пути: member.filename может содержать ../ и
            # увести запись куда угодно за пределы папки импорта
            target = inbox_dir() / name
            with archive.open(member) as source, target.open("wb") as handle:
                shutil.copyfileobj(source, handle, length=1024 * 1024)
            extracted.append(target)

    path.unlink(missing_ok=True)
    return extracted


def expand_containers() -> list[Path]:
    """Разложить все контейнеры, которые есть в папке. Возвращает извлечённое."""
    extracted: list[Path] = []
    for path in list_inbox():
        if path.suffix.lower() in ZIP_SUFFIXES and is_container(path):
            extracted.extend(expand_container(path))
    return extracted


def _match_tokens(value: str) -> str:
    """Строку к виду, в котором её можно сравнивать.

    Одна и та же функция применяется и к имени файла, и к полям строки,
    поэтому «Детские сказки.zip», «detskie_skazki.zip» и «Detskie Skazki.ZIP»
    попадают в одну и ту же строку таблицы.
    """
    from apps.api.services import transliterate

    return re.sub(r"[^a-z0-9]+", "", transliterate(value).lower())


def _row_aliases(row: ImportRow) -> set[str]:
    """Все имена, под которыми файл может относиться к этой строке.

    Ключ сюда не входит просто так: он собирается из названия автоматически,
    и человек не может заранее знать, как назвать файл. Зато package и его
    последняя часть — то, что он видит и пишет.
    """
    aliases = {_match_tokens(row.name), _match_tokens(row.package_name)}
    if row.key:
        aliases.add(_match_tokens(row.key))
    if "." in row.package_name:
        aliases.add(_match_tokens(row.package_name.rsplit(".", 1)[-1]))
    return {a for a in aliases if a}


def attach_files(rows: list[ImportRow], files: list[Path]) -> list[Path]:
    """Разложить файлы по строкам. Возвращает то, что никому не подошло.

    Три способа связать файл со строкой, в порядке убывания приоритета:

    1. Имя, указанное в таблице («Файл проекта», «Файл логотипа»).
       Побеждает всегда: если человек написал имя явно, догадки неуместны.
    2. Название приложения, package или его последняя часть.
    3. Порядковый номер: 3.zip — третье приложение в списке.

    Приоритет именно такой, а не по порядку строк: без него приложение с
    названием «2048» перетягивало бы на себя файл 2048.zip, предназначенный
    двухтысячной строке, — и наоборот.

    Неопознанные файлы возвращаются, а не игнорируются молча: «положил архив,
    а сборка не запустилась» — ровно та ошибка, которую невозможно найти,
    если о ней не сказать.
    """
    explicit: dict[str, ImportRow] = {}
    natural: dict[str, ImportRow] = {}
    ordinal: dict[str, ImportRow] = {}

    for row in rows:
        for name in (row.zip_name, row.logo_name):
            if name:
                # Расширение в таблице можно и не писать: «namoz_v3» и
                # «namoz_v3.zip» означают одно и то же
                explicit.setdefault(_match_tokens(Path(name).stem), row)
        for alias in _row_aliases(row):
            natural.setdefault(alias, row)
        if row.index:
            ordinal.setdefault(str(row.index), row)

    unmatched = []
    for path in files:
        token = _match_tokens(path.stem)
        # lstrip("0"): файлы нумеруют и «01.zip», и «1.zip»
        row = explicit.get(token) or natural.get(token) or ordinal.get(token.lstrip("0"))
        if row is None:
            unmatched.append(path)
            continue
        if path.suffix.lower() in ZIP_SUFFIXES:
            row.zip_path = str(path)
        else:
            row.logo_path = str(path)
    return unmatched


def safe_source(path_str: str) -> Path | None:
    """Путь к файлу, если он действительно лежит в папке импорта.

    Пути едут через скрытое поле формы, то есть приходят из браузера. Без
    этой проверки подставленный `/Users/affa/.ssh/id_rsa` ушёл бы в сборку
    как архив проекта, а `../../.env` — как логотип. resolve() до сравнения
    обязателен: без него `inbox/../../secrets` проходит проверку на префикс.
    """
    if not path_str:
        return None
    try:
        path = Path(path_str).resolve()
        root = inbox_dir().resolve()
    except OSError:
        return None

    if not path.is_file() or not path.is_relative_to(root):
        return None
    return path


def stage(source: Path, target: Path) -> Path:
    """Перенести файл из папки импорта туда, где его возьмёт сборщик.

    Именно перенести и именно до постановки задачи. Сборка читает архив
    позже, уже своим процессом: файл, оставленный в папке импорта, к тому
    моменту либо подхватится следующим импортом, либо будет убран — и
    сборка упадёт на распаковке с «файл не найден».

    Перенос, а не копирование: полсотни архивов по двадцать мегабайт —
    это гигабайт, который незачем держать в двух местах.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    shutil.move(str(source), target)  # move, а не rename: папки могут быть на разных дисках
    return target


# --- перенос между шагами -------------------------------------------------------- #

# Разделитель — символ, которого не может быть ни в названии, ни в package:
# табуляция и точка с запятой в названии приложения вполне встречаются.
_SEP = "\x1f"


def to_payload(rows: list[ImportRow]) -> str:
    """Список для скрытого поля формы подтверждения.

    Файл между шагами не хранится: временный файл пришлось бы чистить, а на
    ошибке — не забыть удалить. Пятьсот строк это около 30 КБ — столько
    форма переносит без всяких сложностей.
    """
    return "\n".join(
        _SEP.join(
            (
                str(r.line), str(r.index), r.name, r.package_name, r.key,
                r.category, r.version_name, r.zip_name, r.logo_name,
                r.zip_path, r.logo_path,
            )
        )
        for r in rows
    )


def from_payload(payload: str) -> list[ImportRow]:
    """Разобрать скрытое поле обратно и проверить заново.

    Проверка повторяется не из перестраховки: между показом предпросмотра и
    нажатием кнопки проходит время, а содержимое формы приходит из браузера
    и может быть каким угодно.
    """
    rows = []
    for line in payload.splitlines():
        if not line.strip():
            continue
        parts = line.split(_SEP)
        if len(parts) != 11:
            continue
        (number, index, name, package_name, key, category,
         version_name, zip_name, logo_name, zip_path, logo_path) = parts
        rows.append(
            _validate(
                ImportRow(
                    line=int(number) if number.isdigit() else 0,
                    index=int(index) if index.isdigit() else 0,
                    name=name,
                    package_name=package_name,
                    key=key,
                    category=category,
                    version_name=version_name,
                    zip_name=zip_name,
                    logo_name=logo_name,
                    # Пути проверяются при использовании, а не здесь:
                    # к моменту подтверждения файл могли убрать
                    zip_path=zip_path,
                    logo_path=logo_path,
                )
            )
        )

    _mark_duplicates_within_file(rows)
    return rows


# --- шаблоны ------------------------------------------------------------------- #

TEMPLATE_HEADER = (
    "Название", "Package name", "Ключ", "Категория", "Версия",
    "Файл проекта", "Файл логотипа",
)
TEMPLATE_EXAMPLE = (
    ("Детские сказки", "com.affax.skazki", "", "Книги", "", "", ""),
    ("Water Reminder", "com.affax.water", "", "Здоровье", "1.0.0", "", ""),
    (
        "Daily Focus", "com.affax.dailyfocus", "daily_focus", "Продуктивность", "1.0.0",
        "daily_focus.zip", "daily_focus_icon.png",
    ),
)


def template_xlsx() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Проекты"
    sheet.append(list(TEMPLATE_HEADER))
    for row in TEMPLATE_EXAMPLE:
        sheet.append(list(row))

    for column, width in zip("ABCDEFG", (28, 30, 18, 16, 12, 22, 22), strict=True):
        sheet.column_dimensions[column].width = width

    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def template_csv() -> bytes:
    """CSV для Excel: точка с запятой и BOM.

    С запятой русский Excel сложит всю строку в первую ячейку, а без BOM
    покажет кириллицу кракозябрами. Это тот случай, когда «правильный»
    вариант открывается неправильно.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(TEMPLATE_HEADER)
    writer.writerows(TEMPLATE_EXAMPLE)
    return b"\xef\xbb\xbf" + buffer.getvalue().encode("utf-8")
