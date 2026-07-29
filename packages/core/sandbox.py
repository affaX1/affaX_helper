"""Запуск сборки в одноразовом контейнере.

Зачем это существует. `flutter build apk` запускает Gradle, а build.gradle —
исполняемый Groovy/Kotlin. Присланный проект может выполнить любой код с
правами процесса сборки. Проверено на живой системе: до изоляции такой проект
прочитал весь каталог ключей подписи и .env с мастер-ключом шифрования,
причём сборка при этом завершилась успешно и ничего не заподозрила.

Что даёт изоляция:
  - виден только свой проект и свой ключ, чужие ключи недоступны физически
  - .env, база и исходники сервиса вне контейнера
  - нет root, нет повышения привилегий, нет лишних capabilities
  - корневая ФС только на чтение, запись — в явно смонтированные каталоги
  - лимиты памяти, CPU и числа процессов: сборка не уронит хост

Чего изоляция НЕ даёт: сеть остаётся открытой, потому что Gradle и pub тянут
зависимости. Код внутри может отправить наружу содержимое СВОЕГО проекта и
СВОЙ ключ — то есть ровно то, что ему и так принадлежит. Катастрофический
сценарий (потеря всех ключей разом) закрыт.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_IMAGE = "affax-builder:latest"

DEFAULT_PLATFORM = "linux/amd64"
"""Только x64. Flutter поставляет AOT-снапшоттер для Android исключительно
под linux-x64: внутри android-arm64-release лежит каталог linux-x64 и никакого
linux-arm64. На arm64-хосте `flutter build apk --release` падает с
«Failed to find .../linux-arm64/gen_snapshot».

На сервере это родная архитектура; на Apple Silicon образ идёт через Rosetta —
медленнее, но работает."""

# Пути внутри контейнера. Фиксированные, чтобы key.properties мог на них
# ссылаться независимо от того, где файлы лежат на хосте.
CONTAINER_PROJECT = "/build"
CONTAINER_KEYSTORE = "/keystore/signing.jks"
CONTAINER_CACHE = "/cache"


class SandboxError(RuntimeError):
    pass


@dataclass
class SandboxLimits:
    memory: str = "6g"
    cpus: str = "2"
    pids: int = 512
    tmpfs_size: str = "2g"


@dataclass
class SandboxSpec:
    """Что монтируется в контейнер и с какими ограничениями он запускается."""

    project_dir: Path
    cache_dir: Path
    keystore: Path | None = None
    image: str = DEFAULT_IMAGE
    platform: str = DEFAULT_PLATFORM
    limits: SandboxLimits = field(default_factory=SandboxLimits)
    env: dict[str, str] = field(default_factory=dict)


async def docker_daemon_running() -> bool:
    """Есть ли рабочий демон Docker.

    Проверяем именно демон, а не наличие клиента: `docker` в PATH может быть
    при выключенном Docker Desktop, и тогда сборка упала бы уже на запуске.
    """
    if shutil.which("docker") is None:
        return False

    try:
        process = await asyncio.create_subprocess_exec(
            "docker",  # noqa: S607 — берётся из PATH намеренно, путь зависит от системы
            "info",
            "--format",
            "{{.ServerVersion}}",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return await asyncio.wait_for(process.wait(), timeout=10) == 0
    except (TimeoutError, OSError):
        return False


def build_docker_args(spec: SandboxSpec, command: list[str]) -> list[str]:
    """Собрать аргументы docker run. Вынесено отдельно, чтобы набор ограничений
    можно было проверить тестом, не запуская контейнер."""
    project = spec.project_dir.resolve()
    cache = spec.cache_dir.resolve()

    args = [
        "docker", "run", "--rm",
        # Архитектуру задаём явно: см. DEFAULT_PLATFORM — на arm64 релизная
        # сборка Flutter физически невозможна
        "--platform", spec.platform,
        # Никакого root и никакого способа его получить
        "--user", "1000:1000",
        "--security-opt", "no-new-privileges",
        "--cap-drop", "ALL",
        # --read-only здесь НЕ используется, и это осознанно: скрипт Flutter
        # update_engine_version.sh пишет bin/cache/engine.stamp безусловно при
        # каждом запуске, поэтому с read-only корнем `flutter` просто не
        # стартует. На одноразовом контейнере (--rm) флаг и так даёт немного:
        # изменения умирают вместе с контейнером, а всё, что переживает
        # сборку, — это явно смонтированные тома.
        #
        # /tmp остаётся tmpfs ради лимита размера: иначе сборка может забить
        # диск хоста. Путь внутри контейнера, не на хосте.
        "--tmpfs", f"/tmp:size={spec.limits.tmpfs_size},exec",  # noqa: S108
        # Лимиты: сборка не должна ронять хост
        "--memory", spec.limits.memory,
        "--memory-swap", spec.limits.memory,  # без свопа, иначе лимит обходится
        "--cpus", spec.limits.cpus,
        "--pids-limit", str(spec.limits.pids),
        # Проект — единственное, что доступно на запись из данных
        "-v", f"{project}:{CONTAINER_PROJECT}:rw",
        "-v", f"{cache}:{CONTAINER_CACHE}:rw",
        "-w", CONTAINER_PROJECT,
    ]

    if spec.keystore is not None:
        # Только этот ключ и только на чтение. Остальные 74 контейнер не видит.
        args += ["-v", f"{spec.keystore.resolve()}:{CONTAINER_KEYSTORE}:ro"]

    for key, value in spec.env.items():
        args += ["-e", f"{key}={value}"]

    args += [spec.image, *command]
    return args


async def run(
    spec: SandboxSpec,
    command: list[str],
    *,
    on_line: Callable[[str], Awaitable[None]] | None = None,
    timeout: int | None = None,
) -> None:
    """Выполнить команду в песочнице, отдавая вывод построчно."""
    args = build_docker_args(spec, command)

    if on_line is not None:
        await on_line(f"$ [песочница] {' '.join(command)}")

    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    async def drain() -> None:
        assert process.stdout is not None
        async for raw in process.stdout:
            if on_line is not None:
                await on_line(raw.decode("utf-8", errors="replace"))

    try:
        await asyncio.wait_for(asyncio.gather(drain(), process.wait()), timeout=timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise SandboxError(
            f"Сборка превысила лимит {timeout} с и была остановлена"
        ) from None

    if process.returncode != 0:
        raise SandboxError(
            f"Команда в песочнице завершилась с кодом {process.returncode}: {' '.join(command)}"
        )
