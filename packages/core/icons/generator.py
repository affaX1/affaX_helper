"""Генерация иконок приложения из одного PNG-логотипа.

Перенос `app/icons.py` из v1 с двумя исправлениями:

1. **Обрезка полей.** В v1 это был вложенный Python-цикл по каждому пикселю:
   на логотипе 2000×2000 — 4 млн итераций интерпретатора. Здесь то же самое
   делается нативными операциями Pillow.
2. **Иконка 512×512 для Google Play.** В v1 не генерировалась вообще, её
   приходилось готовить руками при каждой публикации. Play требует ровно
   512×512, PNG-32 с альфа-каналом.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_BG = "#F3FAF0"

# Плотности экрана Android: базовый размер иконки в px для каждой
LEGACY_SIZES = {
    "mipmap-mdpi": 48,
    "mipmap-hdpi": 72,
    "mipmap-xhdpi": 96,
    "mipmap-xxhdpi": 144,
    "mipmap-xxxhdpi": 192,
}
# Adaptive icon: холст 108dp против 48dp у legacy, из них видимы центральные 72dp
ADAPTIVE_SCALE = 108 / 48

PLAY_ICON_SIZE = 512

ADAPTIVE_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
    '    <background android:drawable="@color/ic_launcher_background" />\n'
    '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
    "</adaptive-icon>\n"
)


@dataclass
class IconResult:
    launcher_files: list[Path] = field(default_factory=list)
    play_icon: Path | None = None


def normalize_hex_color(value: str) -> str:
    value = (value or "").strip()
    return value.upper() if HEX_COLOR_RE.fullmatch(value) else DEFAULT_BG


def hex_to_rgba(value: str) -> tuple[int, int, int, int]:
    v = normalize_hex_color(value).lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16), 255


def clamp_scale_percent(value: int) -> int:
    return max(60, min(int(value), 180))


def trim_icon_source(image: Image.Image) -> Image.Image:
    """Обрезать прозрачные и почти-белые поля вокруг логотипа.

    Многие исходники приходят как логотип на белом фоне с большими полями —
    без обрезки он занимает треть иконки и выглядит потерянным.
    """
    rgba = image.convert("RGBA")

    # Непрозрачная область
    alpha_mask = rgba.getchannel("A").point(lambda a: 255 if a > 10 else 0)
    # Не-белая область: инвертируем яркость, чтобы белое стало нулём
    non_white_mask = rgba.convert("L").point(lambda v: 0 if v > 245 else 255)

    # Значимый пиксель = видимый И не белый
    content = Image.new("L", rgba.size, 0)
    content.paste(non_white_mask, mask=alpha_mask)

    bbox = content.getbbox()
    return rgba.crop(bbox) if bbox else rgba


def _fit(source: Image.Image, box_size: int, scale_percent: int) -> Image.Image:
    """Вписать логотип в квадрат box_size, заняв scale_percent от стороны."""
    target = max(1, round(box_size * clamp_scale_percent(scale_percent) / 100))
    width, height = source.size
    ratio = min(target / width, target / height)
    return source.resize(
        (max(1, round(width * ratio)), max(1, round(height * ratio))), Image.Resampling.LANCZOS
    )


def _centered(canvas: Image.Image, icon: Image.Image) -> Image.Image:
    offset = ((canvas.width - icon.width) // 2, (canvas.height - icon.height) // 2)
    canvas.alpha_composite(icon, offset)
    return canvas


def ensure_round_icon_in_manifest(project_dir: Path) -> bool:
    """Прописать android:roundIcon в манифест.

    Вызывается только после того, как ic_launcher_round.png действительно
    сгенерирован. Ссылка на несуществующий ресурс роняет сборку на линковке:
    `AAPT: error: resource mipmap/ic_launcher_round not found`.
    """
    manifest = project_dir / "android" / "app" / "src" / "main" / "AndroidManifest.xml"
    if not manifest.exists():
        return False

    text = manifest.read_text(encoding="utf-8")
    if 'android:roundIcon="' in text:
        return False

    updated = text.replace(
        "<application", '<application android:roundIcon="@mipmap/ic_launcher_round"', 1
    )
    if updated == text:
        return False

    manifest.write_text(updated, encoding="utf-8")
    return True


def _write_background_color(res_dir: Path, background_color: str) -> None:
    values_dir = res_dir / "values"
    values_dir.mkdir(parents=True, exist_ok=True)
    colors_path = values_dir / "colors.xml"

    text = colors_path.read_text(encoding="utf-8") if colors_path.exists() else "<resources>\n</resources>\n"
    line = f'<color name="ic_launcher_background">{normalize_hex_color(background_color)}</color>'

    if 'name="ic_launcher_background"' in text:
        text = re.sub(r'<color name="ic_launcher_background">[^<]*</color>', line, text)
    else:
        text = text.replace("</resources>", f"    {line}\n</resources>")
    colors_path.write_text(text, encoding="utf-8")


def generate(
    project_dir: Path,
    logo_path: Path,
    *,
    scale_percent: int = 70,
    background_color: str = DEFAULT_BG,
    play_icon_dir: Path | None = None,
    trim: bool = True,
) -> IconResult:
    """Сгенерировать полный набор иконок Android + иконку для Play Store."""
    res_dir = project_dir / "android" / "app" / "src" / "main" / "res"
    source = Image.open(logo_path).convert("RGBA")
    if trim:
        source = trim_icon_source(source)

    result = IconResult()
    bg_rgba = hex_to_rgba(background_color)

    _write_background_color(res_dir, background_color)

    anydpi_dir = res_dir / "mipmap-anydpi-v26"
    anydpi_dir.mkdir(parents=True, exist_ok=True)
    for name in ("ic_launcher.xml", "ic_launcher_round.xml"):
        (anydpi_dir / name).write_text(ADAPTIVE_XML, encoding="utf-8")

    for folder, size in LEGACY_SIZES.items():
        target_dir = res_dir / folder
        target_dir.mkdir(parents=True, exist_ok=True)

        # Убрать старые иконки во всех форматах: .webp рядом с .png даёт
        # "duplicate resource" и роняет сборку
        for stem in ("ic_launcher", "ic_launcher_round", "ic_launcher_foreground"):
            for ext in (".webp", ".png"):
                stale = target_dir / f"{stem}{ext}"
                if stale.exists():
                    stale.unlink()

        square = _centered(Image.new("RGBA", (size, size), bg_rgba), _fit(source, size, scale_percent))
        square_path = target_dir / "ic_launcher.png"
        square.save(square_path)
        result.launcher_files.append(square_path)

        round_icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
        round_icon.paste(square, (0, 0), mask)
        round_path = target_dir / "ic_launcher_round.png"
        round_icon.save(round_path)
        result.launcher_files.append(round_path)

        # Foreground adaptive-иконки: прозрачный фон, холст крупнее
        fg_size = round(size * ADAPTIVE_SCALE)
        foreground = _centered(
            Image.new("RGBA", (fg_size, fg_size), (0, 0, 0, 0)),
            _fit(source, fg_size, scale_percent),
        )
        fg_path = target_dir / "ic_launcher_foreground.png"
        foreground.save(fg_path)
        result.launcher_files.append(fg_path)

    # Ресурсы созданы — теперь ссылку на них можно безопасно прописать в манифест
    ensure_round_icon_in_manifest(project_dir)

    result.play_icon = generate_play_icon(
        source,
        (play_icon_dir or project_dir) / "play_store_icon.png",
        background_color=background_color,
        scale_percent=scale_percent,
    )
    return result


def generate_play_icon(
    source: Image.Image | Path,
    target: Path,
    *,
    background_color: str = DEFAULT_BG,
    scale_percent: int = 70,
) -> Path:
    """Иконка для карточки в Google Play: ровно 512×512, PNG-32 с альфой."""
    image = Image.open(source).convert("RGBA") if isinstance(source, Path) else source
    canvas = Image.new("RGBA", (PLAY_ICON_SIZE, PLAY_ICON_SIZE), hex_to_rgba(background_color))
    _centered(canvas, _fit(image, PLAY_ICON_SIZE, scale_percent))

    target.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(target, format="PNG")
    return target
