"""Доменные операции над проектами: создание, постановка сборки.

Здесь живёт логика, которая нужна и веб-интерфейсу, и Telegram-боту, —
поэтому она не в роутерах.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from apps.api import app_settings
from packages.core import crypto, queue
from packages.core.flutter.project import PACKAGE_RE, sanitize_package_name
from packages.core.keystore import service as keystore_service
from packages.core.settings import get_settings
from packages.db.models import (
    Job,
    JobStatus,
    JobType,
    Keystore,
    Project,
    ProjectStatus,
    User,
)
from packages.security import Access, Permission, access_for

# Один символ — тоже валидный ключ: коротким удобно быстро проверить сборку,
# а запрет на него ничего не защищает
PROJECT_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


class ServiceError(ValueError):
    pass


@dataclass
class NewProject:
    """Что пришло из формы. None означает «взять из настроек» — так форма
    может оставлять поля пустыми, а дефолты живут в одном месте."""

    name: str
    package_name: str
    key: str = ""
    """Пусто — соберётся из названия. Ключ становится именем файла подписи,
    поэтому задавать его вручную нужно только тогда, когда он обязан совпасть
    с уже существующим .jks."""
    version_name: str | None = None
    icon_bg_color: str | None = None
    icon_scale_percent: int | None = None
    category: str | None = None
    keystore_password: str | None = None
    """Пусто — сгенерируется короткий читаемый пароль."""
    keystore_alias: str | None = None
    generate_keystore: bool = True
    """False — проект создаётся без ключа, чтобы сразу импортировать свой."""
    owner_id: int | None = None
    """Кто создал. None остаётся у проектов, заведённых до появления входа."""


_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    # Узбекский и казахский — приложения делаются в том числе под них
    "ў": "o", "қ": "q", "ғ": "g", "ҳ": "h", "ә": "a", "і": "i", "ң": "n",
    "ө": "o", "ұ": "u", "ү": "u", "һ": "h",
}


def transliterate(text: str) -> str:
    """Кириллица в латиницу для ключа проекта.

    Ключ становится именем файла (`var/keystores/<ключ>.jks`), поэтому должен
    быть латинским. Без транслитерации «Детские сказки» дало бы пустоту и
    ключ вида app-7, по которому потом не понять, что это за проект.
    """
    return "".join(_TRANSLIT.get(ch, _TRANSLIT.get(ch.lower(), ch)) for ch in text)


async def suggest_key(session: AsyncSession, name: str, package_name: str = "") -> str:
    """Свободный ключ проекта по названию.

    Источники по убыванию осмысленности: название, затем последняя часть
    package name, затем просто «app». Пустой результат возможен — например,
    у названия из одних эмодзи, — и падать из-за этого не стоит: ключ
    служебный, человек его в форме уже не видит.
    """
    tail = package_name.rsplit(".", 1)[-1] if package_name else ""
    base = ""
    for candidate in (transliterate(name), tail, "app"):
        try:
            base = normalize_key(candidate)
            break
        except ServiceError:
            continue

    # Оставляем место под суффикс: длиннее 63 символов ключ не пройдёт проверку
    base = base[:50].rstrip("_-") or "app"

    key, attempt = base, 2
    while await session.scalar(select(Project.id).where(Project.key == key)):
        key = f"{base}-{attempt}"
        attempt += 1
    return key


def normalize_key(raw: str) -> str:
    """`Affax Apps 67` -> `affax_apps67`, но `app_291` остаётся как есть.

    Ключ связывает проект, логотип и файл подписи по имени, поэтому важно
    не переименовывать то, что уже названо. Схлопывается только пробел перед
    номером — подчёркивание пользователь поставил осознанно, и существующие
    ключи названы именно так (app_291.jks).
    """
    key = raw.strip().lower()
    key = re.sub(r"(apps?)\s+(\d+)", r"\1\2", key)
    key = re.sub(r"[^a-z0-9_-]+", "_", key).strip("_-")
    key = re.sub(r"_+", "_", key)
    if not PROJECT_KEY_RE.match(key):
        raise ServiceError(f"Не удалось построить ключ проекта из «{raw}»")
    return key


async def create_project(session: AsyncSession, data: NewProject) -> Project:
    """Создать проект и сгенерировать для него ключ подписи.

    Ключ генерируется сразу: приложение без ключа бессмысленно, а забытый
    ключ на этапе публикации означает, что обновлять приложение уже нельзя.
    """
    package_name = sanitize_package_name(data.package_name)
    if not PACKAGE_RE.match(package_name):
        raise ServiceError(f"Невалидный package name: {package_name}")

    if data.key.strip():
        key = normalize_key(data.key)
        # Занятость проверяется только для заданного вручную: подобранный
        # автоматически уже свободен, и сообщать «занято» было бы нечестно —
        # человек этот ключ не вводил и повлиять на него не может
        if await session.scalar(select(Project.id).where(Project.key == key)):
            raise ServiceError(f"Проект с ключом {key} уже существует")
    else:
        key = await suggest_key(session, data.name, package_name)

    defaults = await app_settings.get_settings(session)

    project = Project(
        key=key,
        name=data.name.strip(),
        package_name=package_name,
        category=data.category or defaults.default_category,
        version_name=(data.version_name or "").strip() or defaults.default_version_name,
        version_code=1,
        icon_bg_color=data.icon_bg_color or defaults.icon_bg_color,
        icon_scale_percent=(
            data.icon_scale_percent
            if data.icon_scale_percent is not None
            else defaults.icon_scale_percent
        ),
        status=ProjectStatus.draft,
        owner_id=data.owner_id,
    )
    session.add(project)
    await session.flush()

    if not data.generate_keystore:
        # Ключ будет импортирован отдельным шагом — так делают для приложений,
        # которые уже опубликованы и обновляются только своей исходной подписью
        return project

    try:
        generated = keystore_service.generate(
            key,
            project.name,
            alias=data.keystore_alias or defaults.keystore_alias,
            # DN попадает в сертификат и виден всем, кто скачает APK,
            # поэтому берётся из настроек, а не из констант в коде
            dname=app_settings.build_dname(defaults, project.name),
            password=data.keystore_password or None,
            validity_days=defaults.keystore_validity_days,
            password_length=defaults.keystore_password_length,
        )
    except keystore_service.KeystoreError as exc:
        raise ServiceError(str(exc)) from exc

    session.add(
        Keystore(
            project_id=project.id,
            alias=generated.alias,
            store_password_enc=crypto.encrypt(generated.store_password),
            key_password_enc=crypto.encrypt(generated.key_password),
            file_path=str(generated.path),
            sha256_fingerprint=generated.sha256_fingerprint,
            dname=generated.dname,
            valid_until=generated.valid_until,
        )
    )
    await session.flush()
    return project


async def create_project_flow(
    session: AsyncSession,
    data: NewProject,
    *,
    keystore_path: Path | None,
    zip_path: Path | None,
    logo_path: Path | None,
    backend: str,
) -> tuple[Project, Job | None]:
    """Создание проекта целиком: ключ (сгенерированный или импортированный)
    и, если приложен архив, сразу поставленная сборка.

    Живёт здесь, а не в роутере, потому что вызывается из двух мест: HTML-формы,
    которая на ошибке перерисовывает страницу, и JSON-API, которое отдаёт 400.
    """
    project = await create_project(session, data)

    if keystore_path is not None:
        await attach_existing_keystore(
            session,
            project,
            source_path=keystore_path,
            alias=data.keystore_alias or "upload",
            store_password=data.keystore_password or "",
        )

    if zip_path is None:
        return project, None

    job = await queue_build(
        session, project, zip_path=zip_path, logo_path=logo_path, backend=backend
    )
    return project, job


async def attach_existing_keystore(
    session: AsyncSession,
    project: Project,
    *,
    source_path: Path,
    alias: str,
    store_password: str,
    key_password: str | None = None,
) -> Keystore:
    """Подключить к проекту уже существующий .jks.

    Нужно, когда приложение уже опубликовано: обновить его можно только тем же
    ключом, которым подписан первый релиз. Сгенерировать новый здесь нельзя —
    Play отвергнет загрузку с чужой подписью.

    `key_password` по умолчанию равен паролю хранилища: так устроен PKCS12,
    и так же чаще всего сделаны старые JKS. Если у ключа отдельный пароль —
    он проверяется отдельно.
    """
    if not source_path.is_file():
        raise ServiceError("Файл keystore не найден")

    if not keystore_service.verify_password(source_path, store_password, alias=alias):
        raise ServiceError(
            "Хранилище не открывается этим паролем. Проверь store password "
            "и alias — он должен совпадать с тем, что внутри файла."
        )

    resolved_key_password = key_password or store_password
    if not keystore_service.verify_key_readable(
        source_path, store_password, resolved_key_password, alias
    ):
        raise ServiceError(
            "Хранилище открылось, но приватный ключ этим key password не читается. "
            "Сборка упала бы на этапе подписи."
        )

    settings = get_settings()
    settings.keystore_dir.mkdir(parents=True, exist_ok=True)
    settings.keystore_dir.chmod(0o700)
    destination = settings.keystore_dir / f"{project.key}.jks"
    if source_path.resolve() != destination.resolve():
        shutil.copy2(source_path, destination)
    destination.chmod(0o600)

    fingerprint, valid_until = keystore_service.inspect(destination, store_password, alias=alias)

    # Замена ключа: старая запись убирается, файл остаётся на диске —
    # удалять ключ подписи автоматически слишком опасно.
    existing = await session.scalar(select(Keystore).where(Keystore.project_id == project.id))
    if existing is not None:
        await session.delete(existing)
        await session.flush()

    keystore = Keystore(
        project_id=project.id,
        alias=alias,
        store_password_enc=crypto.encrypt(store_password),
        key_password_enc=crypto.encrypt(resolved_key_password),
        file_path=str(destination),
        sha256_fingerprint=fingerprint,
        valid_until=valid_until,
    )
    session.add(keystore)
    await session.flush()
    return keystore


async def queue_build(
    session: AsyncSession,
    project: Project,
    *,
    zip_path: Path,
    logo_path: Path | None,
    backend: str,
    version_name: str | None = None,
    version_code: int | None = None,
) -> Job:
    """Поставить сборку в очередь.

    Версию можно задать вручную; пустые поля означают «как в прошлый раз»
    для version_name и «+1» для version_code.
    """
    keystore = await session.scalar(select(Keystore).where(Keystore.project_id == project.id))
    if keystore is None:
        raise ServiceError("У проекта нет ключа подписи")

    if version_name:
        project.version_name = version_name.strip()

    if version_code is not None:
        # Play принимает только строго возрастающий version_code, поэтому
        # ручной ввод проверяем сразу, а не ловим отказ при загрузке.
        used = await _max_built_version_code(session, project)
        if used is not None and version_code <= used:
            raise ServiceError(
                f"version_code {version_code} не больше уже собранного {used}. "
                f"Google Play принимает только возрастающие значения."
            )
        project.version_code = version_code
    else:
        project.version_code = await _next_version_code(session, project)

    project.status = ProjectStatus.building

    job = Job(
        project_id=project.id,
        type=JobType.build,
        status=JobStatus.queued,
        current_step="В очереди",
        version_name=project.version_name,
        version_code=project.version_code,
        input_json={"zip": zip_path.name, "logo": logo_path.name if logo_path else None},
    )
    session.add(job)
    await session.flush()

    payload = {
        "project_id": project.id,
        "project_key": project.key,
        "app_name": project.name,
        "package_name": project.package_name,
        "version_name": project.version_name,
        "version_code": project.version_code,
        "zip_path": str(zip_path),
        "logo_path": str(logo_path) if logo_path else None,
        "keystore_path": keystore.file_path,
        "keystore_alias": keystore.alias,
        "store_password_enc": list(keystore.store_password_enc),
        "key_password_enc": list(keystore.key_password_enc),
        "icon_bg_color": project.icon_bg_color,
        "icon_scale_percent": project.icon_scale_percent,
    }

    job.arq_job_id = await queue.enqueue("run_build", job.id, payload, backend=backend)
    return job


async def _max_built_version_code(session: AsyncSession, project: Project) -> int | None:
    """Наибольший version_code среди успешно собранных версий."""
    return await session.scalar(
        select(func.max(Job.version_code)).where(
            Job.project_id == project.id, Job.status == JobStatus.success
        )
    )


async def _next_version_code(session: AsyncSession, project: Project) -> int:
    """Следующий version_code: на единицу больше последнего успешно собранного.

    version_code обязан строго расти, иначе Play отклонит загрузку. В v1 его
    вводили руками, и забытый инкремент выяснялся уже при заливке в консоль.
    Первая сборка использует текущее значение проекта как есть.
    """
    used = await _max_built_version_code(session, project)
    return used + 1 if used is not None else max(project.version_code, 1)


def _like_pattern(query: str) -> str:
    """Экранировать спецсимволы LIKE, чтобы «100%» искалось как текст,
    а не как шаблон «любая строка»."""
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def owned_by(user: User | None) -> tuple:
    """Условие «проекты, доступные этому человеку», для where().

    Возвращает кортеж, чтобы разворачиваться в where(*owned_by(user)): для
    владельца это пустой кортеж, то есть отсутствие ограничения, и не нужно
    городить where(True).

    Проекты без владельца видны только владельцу системы: они остались от
    времён до входа, и отдать их первому попавшемуся оператору нельзя —
    вместе с проектом он получит доступ к паролю ключа подписи.

    Уровень доступа берётся из матрицы §5.4a, а не сравнением с конкретной
    ролью: разработчик по ней видит только свои проекты, остальные роли —
    все. Со сравнением `role == ...` каждая новая роль молча получала бы
    видимость чужих проектов.
    """
    if user is None:
        return (Project.id.is_(None),)  # заведомо пусто

    access = access_for(user.role, Permission.applications_view)
    if access is Access.full:
        return ()
    if access is Access.own:
        return (Project.owner_id == user.id,)
    return (Project.id.is_(None),)


async def list_projects(
    session: AsyncSession,
    query: str | None = None,
    *,
    user: User | None = None,
    all_users: bool = False,
) -> list[Project]:
    """Список проектов. Непустой query фильтрует по названию, package и ключу.

    ilike в SQLAlchemy сам приводится к диалекту: ILIKE на Postgres,
    lower() LIKE lower() на SQLite — поиск работает без учёта регистра в обоих.

    По умолчанию отдаются только проекты переданного пользователя, и забытый
    user даёт пустой список, а не чужие проекты. Обслуживающим вызовам,
    которым действительно нужно всё, приходится сказать это вслух.
    """
    statement = select(Project).options(selectinload(Project.keystore))

    if not all_users:
        statement = statement.where(*owned_by(user))

    if query and query.strip():
        pattern = _like_pattern(query.strip())
        statement = statement.where(
            or_(
                Project.name.ilike(pattern, escape="\\"),
                Project.package_name.ilike(pattern, escape="\\"),
                Project.key.ilike(pattern, escape="\\"),
            )
        )

    rows = await session.scalars(statement.order_by(Project.created_at.desc()))
    return list(rows)


async def get_project(
    session: AsyncSession,
    project_id: int,
    *,
    user: User | None = None,
    all_users: bool = False,
) -> Project | None:
    """Проект по id — и только если он доступен этому пользователю.

    Ограничение здесь, а не в роутере: иначе достаточно одного места, где
    проверку забыли, чтобы чужой проект открывался по прямой ссылке вместе
    с паролем ключа подписи. Чужой проект неотличим от несуществующего —
    404, а не 403, чтобы по коду ответа нельзя было пересчитать чужие id.
    """
    statement = (
        select(Project)
        .where(Project.id == project_id)
        .options(selectinload(Project.keystore), selectinload(Project.jobs))
    )
    if not all_users:
        statement = statement.where(*owned_by(user))
    return await session.scalar(statement)


async def get_job(
    session: AsyncSession,
    job_id: int,
    *,
    user: User | None = None,
    all_users: bool = False,
) -> Job | None:
    """Задача по id — и только если её проект доступен этому пользователю.

    Отдельная функция, потому что к задачам ведут четыре разные двери:
    страница задачи, опрос статуса, скачивание артефакта и лог. Проверка,
    размазанная по четырём роутерам, — это четыре шанса её забыть.
    """
    statement = (
        select(Job)
        .where(Job.id == job_id)
        .options(selectinload(Job.project))
        .join(Project, Job.project_id == Project.id)
    )
    if not all_users:
        statement = statement.where(*owned_by(user))
    return await session.scalar(statement)


async def recent_jobs(
    session: AsyncSession,
    limit: int = 20,
    *,
    user: User | None = None,
    all_users: bool = False,
) -> list[Job]:
    statement = select(Job).options(selectinload(Job.project))
    if not all_users:
        statement = statement.join(Project, Job.project_id == Project.id).where(*owned_by(user))
    rows = await session.scalars(statement.order_by(Job.created_at.desc()).limit(limit))
    return list(rows)
