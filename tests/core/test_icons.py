"""Тесты генерации иконок."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from packages.core.icons import generator


def _logo(tmp_path: Path, *, size=(400, 400), padding=100) -> Path:
    """Логотип: цветной квадрат по центру белого холста с полями."""
    image = Image.new("RGBA", size, (255, 255, 255, 255))
    inner = Image.new("RGBA", (size[0] - padding * 2, size[1] - padding * 2), (10, 120, 200, 255))
    image.paste(inner, (padding, padding))
    path = tmp_path / "logo.png"
    image.save(path)
    return path


def _flutter_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    (project / "android" / "app" / "src" / "main" / "res").mkdir(parents=True)
    return project


@pytest.mark.parametrize(
    ("value", "expected"),
    [("#aabbcc", "#AABBCC"), ("bad", generator.DEFAULT_BG), ("", generator.DEFAULT_BG)],
)
def test_normalize_hex_color(value, expected):
    assert generator.normalize_hex_color(value) == expected


def test_clamp_scale_percent():
    assert generator.clamp_scale_percent(10) == 60
    assert generator.clamp_scale_percent(999) == 180
    assert generator.clamp_scale_percent(70) == 70


def test_trim_removes_white_padding(tmp_path: Path):
    trimmed = generator.trim_icon_source(Image.open(_logo(tmp_path, size=(400, 400), padding=100)))
    # Содержимое было 200x200 в центре холста 400x400
    assert trimmed.size == (200, 200)


def test_trim_keeps_image_without_padding(tmp_path: Path):
    solid = Image.new("RGBA", (64, 64), (10, 120, 200, 255))
    assert generator.trim_icon_source(solid).size == (64, 64)


def test_trim_survives_fully_transparent_image():
    """Логотип без единого значимого пикселя не должен ронять сборку."""
    empty = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    assert generator.trim_icon_source(empty).size == (32, 32)


def test_generate_produces_every_density(tmp_path: Path):
    project = _flutter_project(tmp_path)
    result = generator.generate(project, _logo(tmp_path), play_icon_dir=tmp_path)

    res = project / "android" / "app" / "src" / "main" / "res"
    for folder, size in generator.LEGACY_SIZES.items():
        assert (res / folder / "ic_launcher.png").exists()
        assert (res / folder / "ic_launcher_round.png").exists()
        assert (res / folder / "ic_launcher_foreground.png").exists()
        assert Image.open(res / folder / "ic_launcher.png").size == (size, size)

    assert len(result.launcher_files) == len(generator.LEGACY_SIZES) * 3


def test_generate_writes_adaptive_icon_xml(tmp_path: Path):
    project = _flutter_project(tmp_path)
    generator.generate(project, _logo(tmp_path), play_icon_dir=tmp_path)

    anydpi = project / "android" / "app" / "src" / "main" / "res" / "mipmap-anydpi-v26"
    assert "@color/ic_launcher_background" in (anydpi / "ic_launcher.xml").read_text()
    assert (anydpi / "ic_launcher_round.xml").exists()


def test_generate_writes_background_color(tmp_path: Path):
    project = _flutter_project(tmp_path)
    generator.generate(project, _logo(tmp_path), background_color="#123456", play_icon_dir=tmp_path)

    colors = project / "android" / "app" / "src" / "main" / "res" / "values" / "colors.xml"
    assert '<color name="ic_launcher_background">#123456</color>' in colors.read_text()


def test_generate_replaces_existing_background_color(tmp_path: Path):
    project = _flutter_project(tmp_path)
    values = project / "android" / "app" / "src" / "main" / "res" / "values"
    values.mkdir(parents=True)
    (values / "colors.xml").write_text(
        '<resources>\n    <color name="ic_launcher_background">#FFFFFF</color>\n</resources>\n'
    )
    generator.generate(project, _logo(tmp_path), background_color="#00FF00", play_icon_dir=tmp_path)

    text = (values / "colors.xml").read_text()
    assert "#00FF00" in text
    assert "#FFFFFF" not in text


def test_generate_removes_stale_webp(tmp_path: Path):
    """.webp рядом с .png = duplicate resource и упавшая сборка Gradle."""
    project = _flutter_project(tmp_path)
    mdpi = project / "android" / "app" / "src" / "main" / "res" / "mipmap-mdpi"
    mdpi.mkdir(parents=True)
    (mdpi / "ic_launcher.webp").write_bytes(b"stale")

    generator.generate(project, _logo(tmp_path), play_icon_dir=tmp_path)

    assert not (mdpi / "ic_launcher.webp").exists()
    assert (mdpi / "ic_launcher.png").exists()


def test_generate_adds_round_icon_to_manifest(tmp_path: Path):
    """Ссылка в манифесте появляется только вместе с самим ресурсом."""
    project = _flutter_project(tmp_path)
    manifest = project / "android" / "app" / "src" / "main" / "AndroidManifest.xml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text('<manifest><application android:label="x"></application></manifest>')

    generator.generate(project, _logo(tmp_path), play_icon_dir=tmp_path)

    assert 'android:roundIcon="@mipmap/ic_launcher_round"' in manifest.read_text()
    # И ресурс, на который она указывает, действительно существует
    res = project / "android" / "app" / "src" / "main" / "res"
    assert (res / "mipmap-xxxhdpi" / "ic_launcher_round.png").exists()


def test_round_icon_is_not_duplicated_on_rebuild(tmp_path: Path):
    project = _flutter_project(tmp_path)
    manifest = project / "android" / "app" / "src" / "main" / "AndroidManifest.xml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text('<manifest><application android:label="x"></application></manifest>')

    generator.generate(project, _logo(tmp_path), play_icon_dir=tmp_path)
    generator.generate(project, _logo(tmp_path), play_icon_dir=tmp_path)

    assert manifest.read_text().count("android:roundIcon") == 1


def test_manifest_edit_is_safe_when_manifest_absent(tmp_path: Path):
    project = _flutter_project(tmp_path)
    assert generator.ensure_round_icon_in_manifest(project) is False


def test_play_icon_matches_store_requirements(tmp_path: Path):
    project = _flutter_project(tmp_path)
    result = generator.generate(project, _logo(tmp_path), play_icon_dir=tmp_path)

    assert result.play_icon is not None
    icon = Image.open(result.play_icon)
    assert icon.size == (512, 512)   # Play принимает ровно этот размер
    assert icon.mode == "RGBA"       # PNG-32 с альфа-каналом


def test_scale_percent_changes_logo_footprint(tmp_path: Path):
    """Больший scale → логотип занимает больше места → меньше фона по краям."""
    logo = _logo(tmp_path)
    small = generator.generate_play_icon(logo, tmp_path / "s.png", scale_percent=60)
    large = generator.generate_play_icon(logo, tmp_path / "l.png", scale_percent=180)

    def background_pixels(path: Path) -> int:
        image = Image.open(path).convert("RGBA")
        bg = generator.hex_to_rgba(generator.DEFAULT_BG)
        return sum(1 for pixel in image.getdata() if pixel == bg)

    assert background_pixels(small) > background_pixels(large)
