"""Генерация, проверка и хранение ключей подписи Android.

Заменяет `app/keystores.py` из v1, который только читал CSV с открытыми паролями
по захардкоженному пути `/Users/affa/Developer/affax_apps/_keysotes/keystores`
(директории на машине уже нет — автоподбор ключа падал 500-й).

Здесь ключ генерируется сам, пароли шифруются, а fingerprint сохраняется.
"""

from __future__ import annotations

import re
import secrets
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from packages.core.settings import get_settings

# keytool печатает отпечатки в блоке "Certificate fingerprints:"
_SHA256_RE = re.compile(r"SHA256:\s*((?:[0-9A-F]{2}:){31}[0-9A-F]{2})", re.IGNORECASE)
_VALID_UNTIL_RE = re.compile(r"until:\s*(.+?)$", re.MULTILINE)

# Срок действия: Google Play требует, чтобы ключ был валиден заметно дольше
# предполагаемого срока жизни приложения. 30 лет — общепринятый запас.
VALIDITY_DAYS = 10_950


class KeystoreError(RuntimeError):
    pass


@dataclass(frozen=True)
class GeneratedKeystore:
    path: Path
    alias: str
    store_password: str
    key_password: str
    sha256_fingerprint: str
    dname: str
    valid_until: datetime | None


def _keytool() -> str:
    settings = get_settings()
    if settings.java_home:
        candidate = Path(settings.java_home) / "bin" / "keytool"
        if candidate.exists():
            return str(candidate)
    return "keytool"


def _run(args: list[str], *, secrets_to_mask: tuple[str, ...] = ()) -> str:
    """Запуск keytool с гарантией, что пароли не попадут в текст исключения."""
    result = subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603
    output = f"{result.stdout}\n{result.stderr}"
    if result.returncode != 0:
        safe = output
        for value in secrets_to_mask:
            if value:
                safe = safe.replace(value, "***")
        safe_cmd = " ".join(
            "***" if any(s and s == part for s in secrets_to_mask) else part for part in args
        )
        raise KeystoreError(f"keytool завершился с кодом {result.returncode}: {safe_cmd}\n{safe}")
    return output


def build_dname(
    app_name: str,
    *,
    org_unit: str = "Mobile",
    org: str = "affaX",
    city: str = "Tashkent",
    state: str = "Tashkent",
    country: str = "UZ",
) -> str:
    """Distinguished Name для сертификата.

    Запятые и обратные слеши в CN обязаны экранироваться, иначе keytool
    разберёт имя приложения как границу полей DN и выдаст невнятную ошибку.
    """
    safe_cn = app_name.replace("\\", "\\\\").replace(",", "\\,").strip() or "App"
    return f"CN={safe_cn}, OU={org_unit}, O={org}, L={city}, ST={state}, C={country}"


# Java требует от пароля keystore минимум 6 символов
MIN_PASSWORD_LENGTH = 6
DEFAULT_PASSWORD_LENGTH = 8

# Без похожих друг на друга символов: пароль приходится читать глазами
# и перенабирать руками, а 0/O и 1/l/I в этом деле — источник ошибок.
_PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # noqa: S105


def generate_password(length: int = DEFAULT_PASSWORD_LENGTH) -> str:
    """Короткий читаемый пароль.

    8 символов из 54-символьного алфавита — это ~46 бит энтропии. Для ключа,
    который лежит на своём сервере и не торчит наружу, этого достаточно;
    главная защита keystore — файловые права и шифрование пароля в БД,
    а не длина строки, которую человеку регулярно приходится вводить руками.
    """
    length = max(length, MIN_PASSWORD_LENGTH)
    return "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))


def validate_password(password: str) -> str:
    password = password.strip()
    if len(password) < MIN_PASSWORD_LENGTH:
        raise KeystoreError(
            f"Пароль должен быть не короче {MIN_PASSWORD_LENGTH} символов — это требование Java"
        )
    return password


def generate(
    project_key: str,
    app_name: str,
    *,
    alias: str = "upload",
    dname: str | None = None,
    keystore_dir: Path | None = None,
    password: str | None = None,
    validity_days: int = VALIDITY_DAYS,
    password_length: int = DEFAULT_PASSWORD_LENGTH,
) -> GeneratedKeystore:
    """Создать новый keystore со случайными паролями.

    Формат PKCS12, а не JKS: JKS — устаревший проприетарный формат, на JDK 9+
    keytool предупреждает о нём при каждом вызове. Для Gradle разницы нет.
    Расширение оставляем .jks, чтобы не ломать связывание файлов по имени,
    которое уже работает в масс-импорте.
    """
    settings = get_settings()
    target_dir = keystore_dir or settings.keystore_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    target_dir.chmod(0o700)

    path = target_dir / f"{project_key}.jks"
    if path.exists():
        raise KeystoreError(
            f"Keystore уже существует: {path}. Перезапись запрещена — потеря ключа "
            f"означает невозможность обновлять уже опубликованное приложение."
        )

    # PKCS12 не поддерживает разные пароли для хранилища и для ключа: keytool
    # печатает предупреждение «Different store and key passwords not supported
    # for PKCS12 KeyStores. Ignoring user-specified -keypass value» и молча
    # приравнивает пароль ключа к паролю хранилища. Если после этого записать
    # в key.properties другой keyPassword, Gradle упадёт на подписи с
    # «Get Key failed: Given final block not properly padded» — причём уже
    # после нескольких минут сборки.
    store_password = (
        validate_password(password) if password else generate_password(password_length)
    )
    key_password = store_password
    resolved_dname = dname or build_dname(app_name)

    _run(
        [
            _keytool(),
            "-genkeypair",
            "-noprompt",
            "-keystore", str(path),
            "-storetype", "PKCS12",
            "-keyalg", "RSA",
            "-keysize", "2048",
            "-validity", str(validity_days),
            "-alias", alias,
            "-storepass", store_password,
            "-keypass", key_password,
            "-dname", resolved_dname,
        ],
        secrets_to_mask=(store_password, key_password),
    )
    path.chmod(0o600)

    fingerprint, valid_until = inspect(path, store_password, alias=alias)
    return GeneratedKeystore(
        path=path,
        alias=alias,
        store_password=store_password,
        key_password=key_password,
        sha256_fingerprint=fingerprint,
        dname=resolved_dname,
        valid_until=valid_until,
    )


def inspect(path: Path, store_password: str, *, alias: str | None = None) -> tuple[str, datetime | None]:
    """Прочитать SHA-256 fingerprint и срок действия.

    Fingerprint нужен для Firebase, Google Sign-In и App Links — в v1 его
    приходилось каждый раз доставать руками.
    """
    args = [_keytool(), "-list", "-v", "-keystore", str(path), "-storepass", store_password]
    if alias:
        args += ["-alias", alias]
    output = _run(args, secrets_to_mask=(store_password,))

    match = _SHA256_RE.search(output)
    fingerprint = match.group(1).upper() if match else ""

    return fingerprint, _parse_valid_until(output)


def _parse_valid_until(keytool_output: str) -> datetime | None:
    """Разобрать 'Valid from: ... until: Tue Jul 18 16:41:04 ICT 2056'.

    Аббревиатуру таймзоны выбрасываем: strptime по %Z понимает только UTC, GMT
    и локальную зону, а keytool печатает то, что стоит на машине (ICT, MSK, …).
    Нас интересует дата истечения для предупреждений, а не точность до секунды.
    """
    match = _VALID_UNTIL_RE.search(keytool_output)
    if not match:
        return None

    parts = match.group(1).strip().split()
    if len(parts) == 6:  # Tue Jul 18 16:41:04 ICT 2056
        parts.pop(4)
    try:
        return datetime.strptime(" ".join(parts), "%a %b %d %H:%M:%S %Y")
    except ValueError:
        return None


def verify_password(path: Path, store_password: str, *, alias: str | None = None) -> bool:
    """Проверить, что пароль открывает хранилище. Нужно при импорте старых ключей."""
    try:
        inspect(path, store_password, alias=alias)
        return True
    except KeystoreError:
        return False


def verify_key_readable(path: Path, store_password: str, key_password: str, alias: str) -> bool:
    """Проверить, что приватный ключ действительно читается этим key password.

    Открыть хранилище и прочитать из него ключ — разные операции: пароль
    хранилища может подойти, а пароль ключа нет. Именно так и проявляется
    ловушка PKCS12 — падением уже на этапе подписи в Gradle, а не при
    генерации. `-certreq` требует доступа к приватному ключу, поэтому
    служит быстрой проверкой.
    """
    try:
        _run(
            [
                _keytool(), "-certreq",
                "-keystore", str(path),
                "-storepass", store_password,
                "-alias", alias,
                "-keypass", key_password,
            ],
            secrets_to_mask=(store_password, key_password),
        )
        return True
    except KeystoreError:
        return False


def write_key_properties(
    android_dir: Path,
    *,
    store_password: str,
    key_password: str,
    alias: str,
    store_file: str = "upload-keystore.jks",
) -> Path:
    """Записать android/key.properties для Gradle.

    Файл временный: удаляется `cleanup_signing_material` сразу после сборки,
    до архивации исходников. В v1 он оставался на месте и уезжал в архив
    вместе с самим .jks — то есть приватный ключ попадал в отдаваемый ZIP.
    """
    android_dir.mkdir(parents=True, exist_ok=True)
    path = android_dir / "key.properties"
    path.write_text(
        "\n".join(
            [
                f"storePassword={store_password}",
                f"keyPassword={key_password}",
                f"keyAlias={alias}",
                f"storeFile={store_file}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    path.chmod(0o600)
    return path


def cleanup_signing_material(project_dir: Path) -> list[Path]:
    """Удалить из проекта всё, что нельзя отдавать наружу.

    Вызывается ПЕРЕД архивацией исходников. Это прямое исправление утечки v1:
    там `.jks` копировался в android/app/ (android_project.py:186), а затем эта
    же папка архивировалась в <key>.zip (builds.py:115) — вместе с ключом
    и key.properties, содержащим пароли открытым текстом.
    """
    removed: list[Path] = []
    targets = [
        project_dir / "android" / "key.properties",
        project_dir / "android" / "app" / "upload-keystore.jks",
        project_dir / "key.properties",
    ]
    # Плюс любой .jks/.keystore/.p12, оказавшийся внутри android/
    android_dir = project_dir / "android"
    if android_dir.exists():
        for pattern in ("**/*.jks", "**/*.keystore", "**/*.p12"):
            targets.extend(android_dir.glob(pattern))

    for target in targets:
        if target.exists() and target.is_file():
            target.unlink()
            removed.append(target)
    return removed
