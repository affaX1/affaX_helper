"""Разбор файла массового импорта.

Файлы делают в Excel, а Excel делает с ними вещи: пишет BOM, сохраняет CSV
через точку с запятой в cp1251, превращает похожее на число в число. Всё это
проверяется здесь, потому что вживую оно выглядит как «импорт не работает»
без единой подсказки почему.
"""

from __future__ import annotations

import csv
import io

import pytest
import pytest_asyncio
from openpyxl import Workbook, load_workbook
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.api import batch
from packages.db.models import Base, Project


def _xlsx(rows: list[list]) -> bytes:
    book = Workbook()
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _csv(rows: list[list[str]], *, delimiter: str = ";", encoding: str = "utf-8", bom: bool = False):
    buffer = io.StringIO()
    csv.writer(buffer, delimiter=delimiter, lineterminator="\n").writerows(rows)
    data = buffer.getvalue().encode(encoding)
    return (b"\xef\xbb\xbf" + data) if bom else data


def _parse(data: bytes, filename: str) -> batch.ParseResult:
    return batch.parse_table(batch.read_table(data, filename))


HEADER = ["Название", "Package name", "Ключ", "Категория", "Версия"]
ROW = ["Baby Care", "com.affax.baby", "", "Здоровье", ""]


# --- форматы ------------------------------------------------------------------ #


def test_reads_xlsx():
    result = _parse(_xlsx([HEADER, ROW]), "list.xlsx")

    assert result.skipped_header
    assert [r.name for r in result.valid] == ["Baby Care"]


def test_reads_csv_with_semicolon():
    """Русский Excel сохраняет CSV именно так."""
    result = _parse(_csv([HEADER, ROW]), "list.csv")
    assert [r.package_name for r in result.valid] == ["com.affax.baby"]


def test_reads_csv_with_comma():
    result = _parse(_csv([HEADER, ROW], delimiter=","), "list.csv")
    assert [r.package_name for r in result.valid] == ["com.affax.baby"]


def test_reads_tab_separated_txt():
    result = _parse(_csv([HEADER, ROW], delimiter="\t"), "list.txt")
    assert [r.package_name for r in result.valid] == ["com.affax.baby"]


def test_bom_does_not_break_header():
    """С BOM первый заголовок приезжает с невидимым символом и не совпадает
    ни с одним псевдонимом — шапка тогда читается как данные."""
    result = _parse(_csv([HEADER, ROW], bom=True), "list.csv")

    assert result.skipped_header
    assert len(result.valid) == 1


def test_reads_cp1251():
    """То, что получается при «Сохранить как CSV» в русском Excel."""
    result = _parse(_csv([HEADER, ROW], encoding="cp1251"), "list.csv")

    assert result.valid[0].category == "Здоровье"


def test_rejects_unknown_extension():
    with pytest.raises(batch.BatchError, match="xlsx"):
        batch.read_table(b"whatever", "list.xls")


def test_rejects_broken_xlsx():
    with pytest.raises(batch.BatchError):
        batch.read_table(b"not a workbook at all", "list.xlsx")


def test_rejects_empty_file():
    with pytest.raises(batch.BatchError, match="пустой"):
        _parse(_csv([]), "list.csv")


# --- шапка и порядок колонок ---------------------------------------------------- #


def test_works_without_header():
    result = _parse(_csv([ROW]), "list.csv")

    assert not result.skipped_header
    assert result.valid[0].name == "Baby Care"
    assert result.valid[0].line == 1


def test_header_may_be_in_english():
    result = _parse(_csv([["Name", "Package", "Key", "Category", "Version"], ROW]), "list.csv")
    assert result.skipped_header


def test_column_order_does_not_matter():
    """С шапкой колонки ищутся по названию, а не по месту."""
    result = _parse(
        _csv([["Package name", "Название"], ["com.affax.baby", "Baby Care"]]), "list.csv"
    )

    row = result.valid[0]
    assert row.name == "Baby Care"
    assert row.package_name == "com.affax.baby"


def test_app_named_like_a_column_is_not_eaten_as_header():
    """«Name Tracker» в первой строке не должно съедаться как заголовок —
    иначе молча пропадёт первое приложение из списка."""
    result = _parse(_csv([["Name Tracker", "com.affax.tracker"], ROW]), "list.csv")

    assert not result.skipped_header
    assert [r.name for r in result.valid] == ["Name Tracker", "Baby Care"]


# --- числа из Excel -------------------------------------------------------------- #


def test_numeric_cell_becomes_text():
    """Excel сам решает, что похоже на число. Название «2048» должно дойти
    названием, а не как 2048 или 2048.0."""
    result = _parse(_xlsx([HEADER, [2048, "com.affax.game", None, None, None]]), "list.xlsx")

    assert result.valid[0].name == "2048"


def test_empty_cells_do_not_crash():
    result = _parse(_xlsx([HEADER, ["Baby Care", "com.affax.baby", None, None, None]]), "list.xlsx")

    assert result.valid[0].key == ""
    assert result.valid[0].category == ""


# --- построчная проверка ---------------------------------------------------------- #


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (["", "com.affax.x"], "пустое название"),
        (["Baby Care", ""], "пустой package name"),
        (["Baby Care", "простотекст"], "package name не в виде"),
        (["Baby Care", "com.affax.baby", "", "", "1.0"], "версия не в виде"),
        (["Ф" * 200, "com.affax.x"], "длиннее"),
    ],
)
def test_bad_row_is_marked_not_fatal(row, expected):
    """Одна плохая строка не должна отменять весь файл: остальные заведутся."""
    result = _parse(_csv([HEADER, row, ROW]), "list.csv")

    assert expected in result.invalid[0].error
    assert len(result.valid) == 1


def test_error_names_the_line_number():
    """Без номера строки в файле на пятьсот позиций ошибку не найти."""
    result = _parse(_csv([HEADER, ROW, ["", "com.affax.x"]]), "list.csv")

    assert result.invalid[0].line == 3


def test_duplicate_package_inside_file():
    result = _parse(_csv([HEADER, ROW, ROW]), "list.csv")

    assert len(result.valid) == 1
    assert "повторяет строку 2" in result.invalid[0].error


def test_duplicate_key_inside_file():
    rows = [
        ["A", "com.affax.a", "same_key"],
        ["B", "com.affax.b", "same_key"],
    ]
    result = _parse(_csv([HEADER, *rows]), "list.csv")

    assert "ключ повторяет" in result.invalid[0].error


def test_too_many_rows_is_fatal():
    rows = [[f"App {i}", f"com.affax.a{i}"] for i in range(batch.MAX_ROWS + 1)]
    with pytest.raises(batch.BatchError, match="не больше"):
        _parse(_csv([HEADER, *rows]), "list.csv")


# --- сверка с базой ---------------------------------------------------------------- #


@pytest_asyncio.fixture
async def session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/batch.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        db.add(Project(key="baby_care", name="Baby Care", package_name="com.affax.baby"))
        await db.flush()
        yield db
    await engine.dispose()


async def test_existing_package_is_marked(session):
    result = _parse(_csv([HEADER, ROW]), "list.csv")
    await batch.mark_existing(session, result.rows)

    assert "package уже есть" in result.rows[0].error


async def test_existing_key_is_marked(session):
    result = _parse(_csv([HEADER, ["New App", "com.affax.new", "baby_care"]]), "list.csv")
    await batch.mark_existing(session, result.rows)

    assert "ключом уже есть" in result.rows[0].error


async def test_new_rows_stay_valid(session):
    result = _parse(_csv([HEADER, ["New App", "com.affax.new"]]), "list.csv")
    await batch.mark_existing(session, result.rows)

    assert result.rows[0].ok


# --- перенос между шагами ------------------------------------------------------------ #


def test_payload_survives_round_trip():
    result = _parse(_csv([HEADER, ROW]), "list.csv")
    restored = batch.from_payload(batch.to_payload(result.valid))

    assert [(r.name, r.package_name, r.category) for r in restored] == [
        ("Baby Care", "com.affax.baby", "Здоровье")
    ]


def test_payload_survives_separators_in_name():
    """В названии приложения встречаются и точка с запятой, и табуляция —
    на них разделитель полей ломаться не должен."""
    rows = [batch.ImportRow(line=2, name="Игры; всё\tсразу", package_name="com.affax.x")]
    restored = batch.from_payload(batch.to_payload(rows))

    assert restored[0].name == "Игры; всё\tсразу"


def test_payload_is_revalidated():
    """Содержимое формы приходит из браузера, поэтому проверяется заново."""
    tampered = batch._SEP.join(["2", "1", "Hacked", "не package", "", "", "", "", "", "", ""])

    assert batch.from_payload(tampered)[0].ok is False


def test_payload_ignores_garbage_lines():
    assert batch.from_payload("мусор\n\nещё мусор") == []


# --- шаблоны --------------------------------------------------------------------------- #


def test_xlsx_template_parses_back():
    """Шаблон обязан проходить собственный разбор — иначе он учит неверному."""
    result = _parse(batch.template_xlsx(), "template.xlsx")

    assert result.skipped_header
    assert len(result.valid) == len(batch.TEMPLATE_EXAMPLE)


def test_csv_template_parses_back():
    result = _parse(batch.template_csv(), "template.csv")

    assert result.skipped_header
    assert len(result.valid) == len(batch.TEMPLATE_EXAMPLE)


def test_csv_template_is_excel_friendly():
    """BOM и точка с запятой: без них русский Excel показывает кракозябры и
    сваливает строку в одну ячейку."""
    data = batch.template_csv()

    assert data.startswith(b"\xef\xbb\xbf")
    assert b";" in data


def test_xlsx_template_opens_as_workbook():
    book = load_workbook(io.BytesIO(batch.template_xlsx()))
    assert book.active.title == "Проекты"


# --- сопоставление с архивами --------------------------------------------------------- #


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    """Своя папка импорта на каждый тест: иначе тесты видят файлы друг друга."""
    from packages.core.settings import get_settings

    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    path = batch.inbox_dir()

    def put(name: str) -> object:
        target = path / name
        target.write_bytes(b"PK\x03\x04" if name.endswith(".zip") else b"\x89PNG")
        return target

    put.dir = path
    return put


def _rows(*pairs) -> list[batch.ImportRow]:
    return [
        batch.ImportRow(line=i + 1, index=i, name=n, package_name=p)
        for i, (n, p) in enumerate(pairs, start=1)
    ]


def test_archive_matches_by_name(inbox):
    inbox("Baby Care.zip")
    rows = _rows(("Baby Care", "com.affax.baby"))

    assert batch.attach_files(rows, batch.list_inbox()) == []
    assert rows[0].zip_path.endswith("Baby Care.zip")


def test_archive_matches_transliterated_name(inbox):
    """Файл называют латиницей, а приложение — по-русски. Это должно
    сойтись: иначе придётся переименовывать полсотни архивов вручную."""
    inbox("detskie_skazki.zip")
    rows = _rows(("Детские сказки", "com.affax.skazki"))

    batch.attach_files(rows, batch.list_inbox())
    assert rows[0].zip_path.endswith("detskie_skazki.zip")


@pytest.mark.parametrize(
    "filename",
    ["Baby Care.zip", "baby care.zip", "BABY-CARE.zip", "baby_care.ZIP",
     "com.affax.baby.zip", "baby.zip"],
)
def test_matching_is_forgiving(inbox, filename):
    inbox(filename)
    rows = _rows(("Baby Care", "com.affax.baby"))

    batch.attach_files(rows, batch.list_inbox())
    assert rows[0].zip_path, f"{filename} не подошёл"


def test_logo_matches_the_same_way(inbox):
    inbox("Baby Care.zip")
    inbox("baby_care.png")
    rows = _rows(("Baby Care", "com.affax.baby"))

    batch.attach_files(rows, batch.list_inbox())
    assert rows[0].zip_path.endswith(".zip")
    assert rows[0].logo_path.endswith(".png")


def test_explicit_file_column_wins_over_guessing(inbox):
    """Способ указать соответствие явно, когда архив назван не как
    приложение — например, с номером версии."""
    inbox("namoz_v3.zip")
    rows = _rows(("Namoz vaqtlari", "com.affax.namoz"))
    rows[0].zip_name = "namoz_v3"

    batch.attach_files(rows, batch.list_inbox())
    assert rows[0].zip_path.endswith("namoz_v3.zip")


def test_unmatched_files_are_reported(inbox):
    """«Положил архив, а сборка не запустилась» — ошибка, которую невозможно
    найти, если о ней не сказать."""
    inbox("Baby Care.zip")
    inbox("непонятный.zip")
    rows = _rows(("Baby Care", "com.affax.baby"))

    unmatched = batch.attach_files(rows, batch.list_inbox())
    assert [p.name for p in unmatched] == ["непонятный.zip"]


def test_row_without_archive_is_not_an_error(inbox):
    """Проект без архива — нормальный случай: код загрузят позже."""
    rows = _rows(("Baby Care", "com.affax.baby"))
    batch.attach_files(rows, batch.list_inbox())

    assert rows[0].ok
    assert rows[0].zip_path == ""


# --- защита путей ----------------------------------------------------------------------- #


def test_safe_source_accepts_file_in_inbox(inbox):
    path = inbox("Baby Care.zip")
    assert batch.safe_source(str(path)) == path.resolve()


@pytest.mark.parametrize("outsider", ["/etc/passwd", "/Users/affa/.ssh/id_rsa"])
def test_safe_source_rejects_paths_outside_inbox(inbox, outsider):
    """Пути едут через скрытое поле формы, то есть приходят из браузера.
    Без этой проверки подставленный путь ушёл бы в сборку как архив."""
    assert batch.safe_source(outsider) is None


def test_safe_source_rejects_traversal(inbox, tmp_path):
    """resolve() до сравнения обязателен: без него inbox/../secret проходит
    проверку на префикс."""
    secret = tmp_path / "secret.zip"
    secret.write_bytes(b"PK")

    assert batch.safe_source(str(inbox.dir / ".." / "secret.zip")) is None


def test_safe_source_rejects_missing_file(inbox):
    assert batch.safe_source(str(inbox.dir / "нет такого.zip")) is None


def test_safe_source_rejects_empty():
    assert batch.safe_source("") is None


# --- перенос к проекту ------------------------------------------------------------------ #


def test_staged_file_leaves_the_inbox(inbox, tmp_path):
    """Оставшийся в папке архив подхватится следующим импортом — или будет
    убран, и тогда сборка упадёт на распаковке."""
    source = inbox("Baby Care.zip")
    target = tmp_path / "uploads" / "baby_care" / "project.zip"

    batch.stage(source, target)

    assert not source.exists()
    assert target.read_bytes() == b"PK\x03\x04"
    assert batch.list_inbox() == []


def test_stage_creates_missing_directories(inbox, tmp_path):
    target = tmp_path / "нет" / "такой" / "папки" / "project.zip"
    assert batch.stage(inbox("Baby Care.zip"), target).is_file()


def test_stage_overwrites_previous_archive(inbox, tmp_path):
    """Пересборка проекта кладёт архив по тому же пути."""
    target = tmp_path / "uploads" / "baby_care" / "project.zip"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"old archive")

    batch.stage(inbox("Baby Care.zip"), target)
    assert target.read_bytes() == b"PK\x03\x04"


# --- сопоставление по нумерации ---------------------------------------------------------- #


def test_numbered_files_match_by_position(inbox):
    """3.zip — третье приложение в списке. Так удобнее, когда названия
    длинные или в них кириллица, а файлы приехали пронумерованными."""
    inbox("1.zip")
    inbox("2.zip")
    rows = _rows(("Первое", "com.affax.one"), ("Второе", "com.affax.two"))

    assert batch.attach_files(rows, batch.list_inbox()) == []
    assert rows[0].zip_path.endswith("1.zip")
    assert rows[1].zip_path.endswith("2.zip")


def test_leading_zeros_in_numbering(inbox):
    """Файлы нумеруют и «01.zip», и «1.zip» — сортировка в проводнике."""
    inbox("01.zip")
    rows = _rows(("Первое", "com.affax.one"))

    batch.attach_files(rows, batch.list_inbox())
    assert rows[0].zip_path.endswith("01.zip")


def test_numbered_logo_pairs_with_numbered_zip(inbox):
    inbox("2.zip")
    inbox("2.png")
    rows = _rows(("Первое", "com.affax.one"), ("Второе", "com.affax.two"))

    batch.attach_files(rows, batch.list_inbox())
    assert rows[1].zip_path.endswith("2.zip")
    assert rows[1].logo_path.endswith("2.png")


def test_number_out_of_range_is_unmatched(inbox):
    inbox("9.zip")
    rows = _rows(("Первое", "com.affax.one"))

    assert [p.name for p in batch.attach_files(rows, batch.list_inbox())] == ["9.zip"]


def test_name_wins_over_numbering(inbox):
    """Приложение с названием «2048» не должно перетягивать 2048.zip у
    двухтысячной строки — и наоборот."""
    inbox("2.zip")
    rows = _rows(("Первое", "com.affax.one"), ("2", "com.affax.two"))

    batch.attach_files(rows, batch.list_inbox())
    assert rows[1].zip_path.endswith("2.zip")   # по названию «2»
    assert rows[0].zip_path == ""               # а не по номеру строки


def test_explicit_column_wins_over_name(inbox):
    """Написанное руками не должно проигрывать догадке."""
    inbox("Baby Care.zip")
    rows = _rows(("Other App", "com.affax.other"), ("Baby Care", "com.affax.baby"))
    rows[0].zip_name = "Baby Care.zip"

    batch.attach_files(rows, batch.list_inbox())
    assert rows[0].zip_path.endswith("Baby Care.zip")
    assert rows[1].zip_path == ""


def test_extension_in_table_is_optional(inbox):
    inbox("namoz_v3.zip")
    rows = _rows(("Namoz", "com.affax.namoz"))
    rows[0].zip_name = "namoz_v3"

    batch.attach_files(rows, batch.list_inbox())
    assert rows[0].zip_path.endswith("namoz_v3.zip")


def test_separate_logo_column(inbox):
    inbox("icon_final.png")
    rows = _rows(("Namoz", "com.affax.namoz"))
    rows[0].logo_name = "icon_final.png"

    batch.attach_files(rows, batch.list_inbox())
    assert rows[0].logo_path.endswith("icon_final.png")


# --- архив со всем внутри ------------------------------------------------------------------ #


def _container(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    import zipfile as zf
    with zf.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_container_is_expanded(inbox):
    """Пятнадцать приложений одним файлом вместо тридцати."""
    (inbox.dir / "all.zip").write_bytes(
        _container({"app1.zip": b"PK\x03\x04", "app1.png": b"\x89PNG", "app2.zip": b"PK\x03\x04"})
    )

    batch.expand_containers()

    assert sorted(p.name for p in batch.list_inbox()) == ["app1.png", "app1.zip", "app2.zip"]


def test_container_itself_is_removed(inbox):
    """Иначе он попадёт в сопоставление как обычный архив проекта."""
    (inbox.dir / "all.zip").write_bytes(_container({"app1.zip": b"PK\x03\x04"}))
    batch.expand_containers()

    assert not (inbox.dir / "all.zip").exists()


def test_flutter_project_is_not_treated_as_container(inbox):
    """Проект вполне может таскать архив с ассетами внутри. Распаковать его
    как контейнер значило бы потерять сам проект."""
    (inbox.dir / "myapp.zip").write_bytes(
        _container({"pubspec.yaml": b"name: myapp", "assets/data.zip": b"PK\x03\x04"})
    )

    batch.expand_containers()

    assert [p.name for p in batch.list_inbox()] == ["myapp.zip"]


def test_nested_folders_are_flattened(inbox):
    """Раскладка по подпапкам у всех своя, а сопоставление идёт по имени."""
    (inbox.dir / "all.zip").write_bytes(
        _container({"проекты/app1.zip": b"PK", "иконки/app1.png": b"\x89PNG"})
    )

    batch.expand_containers()
    assert sorted(p.name for p in batch.list_inbox()) == ["app1.png", "app1.zip"]


def test_junk_from_macos_is_skipped(inbox):
    """Архивы с Mac таскают __MACOSX и точечные файлы."""
    (inbox.dir / "all.zip").write_bytes(
        _container({"app1.zip": b"PK", "__MACOSX/._app1.zip": b"junk", ".DS_Store": b"junk"})
    )

    batch.expand_containers()
    assert [p.name for p in batch.list_inbox()] == ["app1.zip"]


def test_other_files_inside_container_are_ignored(inbox):
    (inbox.dir / "all.zip").write_bytes(
        _container({"app1.zip": b"PK", "readme.txt": b"hi", "list.xlsx": b"x"})
    )

    batch.expand_containers()
    assert [p.name for p in batch.list_inbox()] == ["app1.zip"]


def test_container_cannot_write_outside_inbox(inbox, tmp_path):
    """Имя внутри архива может содержать ../ и увести запись куда угодно."""
    victim = tmp_path / "pwned.zip"
    (inbox.dir / "evil.zip").write_bytes(_container({"../../pwned.zip": b"PK"}))

    batch.expand_containers()

    assert not victim.exists()
    assert [p.name for p in batch.list_inbox()] == ["pwned.zip"]  # осталось в папке


def test_container_size_is_capped(inbox, monkeypatch):
    """Zip-бомба на несколько мегабайт разворачивается в терабайты."""
    monkeypatch.setattr(batch, "MAX_CONTAINER_BYTES", 100)
    (inbox.dir / "bomb.zip").write_bytes(_container({"app1.zip": b"x" * 500}))

    with pytest.raises(batch.BatchError, match="больше"):
        batch.expand_containers()


def test_broken_archive_is_not_a_container(inbox):
    (inbox.dir / "broken.zip").write_bytes(b"not a zip at all")
    batch.expand_containers()

    assert [p.name for p in batch.list_inbox()] == ["broken.zip"]


def _without_utf8_flag(data: bytes) -> bytes:
    """Снять флаг UTF-8 с имён в готовом архиве.

    Через zipfile такой архив не собрать: Python ставит флаг сам, как только
    имя выходит за ASCII. А zip в macOS и проводник Windows его не ставят —
    имя лежит в UTF-8, но читатель об этом не знает. Правим байты: флаг
    лежит по смещению 6 в локальном заголовке (PK\x03\x04) и по смещению 8
    в центральном каталоге (PK\x01\x02).
    """
    out = bytearray(data)
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = 0
        while (pos := out.find(signature, start)) != -1:
            flags = int.from_bytes(out[pos + offset : pos + offset + 2], "little")
            out[pos + offset : pos + offset + 2] = (flags & ~0x800).to_bytes(2, "little")
            start = pos + len(signature)
    return bytes(out)


def test_cyrillic_names_inside_container(inbox):
    """zip в macOS и проводник Windows не ставят флаг UTF-8, и Python читает
    имена как cp437: «Мой Кошелёк.zip» превращается в «╨£╨╛╨╣ ╨Ü...»."""
    raw = _container({"проекты/Мой Кошелёк.zip": b"PK\x03\x04"})
    (inbox.dir / "all.zip").write_bytes(_without_utf8_flag(raw))

    batch.expand_containers()
    assert [p.name for p in batch.list_inbox()] == ["Мой Кошелёк.zip"]


def test_utf8_flagged_names_still_work(inbox):
    """Архиваторы, которые флаг ставят, не должны сломаться от починки."""
    (inbox.dir / "all.zip").write_bytes(_container({"Детские сказки.zip": b"PK"}))

    batch.expand_containers()
    assert [p.name for p in batch.list_inbox()] == ["Детские сказки.zip"]
