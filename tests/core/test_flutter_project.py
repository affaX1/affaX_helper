"""Тесты патчинга Flutter-проекта."""

from __future__ import annotations

from pathlib import Path

import pytest

from packages.core.flutter import project as fp

GROOVY_GRADLE = """\
android {
    compileSdk 34
    defaultConfig {
        applicationId "com.example.old"
        minSdk 21
    }
    buildTypes {
        release {
            signingConfig signingConfigs.debug
        }
    }
}
"""

KTS_GRADLE = """\
android {
    namespace = "com.example.old"
    compileSdk = 34
    defaultConfig {
        applicationId = "com.example.old"
    }
    buildTypes {
        release {
            signingConfig = signingConfigs.getByName("debug")
        }
    }
}
"""


def _project(tmp_path: Path, *, gradle: str = GROOVY_GRADLE, kts: bool = False) -> Path:
    root = tmp_path / "app"
    main = root / "android" / "app" / "src" / "main"
    (main / "res" / "values").mkdir(parents=True)
    (root / "pubspec.yaml").write_text("name: demo\nversion: 0.0.1+1\n")
    name = "build.gradle.kts" if kts else "build.gradle"
    (root / "android" / "app" / name).write_text(gradle)
    (main / "AndroidManifest.xml").write_text(
        '<manifest><application android:label="old"></application></manifest>'
    )
    (main / "res" / "values" / "strings.xml").write_text(
        '<resources><string name="app_name">old</string></resources>'
    )
    return root


# --- package name ---------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("com.example.app", "com.example.app"),
        ("com.new.app", "com.new_.app"),          # new — ключевое слово Java
        ("com.class.package", "com.class_.package_"),
        ("baby.care.app", "baby.care.app"),
    ],
)
def test_sanitize_package_name(raw, expected):
    assert fp.sanitize_package_name(raw) == expected


def test_config_rejects_invalid_package():
    with pytest.raises(fp.ProjectError, match="Невалидный package"):
        fp.AppConfig(app_name="X", package_name="no-dots-here")


# --- pubspec --------------------------------------------------------------- #


def test_updates_existing_version(tmp_path: Path):
    root = _project(tmp_path)
    fp.update_pubspec_version(root, fp.AppConfig("App", "com.a.b", "2.1.0", 7))
    assert "version: 2.1.0+7" in (root / "pubspec.yaml").read_text()


def test_appends_version_when_absent(tmp_path: Path):
    root = _project(tmp_path)
    (root / "pubspec.yaml").write_text("name: demo\n")
    fp.update_pubspec_version(root, fp.AppConfig("App", "com.a.b", "1.2.3", 9))
    assert "version: 1.2.3+9" in (root / "pubspec.yaml").read_text()


# --- Gradle ---------------------------------------------------------------- #


def test_groovy_gets_package_and_release_signing(tmp_path: Path):
    root = _project(tmp_path)
    fp.apply(root, fp.AppConfig("Baby Care", "baby.care.app"))
    text = (root / "android" / "app" / "build.gradle").read_text()

    assert 'applicationId "baby.care.app"' in text
    assert 'namespace "baby.care.app"' in text
    assert "signingConfig signingConfigs.release" in text
    assert "signingConfigs.debug" not in text
    assert "keystoreProperties" in text


def test_kts_gets_package_and_release_signing(tmp_path: Path):
    root = _project(tmp_path, gradle=KTS_GRADLE, kts=True)
    fp.apply(root, fp.AppConfig("Baby Care", "baby.care.app"))
    text = (root / "android" / "app" / "build.gradle.kts").read_text()

    assert 'applicationId = "baby.care.app"' in text
    assert 'namespace = "baby.care.app"' in text
    assert 'signingConfig = signingConfigs.getByName("release")' in text
    assert "val keystoreProperties" in text
    assert "import java.util.Properties" in text


def test_apply_is_idempotent(tmp_path: Path):
    """Повторная сборка того же проекта не должна плодить дубли блоков."""
    root = _project(tmp_path)
    config = fp.AppConfig("Baby Care", "baby.care.app")
    fp.apply(root, config)
    first = (root / "android" / "app" / "build.gradle").read_text()
    fp.apply(root, config)
    second = (root / "android" / "app" / "build.gradle").read_text()

    assert first == second
    assert second.count("signingConfigs {") == 1
    assert second.count("keystoreProperties = new Properties()") == 1


def test_missing_gradle_is_reported_clearly(tmp_path: Path):
    root = _project(tmp_path)
    (root / "android" / "app" / "build.gradle").unlink()
    with pytest.raises(fp.ProjectError, match="build.gradle"):
        fp.apply(root, fp.AppConfig("X", "com.a.b"))


# --- манифест и строки ------------------------------------------------------ #


def test_manifest_label_is_updated(tmp_path: Path):
    root = _project(tmp_path)
    fp.apply(root, fp.AppConfig("Baby Care", "baby.care.app"))
    text = (root / "android" / "app" / "src" / "main" / "AndroidManifest.xml").read_text()

    assert 'android:label="Baby Care"' in text


def test_manifest_does_not_reference_round_icon_without_icons(tmp_path: Path):
    """Регрессия: ссылка на @mipmap/ic_launcher_round без самого ресурса роняет
    сборку на линковке (AAPT: resource not found). Ставить её должен генератор
    иконок, и только после того, как ресурс создан."""
    root = _project(tmp_path)
    fp.apply(root, fp.AppConfig("Baby Care", "baby.care.app"))
    text = (root / "android" / "app" / "src" / "main" / "AndroidManifest.xml").read_text()

    assert "ic_launcher_round" not in text


def test_manifest_escapes_xml_special_chars(tmp_path: Path):
    root = _project(tmp_path)
    fp.apply(root, fp.AppConfig('Tom & Jerry "Pro"', "com.a.b"))
    text = (root / "android" / "app" / "src" / "main" / "AndroidManifest.xml").read_text()

    assert "&amp;" in text
    assert "&quot;" in text
    # Неэкранированная кавычка разорвала бы атрибут и сломала сборку
    assert 'android:label="Tom &amp; Jerry &quot;Pro&quot;"' in text


def test_strings_xml_updated(tmp_path: Path):
    root = _project(tmp_path)
    fp.apply(root, fp.AppConfig("Baby Care", "com.a.b"))
    text = (root / "android" / "app" / "src" / "main" / "res" / "values" / "strings.xml").read_text()
    assert "<string name=\"app_name\">Baby Care</string>" in text


# --- MainActivity ----------------------------------------------------------- #


def test_main_activity_moves_to_new_package_path(tmp_path: Path):
    root = _project(tmp_path)
    old_dir = root / "android" / "app" / "src" / "main" / "kotlin" / "com" / "example" / "old"
    old_dir.mkdir(parents=True)
    (old_dir / "MainActivity.kt").write_text(
        "package com.example.old\n\nimport io.flutter.embedding.android.FlutterActivity\n"
        "class MainActivity: FlutterActivity()\n"
    )

    target = fp.update_main_activity_package(root, "baby.care.app")

    assert target is not None
    expected = root / "android" / "app" / "src" / "main" / "kotlin" / "baby" / "care" / "app"
    assert target == expected / "MainActivity.kt"
    assert target.read_text().startswith("package baby.care.app")
    assert not (old_dir / "MainActivity.kt").exists()
    # Опустевшие каталоги старого пакета убраны
    assert not old_dir.exists()


def test_main_activity_java_variant(tmp_path: Path):
    root = _project(tmp_path)
    old_dir = root / "android" / "app" / "src" / "main" / "java" / "com" / "example" / "old"
    old_dir.mkdir(parents=True)
    (old_dir / "MainActivity.java").write_text("package com.example.old;\n\npublic class MainActivity {}\n")

    target = fp.update_main_activity_package(root, "baby.care.app")

    assert target is not None
    assert target.read_text().startswith("package baby.care.app;")


def test_missing_main_activity_is_not_fatal(tmp_path: Path):
    root = _project(tmp_path)
    assert fp.update_main_activity_package(root, "com.a.b") is None


# --- iOS -------------------------------------------------------------------- #


def test_ios_bundle_id_and_display_name(tmp_path: Path):
    root = _project(tmp_path)
    ios = root / "ios" / "Runner.xcodeproj"
    ios.mkdir(parents=True)
    (ios / "project.pbxproj").write_text(
        "PRODUCT_BUNDLE_IDENTIFIER = com.example.old;\nPRODUCT_NAME = old;\n"
    )
    (root / "ios" / "Runner").mkdir(parents=True)
    (root / "ios" / "Runner" / "Info.plist").write_text(
        "<plist><dict><key>CFBundleDisplayName</key><string>old</string></dict></plist>"
    )

    fp.apply(root, fp.AppConfig("Baby Care", "baby.care.app"))

    pbx = (ios / "project.pbxproj").read_text()
    assert "PRODUCT_BUNDLE_IDENTIFIER = baby.care.app;" in pbx
    assert 'PRODUCT_NAME = "Baby Care";' in pbx
    plist = (root / "ios" / "Runner" / "Info.plist").read_text()
    assert "<string>Baby Care</string>" in plist


def test_ios_is_skipped_when_absent(tmp_path: Path):
    root = _project(tmp_path)
    fp.apply(root, fp.AppConfig("X", "com.a.b"))  # не должно бросить
    assert not (root / "ios").exists()
