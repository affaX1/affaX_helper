"""Задача сборки: ZIP Flutter-проекта -> подписанные APK и AAB.

Перенос пайплайна из `app/builds.py` с тремя изменениями:

1. **Кэши не чистятся.** В v1 перед каждой сборкой вызывался `flutter clean`
   и удалялись `.dart_tool`, `android/.gradle` — каждая сборка была холодной
   (3-8 минут). Здесь PUB_CACHE и GRADLE_USER_HOME общие и переживают сборки,
   чистится только `build/` внутри проекта.
2. **Ключ не попадает в артефакты.** key.properties ссылается на .jks в
   защищённом хранилище и удаляется до архивации исходников.
3. **Пароли не пишутся в config.json.** В v1 туда клался `config.__dict__`
   с настоящими паролями (`builds.py:92`).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select, update

from apps.worker.progress import JobReporter
from packages.core import crypto, sandbox
from packages.core.flutter import project as fp
from packages.core.icons import generator as icons
from packages.core.keystore import service as keystore_service
from packages.core.settings import get_settings
from packages.core.storage import archive
from packages.db.models import Artifact, ArtifactKind, Project, ProjectStatus
from packages.db.session import session_scope


class BuildError(RuntimeError):
    pass


@dataclass
class BuildInputs:
    project_id: int
    project_key: str
    app_name: str
    package_name: str
    version_name: str
    version_code: int
    zip_path: Path
    logo_path: Path | None
    keystore_path: Path
    keystore_alias: str
    store_password_enc: bytes
    key_password_enc: bytes
    icon_bg_color: str = icons.DEFAULT_BG
    icon_scale_percent: int = 70


async def _run(
    command: list[str],
    cwd: Path,
    reporter: JobReporter,
    *,
    env: dict[str, str] | None = None,
    timeout: int | None = None,
) -> None:
    """Запустить команду, стримя вывод в лог задачи построчно."""
    await reporter.log(f"$ {' '.join(command)}", level="cmd")

    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
    )

    async def drain() -> None:
        assert process.stdout is not None
        async for raw in process.stdout:
            await reporter.log(raw.decode("utf-8", errors="replace"))

    try:
        await asyncio.wait_for(asyncio.gather(drain(), process.wait()), timeout=timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise BuildError(
            f"Команда превысила лимит {timeout} с и была остановлена: {command[0]}"
        ) from None

    if process.returncode != 0:
        raise BuildError(f"Команда завершилась с кодом {process.returncode}: {' '.join(command)}")


def _cache_root(project_key: str | None = None) -> Path:
    """Каталог кэшей Gradle и pub.

    Для сборки в песочнице кэш свой на каждый проект. Общий кэш был бы быстрее
    на первой сборке нового приложения, но давал бы чужому build.gradle
    возможность подменить в нём артефакт и повлиять на сборки других проектов.
    Повторные сборки одного проекта — как раз тот случай, где кэш и важен, —
    остаются быстрыми.
    """
    root = get_settings().data_dir / "cache"
    cache_root = root / project_key if project_key else root
    for path in (cache_root / "pub", cache_root / "gradle"):
        path.mkdir(parents=True, exist_ok=True)
    return cache_root


def _build_env() -> dict[str, str]:
    """Окружение с общими кэшами — то, ради чего вторая сборка идёт в разы быстрее."""
    import os

    settings = get_settings()
    env = dict(os.environ)
    cache_root = _cache_root()
    env["PUB_CACHE"] = str((cache_root / "pub").resolve())
    env["GRADLE_USER_HOME"] = str((cache_root / "gradle").resolve())
    if settings.java_home:
        env["JAVA_HOME"] = settings.java_home
    return env


async def _resolve_sandbox(reporter: JobReporter) -> bool:
    """Решить, идёт ли сборка в контейнере, и сказать об этом в лог.

    Режим `auto` при отсутствии Docker собирает локально — это удобно, но
    небезопасно, поэтому предупреждение обязано быть заметным: в этом режиме
    чужой build.gradle читает те же файлы, что и сам сервис.
    """
    mode = get_settings().sandbox_mode

    if mode == "off":
        await reporter.log(
            "ВНИМАНИЕ: изоляция отключена (SANDBOX_MODE=off). Код из архива "
            "выполняется с правами сервиса и видит все ключи подписи.",
            level="error",
        )
        return False

    available = await sandbox.docker_daemon_running()
    if available:
        return True

    if mode == "required":
        raise BuildError(
            "Docker недоступен, а SANDBOX_MODE=required. Сборка не запущена: "
            "без изоляции чужой build.gradle получил бы доступ ко всем ключам подписи."
        )

    await reporter.log(
        "ВНИМАНИЕ: Docker недоступен, сборка идёт БЕЗ изоляции. Код из архива "
        "выполняется с правами сервиса и видит все ключи подписи и .env. "
        "Запусти Docker или поставь SANDBOX_MODE=required.",
        level="error",
    )
    return False


def _make_runner(
    sandboxed: bool,
    project_dir: Path,
    reporter: JobReporter,
    *,
    keystore_path: Path,
    project_key: str,
):
    """Вернуть функцию запуска flutter — в контейнере или локально.

    Обе ветки принимают одинаковые аргументы, поэтому дальше по коду
    нет ветвлений: разница спрятана здесь.
    """
    settings = get_settings()

    if sandboxed:
        spec = sandbox.SandboxSpec(
            project_dir=project_dir,
            cache_dir=_cache_root(project_key),
            keystore=keystore_path,
            image=settings.sandbox_image,
            platform=settings.sandbox_platform,
            limits=sandbox.SandboxLimits(
                memory=settings.sandbox_memory,
                cpus=settings.sandbox_cpus,
                pids=settings.sandbox_pids,
            ),
            # На Apple Silicon Gradle запускается через Rosetta. Нативный
            # file-watcher в этой связке периодически падает с
            # "Couldn't poll for events, error = 4" и сборка выглядит
            # зависшей. JVM также не должна просить больше памяти, чем лимит
            # контейнера.
            env={
                "GRADLE_OPTS": (
                    "-Dorg.gradle.vfs.watch=false "
                    "-Dorg.gradle.daemon=false "
                    "-Dorg.gradle.jvmargs=-Xmx4g -XX:MaxMetaspaceSize=1g"
                ),
            },
        )

        async def run_sandboxed(args: list[str], *, timeout: int | None = None) -> None:
            await sandbox.run(
                spec, ["flutter", *args], on_line=reporter.log, timeout=timeout
            )

        return run_sandboxed

    env = _build_env()

    async def run_local(args: list[str], *, timeout: int | None = None) -> None:
        await _run([settings.flutter_bin, *args], project_dir, reporter, env=env, timeout=timeout)

    return run_local


def _clean_project_build_dirs(project_dir: Path) -> None:
    """Убрать только выходные каталоги проекта.

    Глобальные кэши (PUB_CACHE, GRADLE_USER_HOME) не трогаем — именно их
    удаление делало каждую сборку в v1 холодной.
    """
    for relative in ("build", "android/app/build", "ios/build"):
        archive.remove_path_if_exists(project_dir / relative)


async def _pulse_progress(
    reporter: JobReporter, started: float, start: int, end: int, timeout: int
) -> None:
    """Плавно двигает индикатор внутри долгого шага, но не доходит до конца."""
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(4)
        elapsed = loop.time() - started
        # Оставляем запас: настоящий переход на следующий шаг означает завершение команды.
        fraction = min(0.92, elapsed / max(timeout, 1))
        await reporter.progress(start + round((end - start) * fraction))


async def run_build(ctx: dict, job_id: int, inputs_json: dict) -> dict:
    """Точка входа ARQ."""
    settings = get_settings()
    reporter = JobReporter(job_id)
    inputs = BuildInputs(
        **{
            **inputs_json,
            "zip_path": Path(inputs_json["zip_path"]),
            "logo_path": Path(inputs_json["logo_path"]) if inputs_json.get("logo_path") else None,
            "keystore_path": Path(inputs_json["keystore_path"]),
            "store_password_enc": bytes(inputs_json["store_password_enc"]),
            "key_password_enc": bytes(inputs_json["key_password_enc"]),
        }
    )

    work_root = settings.work_dir / f"job_{job_id}"
    # Каталог на КАЖДУЮ версию, а не один на проект: иначе вторая сборка
    # перезаписывает app-release.apk первой, и все прошлые версии в интерфейсе
    # начинают указывать на один и тот же свежий файл.
    output_root = settings.output_dir / inputs.project_key / f"{inputs.version_name}+{inputs.version_code}"
    store_password = key_password = ""

    try:
        await reporter.start(worker_id=ctx.get("worker_id", ""))

        await reporter.step("Распаковка проекта", 5)
        archive.remove_path_if_exists(work_root)
        work_root.mkdir(parents=True, exist_ok=True)
        output_root.mkdir(parents=True, exist_ok=True)
        skipped_links = archive.safe_extract_zip(inputs.zip_path, work_root)
        if skipped_links:
            await reporter.log(
                f"Пропущено символических ссылок: {skipped_links} "
                f"(ios/.symlinks и подобные — их восстановит pod install)"
            )
        project_dir = archive.find_flutter_project(work_root)
        archive.validate_project(project_dir)

        await reporter.step("Настройка имени, package и версии", 15)
        config = fp.AppConfig(
            app_name=inputs.app_name,
            package_name=inputs.package_name,
            version_name=inputs.version_name,
            version_code=inputs.version_code,
        )
        fp.apply(project_dir, config)

        sandboxed = await _resolve_sandbox(reporter)
        if sandboxed:
            await reporter.log(
                f"Сборка изолирована: контейнер {settings.sandbox_image}, "
                f"смонтирован только ключ {inputs.keystore_path.name}"
            )

        # Пароли расшифровываются только здесь и живут до конца сборки
        store_password = crypto.decrypt(inputs.store_password_enc)
        key_password = crypto.decrypt(inputs.key_password_enc)
        keystore_service.write_key_properties(
            project_dir / "android",
            store_password=store_password,
            key_password=key_password,
            alias=inputs.keystore_alias,
            # В песочнице ключ виден по фиксированному пути внутри контейнера;
            # путь хоста там не существует
            store_file=(
                sandbox.CONTAINER_KEYSTORE if sandboxed else str(inputs.keystore_path.resolve())
            ),
        )

        play_icon: Path | None = None
        if inputs.logo_path and inputs.logo_path.exists():
            await reporter.step("Генерация иконок", 25)
            icon_result = icons.generate(
                project_dir,
                inputs.logo_path,
                scale_percent=inputs.icon_scale_percent,
                background_color=inputs.icon_bg_color,
                play_icon_dir=output_root,
            )
            play_icon = icon_result.play_icon
            await reporter.log(
                f"Иконок сгенерировано: {len(icon_result.launcher_files)} + Play 512×512"
            )

        _clean_project_build_dirs(project_dir)
        run_flutter = _make_runner(
            sandboxed,
            project_dir,
            reporter,
            keystore_path=inputs.keystore_path,
            project_key=inputs.project_key,
        )

        async def run_phase(args: list[str], start: int, end: int, timeout: int) -> None:
            """Показывать живой прогресс даже когда Flutter молчит между загрузками."""
            started = asyncio.get_running_loop().time()
            pulse = asyncio.create_task(_pulse_progress(reporter, started, start, end, timeout))
            try:
                await run_flutter(args, timeout=timeout)
            finally:
                pulse.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pulse
                await reporter.progress(end)

        await reporter.step("Загрузка зависимостей", 35)
        await run_phase(["pub", "get"], 35, 50, 900)

        await reporter.step("Сборка APK", 55)
        await run_phase(["build", "apk", "--release"], 55, 75, settings.build_timeout_seconds)

        await reporter.step("Сборка AAB", 80)
        await run_phase(
            ["build", "appbundle", "--release"], 80, 90, settings.build_timeout_seconds
        )

        await reporter.step("Сбор артефактов", 90)
        artifacts = _collect_artifacts(project_dir, output_root)

        await reporter.step("Упаковка исходников", 95)
        removed = keystore_service.cleanup_signing_material(project_dir)
        await reporter.log(f"Удалено секретов перед архивацией: {len(removed)}")
        _clean_project_build_dirs(project_dir)
        archive.remove_path_if_exists(project_dir / ".dart_tool")

        source_zip = archive.make_archive(project_dir, output_root / f"{inputs.project_key}_source")
        artifacts["source_zip"] = str(source_zip)
        if play_icon:
            artifacts["icon_play"] = str(play_icon)

        # Публичный конфиг: пароли замаскированы. В v1 сюда писался
        # config.__dict__ с настоящими значениями.
        (output_root / "config.json").write_text(
            json.dumps(
                {
                    "app_name": inputs.app_name,
                    "package_name": inputs.package_name,
                    "version_name": inputs.version_name,
                    "version_code": inputs.version_code,
                    "key_alias": inputs.keystore_alias,
                    "store_password": "***",
                    "key_password": "***",
                    "project_key": inputs.project_key,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        await _register_artifacts(job_id, inputs.project_id, artifacts)
        await _set_project_status(inputs.project_id, ProjectStatus.ready)

        await reporter.finish(result=artifacts)
        return artifacts

    except Exception as exc:
        await _set_project_status(inputs.project_id, ProjectStatus.failed)
        await reporter.fail(f"{type(exc).__name__}: {exc}")
        raise
    finally:
        # Затираем пароли из памяти процесса
        store_password = key_password = ""
        archive.remove_path_if_exists(work_root)


ARTIFACT_KINDS = {
    "apk": ArtifactKind.apk,
    "aab": ArtifactKind.aab,
    "mapping": ArtifactKind.mapping,
    "source_zip": ArtifactKind.source_zip,
    "icon_play": ArtifactKind.icon_play,
}


async def _register_artifacts(job_id: int, project_id: int, artifacts: dict[str, str]) -> None:
    """Записать артефакты в БД, чтобы их было видно в интерфейсе и можно было скачать."""
    async with session_scope() as session:
        for key, path_str in artifacts.items():
            kind = ARTIFACT_KINDS.get(key)
            path = Path(path_str)
            if kind is None or not path.is_file():
                continue

            existing = await session.scalar(
                select(Artifact).where(Artifact.job_id == job_id, Artifact.kind == kind)
            )
            if existing:
                continue

            session.add(
                Artifact(
                    project_id=project_id,
                    job_id=job_id,
                    kind=kind,
                    filename=path.name,
                    size_bytes=path.stat().st_size,
                    sha256=_sha256(path),
                    local_path=str(path),
                )
            )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


async def _set_project_status(project_id: int, status: ProjectStatus) -> None:
    async with session_scope() as session:
        await session.execute(update(Project).where(Project.id == project_id).values(status=status))


def _collect_artifacts(project_dir: Path, output_root: Path) -> dict[str, str]:
    outputs = {
        "apk": project_dir / "build" / "app" / "outputs" / "flutter-apk" / "app-release.apk",
        "aab": project_dir / "build" / "app" / "outputs" / "bundle" / "release" / "app-release.aab",
        "mapping": project_dir / "build" / "app" / "outputs" / "mapping" / "release" / "mapping.txt",
    }
    collected: dict[str, str] = {}
    missing: list[str] = []

    for kind, source in outputs.items():
        if source.exists():
            target = output_root / source.name
            shutil.copy2(source, target)
            collected[kind] = str(target)
        elif kind != "mapping":  # mapping.txt появляется только при включённом R8
            missing.append(str(source))

    if missing:
        raise BuildError("Не найдены файлы сборки: " + ", ".join(missing))
    return collected
