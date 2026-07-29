"""Правка Flutter-проекта под конкретное приложение: имя, applicationId,
namespace, версия, конфигурация подписи.

Перенос `app/android_project.py` из v1. Логика патчинга там работала и покрывала
и Groovy, и Kotlin DSL — она сохранена. Изменено одно принципиальное решение:

**Keystore больше не копируется внутрь проекта.** В v1 `.jks` клался в
`android/app/upload-keystore.jks`, и потом эта же папка архивировалась в
отдаваемый ZIP исходников — то есть приватный ключ подписи уезжал заказчику.
Здесь `storeFile` в key.properties указывает на абсолютный путь в защищённом
хранилище, а внутри проекта не остаётся ничего секретного, кроме самого
key.properties, который удаляется перед архивацией.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

JAVA_KEYWORDS = frozenset(
    """abstract assert boolean break byte case catch char class const continue default do
    double else enum extends final finally float for goto if implements import instanceof
    int interface long native new package private protected public return short static
    strictfp super switch synchronized this throw throws transient try void volatile while
    true false null""".split()
)

PACKAGE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$")


class ProjectError(ValueError):
    pass


@dataclass
class AppConfig:
    """Что именно применяем к проекту."""

    app_name: str
    package_name: str
    version_name: str = "1.0.0"
    version_code: int = 1

    def __post_init__(self) -> None:
        self.package_name = sanitize_package_name(self.package_name)
        if not PACKAGE_RE.match(self.package_name):
            raise ProjectError(f"Невалидный package name: {self.package_name}")


def sanitize_package_name(package_name: str) -> str:
    """`com.new.app` -> `com.new_.app`.

    Сегмент, совпадающий с ключевым словом Java, ломает компиляцию: он
    превращается в имя пакета, а `package com.new.app;` — синтаксическая ошибка.
    """
    parts = package_name.strip().split(".")
    return ".".join(f"{p}_" if p.lower() in JAVA_KEYWORDS else p for p in parts)


# --------------------------------------------------------------------------- #
# pubspec
# --------------------------------------------------------------------------- #


def update_pubspec_version(project_dir: Path, config: AppConfig) -> None:
    pubspec = project_dir / "pubspec.yaml"
    if not pubspec.exists():
        raise ProjectError("Нет pubspec.yaml")

    text = pubspec.read_text(encoding="utf-8")
    version = f"{config.version_name}+{config.version_code}"

    if re.search(r"^version:\s*.+$", text, re.MULTILINE):
        text = re.sub(r"^version:\s*.+$", f"version: {version}", text, count=1, flags=re.MULTILINE)
    else:
        text = f"{text.rstrip()}\nversion: {version}\n"

    pubspec.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- #
# Gradle
# --------------------------------------------------------------------------- #


def _replace_or_insert(text: str, key: str, value: str, block: str, indent: str) -> str:
    """Заменить `key "value"` внутри блока или вставить, если его нет."""
    pattern = re.compile(rf"(^\s*{re.escape(key)}\s+)([\"']).*?\2", re.MULTILINE)
    if pattern.search(text):
        return pattern.sub(lambda m: f'{m.group(1)}"{value}"', text)

    block_match = re.search(rf"{block}\s*\{{", text)
    if not block_match:
        return text
    insert_at = text.find("\n", block_match.end()) + 1
    return text[:insert_at] + f'{indent}{key} "{value}"\n' + text[insert_at:]


def update_build_gradle_groovy(build_gradle: Path, package_name: str) -> None:
    text = build_gradle.read_text(encoding="utf-8")
    text = _replace_or_insert(text, "namespace", package_name, "android", "    ")
    text = _replace_or_insert(text, "applicationId", package_name, "defaultConfig", "        ")

    if "keystoreProperties" not in text:
        text = (
            "def keystoreProperties = new Properties()\n"
            "def keystorePropertiesFile = rootProject.file('key.properties')\n"
            "if (keystorePropertiesFile.exists()) {\n"
            "    keystoreProperties.load(new FileInputStream(keystorePropertiesFile))\n"
            "}\n\n"
        ) + text

    # Ищем именно ОБЪЯВЛЕНИЕ блока, а не любое упоминание слова.
    # В v1 здесь было `if "signingConfigs" not in text`, что давало ложное
    # срабатывание на `signingConfig signingConfigs.debug` — строку из
    # стандартного шаблона `flutter create`. Блок не создавался, а .debug
    # менялся на .release, которого не существует → падение Gradle.
    if not re.search(r"signingConfigs\s*\{", text):
        android_match = re.search(r"android\s*\{", text)
        if not android_match:
            raise ProjectError("Не найден блок android { } в android/app/build.gradle")
        insert_at = text.find("\n", android_match.end()) + 1
        text = (
            text[:insert_at] + "    signingConfigs {\n"
            "        release {\n"
            "            keyAlias keystoreProperties['keyAlias']\n"
            "            keyPassword keystoreProperties['keyPassword']\n"
            "            storeFile keystoreProperties['storeFile'] "
            "? file(keystoreProperties['storeFile']) : null\n"
            "            storePassword keystoreProperties['storePassword']\n"
            "        }\n"
            "    }\n" + text[insert_at:]
        )

    text = re.sub(r"signingConfig\s+signingConfigs\.debug", "signingConfig signingConfigs.release", text)
    if "signingConfig signingConfigs.release" not in text:
        release_match = re.search(r"release\s*\{", text)
        if release_match:
            insert_at = text.find("\n", release_match.end()) + 1
            text = text[:insert_at] + "            signingConfig signingConfigs.release\n" + text[insert_at:]

    build_gradle.write_text(text, encoding="utf-8")


def update_build_gradle_kts(build_gradle: Path, package_name: str) -> None:
    text = build_gradle.read_text(encoding="utf-8")

    text = re.sub(r'namespace\s*=\s*"[^"]*"', f'namespace = "{package_name}"', text)
    text = re.sub(r'applicationId\s*=\s*"[^"]*"', f'applicationId = "{package_name}"', text)
    if f'namespace = "{package_name}"' not in text:
        text = text.replace("android {", f'android {{\n    namespace = "{package_name}"', 1)
    if f'applicationId = "{package_name}"' not in text:
        text = text.replace(
            "defaultConfig {", f'defaultConfig {{\n        applicationId = "{package_name}"', 1
        )

    if "val keystoreProperties" not in text:
        text = (
            "import java.util.Properties\n"
            "import java.io.FileInputStream\n\n"
            "val keystoreProperties = Properties()\n"
            'val keystorePropertiesFile = rootProject.file("key.properties")\n'
            "if (keystorePropertiesFile.exists()) {\n"
            "    keystoreProperties.load(FileInputStream(keystorePropertiesFile))\n"
            "}\n\n"
        ) + text

    if not re.search(r"signingConfigs\s*\{", text):
        android_match = re.search(r"android\s*\{", text)
        if not android_match:
            raise ProjectError("Не найден блок android { } в android/app/build.gradle.kts")
        insert_at = text.find("\n", android_match.end()) + 1
        text = (
            text[:insert_at] + "    signingConfigs {\n"
            '        create("release") {\n'
            '            keyAlias = keystoreProperties["keyAlias"] as String\n'
            '            keyPassword = keystoreProperties["keyPassword"] as String\n'
            '            storeFile = file(keystoreProperties["storeFile"] as String)\n'
            '            storePassword = keystoreProperties["storePassword"] as String\n'
            "        }\n"
            "    }\n" + text[insert_at:]
        )

    text = text.replace(
        'signingConfig = signingConfigs.getByName("debug")',
        'signingConfig = signingConfigs.getByName("release")',
    )
    if 'signingConfig = signingConfigs.getByName("release")' not in text:
        release_match = re.search(r"release\s*\{", text)
        if release_match:
            insert_at = text.find("\n", release_match.end()) + 1
            text = (
                text[:insert_at]
                + '            signingConfig = signingConfigs.getByName("release")\n'
                + text[insert_at:]
            )

    build_gradle.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- #
# Манифест и ресурсы
# --------------------------------------------------------------------------- #


def update_manifest(project_dir: Path, app_name: str) -> None:
    manifest = project_dir / "android" / "app" / "src" / "main" / "AndroidManifest.xml"
    if not manifest.exists():
        return

    safe_name = xml_escape(app_name, {'"': "&quot;"})
    text = manifest.read_text(encoding="utf-8")

    if 'android:label="' in text:
        text = re.sub(r'android:label="[^"]*"', f'android:label="{safe_name}"', text, count=1)
    else:
        text = text.replace("<application", f'<application android:label="{safe_name}"', 1)

    # android:roundIcon здесь НЕ прописывается. Ссылку на @mipmap/ic_launcher_round
    # ставит генератор иконок — тот модуль, который этот ресурс и создаёт.
    # Иначе манифест ссылается на несуществующий ресурс, и сборка падает на
    # этапе линковки: "AAPT: error: resource mipmap/ic_launcher_round not found".
    # В v1 не проявлялось только потому, что логотип был обязательным полем формы.

    manifest.write_text(text, encoding="utf-8")


def update_strings(project_dir: Path, app_name: str) -> None:
    strings = project_dir / "android" / "app" / "src" / "main" / "res" / "values" / "strings.xml"
    if not strings.exists():
        return

    text = strings.read_text(encoding="utf-8")
    if 'name="app_name"' in text:
        safe_name = xml_escape(app_name, {'"': "&quot;"})
        text = re.sub(
            r'(<string name="app_name">).*?(</string>)',
            lambda m: f"{m.group(1)}{safe_name}{m.group(2)}",
            text,
            flags=re.DOTALL,
        )
        strings.write_text(text, encoding="utf-8")


def update_main_activity_package(project_dir: Path, package_name: str) -> Path | None:
    """Переписать `package` в MainActivity и переложить файл в новый путь.

    Без этого Gradle не найдёт класс, объявленный в манифесте: путь до исходника
    обязан соответствовать имени пакета.
    """
    package_path = Path(*package_name.split("."))

    for source_root in (
        project_dir / "android" / "app" / "src" / "main" / "kotlin",
        project_dir / "android" / "app" / "src" / "main" / "java",
    ):
        if not source_root.exists():
            continue
        for activity in source_root.rglob("MainActivity.*"):
            if activity.suffix not in {".kt", ".java"}:
                continue

            text = activity.read_text(encoding="utf-8")
            if activity.suffix == ".kt":
                text = re.sub(
                    r"^package\s+[\w.]+", f"package {package_name}", text, count=1, flags=re.MULTILINE
                )
            else:
                text = re.sub(
                    r"^package\s+[\w.]+;", f"package {package_name};", text, count=1, flags=re.MULTILINE
                )

            target = source_root / package_path / activity.name
            target.parent.mkdir(parents=True, exist_ok=True)
            if activity.resolve() == target.resolve():
                activity.write_text(text, encoding="utf-8")
            else:
                target.write_text(text, encoding="utf-8")
                activity.unlink()
                _prune_empty_dirs(activity.parent, source_root)
            return target
    return None


def _prune_empty_dirs(start: Path, stop_at: Path) -> None:
    """Убрать опустевшие каталоги старого пакета, чтобы не мусорить в исходниках."""
    current = start
    while current != stop_at and current.is_dir() and not any(current.iterdir()):
        current.rmdir()
        current = current.parent


# --------------------------------------------------------------------------- #
# iOS (заложено, в пайплайне пока не используется)
# --------------------------------------------------------------------------- #


def update_ios_project(project_dir: Path, config: AppConfig) -> None:
    ios_dir = project_dir / "ios"
    if not ios_dir.exists():
        return

    xcode_project = ios_dir / "Runner.xcodeproj" / "project.pbxproj"
    if xcode_project.exists():
        text = xcode_project.read_text(encoding="utf-8")
        text = re.sub(
            r"PRODUCT_BUNDLE_IDENTIFIER\s*=\s*[^;]+;",
            f"PRODUCT_BUNDLE_IDENTIFIER = {config.package_name};",
            text,
        )
        text = re.sub(r"PRODUCT_NAME\s*=\s*[^;]+;", f'PRODUCT_NAME = "{config.app_name}";', text)
        xcode_project.write_text(text, encoding="utf-8")

    info_plist = ios_dir / "Runner" / "Info.plist"
    if info_plist.exists():
        safe_name = xml_escape(config.app_name)
        text = info_plist.read_text(encoding="utf-8")
        for key in ("CFBundleDisplayName", "CFBundleName"):
            if f"<key>{key}</key>" in text:
                text = re.sub(
                    rf"(<key>{key}</key>\s*<string>).*?(</string>)",
                    lambda m: f"{m.group(1)}{safe_name}{m.group(2)}",
                    text,
                    count=1,
                    flags=re.DOTALL,
                )
            else:
                text = re.sub(
                    r"(<dict>\s*)",
                    rf"\1<key>{key}</key>\n\t<string>{safe_name}</string>\n\t",
                    text,
                    count=1,
                )
        info_plist.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- #
# Точка входа
# --------------------------------------------------------------------------- #


def apply(
    project_dir: Path, config: AppConfig, *, keystore_path: Path | None = None, alias: str = "upload"
) -> None:
    """Применить конфигурацию к проекту.

    `keystore_path` — абсолютный путь к .jks в защищённом хранилище. Сам файл
    внутрь проекта не копируется: key.properties ссылается на него снаружи,
    поэтому в архив исходников попасть он физически не может.
    """
    update_pubspec_version(project_dir, config)
    update_manifest(project_dir, config.app_name)
    update_strings(project_dir, config.app_name)

    app_dir = project_dir / "android" / "app"
    build_gradle = app_dir / "build.gradle"
    build_gradle_kts = app_dir / "build.gradle.kts"

    if build_gradle.exists():
        update_build_gradle_groovy(build_gradle, config.package_name)
    elif build_gradle_kts.exists():
        update_build_gradle_kts(build_gradle_kts, config.package_name)
    else:
        raise ProjectError("Не найден android/app/build.gradle или build.gradle.kts")

    update_main_activity_package(project_dir, config.package_name)
    update_ios_project(project_dir, config)
