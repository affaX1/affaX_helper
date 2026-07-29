"""Тесты набора ограничений песочницы.

Проверяют состав аргументов docker run без запуска контейнера: каждый флаг
здесь закрывает конкретный способ выбраться наружу, и молча потерять любой
из них при рефакторинге нельзя.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from packages.core import sandbox


@pytest.fixture
def spec(tmp_path: Path) -> sandbox.SandboxSpec:
    project = tmp_path / "project"
    cache = tmp_path / "cache"
    keystore = tmp_path / "keys" / "affax_apps67.jks"
    for p in (project, cache, keystore.parent):
        p.mkdir(parents=True, exist_ok=True)
    keystore.write_bytes(b"key")
    return sandbox.SandboxSpec(project_dir=project, cache_dir=cache, keystore=keystore)


def _args(spec: sandbox.SandboxSpec, command=None) -> list[str]:
    return sandbox.build_docker_args(spec, command or ["flutter", "build", "apk"])


def test_container_is_disposable(spec):
    assert "--rm" in _args(spec)


def test_platform_is_pinned_to_x64(spec):
    """Flutter поставляет AOT-снапшоттер для Android только под linux-x64.
    На arm64 релизная сборка падает с «Failed to find .../gen_snapshot»,
    поэтому архитектуру задаём явно, а не полагаемся на хост."""
    args = _args(spec)
    assert args[args.index("--platform") + 1] == "linux/amd64"


def test_runs_as_unprivileged_user(spec):
    args = _args(spec)
    assert args[args.index("--user") + 1] == "1000:1000"


def test_privilege_escalation_is_blocked(spec):
    args = _args(spec)
    assert args[args.index("--security-opt") + 1] == "no-new-privileges"
    assert args[args.index("--cap-drop") + 1] == "ALL"


def test_tmp_is_tmpfs_with_size_cap(spec):
    """Лимит на /tmp: без него сборка может забить диск хоста."""
    args = _args(spec)
    tmpfs = [args[i + 1] for i, a in enumerate(args) if a == "--tmpfs"]
    assert any(m.startswith("/tmp:") and "size=" in m for m in tmpfs)


def test_root_is_writable_because_flutter_requires_it(spec):
    """--read-only несовместим с flutter: update_engine_version.sh пишет
    bin/cache/engine.stamp при каждом запуске. Контейнер одноразовый (--rm),
    поэтому запись никуда не переживает сборку."""
    assert "--read-only" not in _args(spec)
    assert "--rm" in _args(spec)


def test_resource_limits_are_set(spec):
    args = _args(spec)
    assert args[args.index("--memory") + 1] == "6g"
    assert args[args.index("--cpus") + 1] == "2"
    assert args[args.index("--pids-limit") + 1] == "512"


def test_swap_equals_memory_so_limit_cannot_be_bypassed(spec):
    """Без --memory-swap контейнер уходит в своп и лимит памяти обходится."""
    args = _args(spec)
    assert args[args.index("--memory-swap") + 1] == args[args.index("--memory") + 1]


def test_only_own_keystore_is_mounted_and_read_only(spec):
    mounts = [a for i, a in enumerate(_args(spec)) if _args(spec)[i - 1] == "-v"]
    keystore_mounts = [m for m in mounts if m.endswith(f"{sandbox.CONTAINER_KEYSTORE}:ro")]

    assert len(keystore_mounts) == 1, "должен монтироваться ровно один ключ"
    assert keystore_mounts[0].startswith(str(spec.keystore.resolve()))
    # Каталог с ключами целиком не монтируется — иначе видны чужие
    assert not any(m.startswith(str(spec.keystore.parent.resolve()) + ":") for m in mounts)


def test_build_without_keystore_mounts_none(tmp_path: Path):
    project, cache = tmp_path / "p", tmp_path / "c"
    project.mkdir()
    cache.mkdir()
    args = sandbox.build_docker_args(
        sandbox.SandboxSpec(project_dir=project, cache_dir=cache), ["flutter", "--version"]
    )
    assert not any(sandbox.CONTAINER_KEYSTORE in a for a in args)


def test_project_is_mounted_writable_at_fixed_path(spec):
    args = _args(spec)
    assert f"{spec.project_dir.resolve()}:{sandbox.CONTAINER_PROJECT}:rw" in args
    assert args[args.index("-w") + 1] == sandbox.CONTAINER_PROJECT


def test_cache_is_shared_for_speed(spec):
    assert f"{spec.cache_dir.resolve()}:{sandbox.CONTAINER_CACHE}:rw" in _args(spec)


def test_command_goes_after_image(spec):
    args = _args(spec, ["flutter", "build", "appbundle"])
    assert args[-4:] == ["affax-builder:latest", "flutter", "build", "appbundle"]


def test_env_is_passed_through(tmp_path: Path):
    project, cache = tmp_path / "p", tmp_path / "c"
    project.mkdir()
    cache.mkdir()
    args = sandbox.build_docker_args(
        sandbox.SandboxSpec(project_dir=project, cache_dir=cache, env={"FOO": "bar"}),
        ["true"],
    )
    assert args[args.index("-e") + 1] == "FOO=bar"


def test_host_paths_never_leak_into_container_paths(spec):
    """Внутри контейнера пути фиксированы: key.properties ссылается на
    /keystore/signing.jks, а не на путь хоста, который там не существует."""
    assert sandbox.CONTAINER_KEYSTORE.startswith("/")
    assert "affaX_helper" not in sandbox.CONTAINER_KEYSTORE
    assert "affaX_helper" not in sandbox.CONTAINER_PROJECT
