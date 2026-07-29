"""Тесты безопасной распаковки. Каждый негативный кейс — реальная атака,
которая проходила в v1."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from packages.core.storage import archive


def _zip_with(tmp_path: Path, entries: dict[str, str]) -> Path:
    path = tmp_path / "in.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return path


def test_extracts_normal_archive(tmp_path: Path):
    src = _zip_with(tmp_path, {"app/pubspec.yaml": "name: app", "app/lib/main.dart": "void main(){}"})
    dest = tmp_path / "out"
    archive.safe_extract_zip(src, dest)
    assert (dest / "app" / "pubspec.yaml").read_text() == "name: app"


def test_rejects_parent_traversal(tmp_path: Path):
    src = _zip_with(tmp_path, {"../escaped.txt": "pwned"})
    with pytest.raises(archive.ArchiveError, match="Небезопасный путь"):
        archive.safe_extract_zip(src, tmp_path / "out")


def test_rejects_absolute_path(tmp_path: Path):
    src = _zip_with(tmp_path, {"/etc/evil.txt": "pwned"})
    with pytest.raises(archive.ArchiveError, match="Небезопасный путь"):
        archive.safe_extract_zip(src, tmp_path / "out")


def test_skips_symlinks_without_rejecting_archive(tmp_path: Path):
    """Ссылка не распаковывается, но и весь архив из-за неё не бракуется.

    Отвергать было неправильно: ios/.symlinks/plugins/* создаёт CocoaPods,
    и такие ссылки есть в каждом Flutter-проекте с плагинами — строгая
    проверка забраковывала нормальные проекты.
    """
    src = tmp_path / "link.zip"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("app/pubspec.yaml", "name: app")
        link = zipfile.ZipInfo("app/ios/.symlinks/plugins/audioplayers_darwin")
        link.external_attr = 0o120777 << 16  # S_IFLNK | 0777
        zf.writestr(link, "/Users/affa/.pub-cache/audioplayers")

    dest = tmp_path / "out"
    skipped = archive.safe_extract_zip(src, dest)

    assert skipped == 1
    assert (dest / "app" / "pubspec.yaml").exists()
    # Сама ссылка на диск не попала — прочитать через неё чужие файлы нельзя
    link_path = dest / "app" / "ios" / ".symlinks" / "plugins" / "audioplayers_darwin"
    assert not link_path.exists() and not link_path.is_symlink()


def test_returns_zero_when_no_symlinks(tmp_path: Path):
    src = _zip_with(tmp_path, {"app/pubspec.yaml": "name: app"})
    assert archive.safe_extract_zip(src, tmp_path / "out") == 0


def test_rejects_too_many_members(tmp_path: Path):
    src = _zip_with(tmp_path, {f"f{i}.txt": "x" for i in range(30)})
    with pytest.raises(archive.ArchiveError, match="zip-бомбу"):
        archive.safe_extract_zip(src, tmp_path / "out", max_members=10)


def test_rejects_oversized_extraction(tmp_path: Path):
    src = _zip_with(tmp_path, {"big.bin": "x" * 5000})
    with pytest.raises(archive.ArchiveError, match="превышает лимит"):
        archive.safe_extract_zip(src, tmp_path / "out", max_bytes=1000)


def test_rejects_high_compression_ratio_on_large_archive(tmp_path: Path):
    """Классическая бомба: много нулей, жмущихся в тысячи раз."""
    src = tmp_path / "bomb.zip"
    with zipfile.ZipFile(src, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bomb.bin", "\0" * (60 * 1024 * 1024))
    with pytest.raises(archive.ArchiveError, match="Степень сжатия"):
        archive.safe_extract_zip(src, tmp_path / "out")


def test_allows_high_ratio_on_small_archive(tmp_path: Path):
    """Небольшой архив с высоким коэффициентом безобиден — распаковывается.

    Раньше порог применялся к любому размеру, и повторяющийся текст в мелком
    проекте выглядел бомбой."""
    src = tmp_path / "small.zip"
    with zipfile.ZipFile(src, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("repeat.txt", "a" * (1024 * 1024))
    archive.safe_extract_zip(src, tmp_path / "out")
    assert (tmp_path / "out" / "repeat.txt").exists()


def test_find_project_at_root(tmp_path: Path):
    (tmp_path / "android" / "app").mkdir(parents=True)
    (tmp_path / "pubspec.yaml").write_text("name: app")
    assert archive.find_flutter_project(tmp_path) == tmp_path


def test_find_project_nested_in_single_folder(tmp_path: Path):
    project = tmp_path / "my_app"
    (project / "android" / "app").mkdir(parents=True)
    (project / "pubspec.yaml").write_text("name: app")
    assert archive.find_flutter_project(tmp_path) == project


def test_find_project_ignores_nested_packages(tmp_path: Path):
    """У вложенного пакета нет папки android — он не должен считаться вторым проектом."""
    project = tmp_path / "my_app"
    (project / "android" / "app").mkdir(parents=True)
    (project / "pubspec.yaml").write_text("name: app")
    nested = project / "packages" / "shared"
    nested.mkdir(parents=True)
    (nested / "pubspec.yaml").write_text("name: shared")

    assert archive.find_flutter_project(tmp_path) == project


def test_find_project_reports_ambiguity(tmp_path: Path):
    for name in ("a", "b"):
        p = tmp_path / name
        (p / "android" / "app").mkdir(parents=True)
        (p / "pubspec.yaml").write_text("name: x")
    with pytest.raises(archive.ArchiveError, match="несколько Flutter-проектов"):
        archive.find_flutter_project(tmp_path)


def test_validate_requires_android(tmp_path: Path):
    (tmp_path / "pubspec.yaml").write_text("name: app")
    with pytest.raises(archive.ArchiveError, match="android/app"):
        archive.validate_project(tmp_path)
