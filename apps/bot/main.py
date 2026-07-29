"""Telegram-бот. Пока умеет одно: выдавать код для входа на сайт.

Запуск:  python -m apps.bot.main

Долгий опрос, а не webhook: webhook требует публичный HTTPS-адрес, а бот
должен работать и с локальной машины во время разработки.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import FSInputFile, Message
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from apps.api import auth, services
from packages.core import crypto
from packages.core.settings import get_settings
from packages.db.models import JobStatus, Project, User
from packages.db.session import dispose_engine, session_scope
from packages.security import Permission, allows

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(name)s: %(message)s")
logger = logging.getLogger("affax.bot")

dp = Dispatcher()


async def _user(message: Message) -> User | None:
    if message.from_user is None:
        return None
    async with session_scope() as session:
        return await session.scalar(select(User).where(User.telegram_id == message.from_user.id))


def _mention(user: User) -> str:
    return f"@{user.username}" if user.username else str(user.telegram_id)


@dp.message(Command("list"))
async def list_projects(message: Message) -> None:
    user = await _user(message)
    if user is None:
        await message.answer("Сначала отправь /start и войди через сайт.")
        return
    async with session_scope() as session:
        projects = await services.list_projects(session, user=user)
    if not projects:
        await message.answer("Проектов пока нет.")
        return
    lines = ["Проекты:"]
    for project in projects[:50]:
        lines.append(
            f"• <b>{project.key}</b> — {project.name} · "
            f"{project.status.value} · v{project.version_name}"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(Command("status"))
async def status(message: Message) -> None:
    user = await _user(message)
    value = (message.text or "").split(maxsplit=1)
    if user is None or len(value) != 2 or not value[1].isdigit():
        await message.answer("Использование: /status JOB_ID")
        return
    async with session_scope() as session:
        job = await services.get_job(session, int(value[1]), user=user)
    if job is None:
        await message.answer("Задача не найдена.")
        return
    await message.answer(
        f"Задача <b>#{job.id}</b>\nПроект: {job.project.name}\n"
        f"Статус: {job.status.value}\nШаг: {job.current_step or '—'}\n"
        f"Прогресс: {job.progress_percent}%",
        parse_mode="HTML",
    )


@dp.message(Command("cancel"))
async def cancel(message: Message) -> None:
    user = await _user(message)
    value = (message.text or "").split(maxsplit=1)
    if user is None or len(value) != 2 or not value[1].isdigit():
        await message.answer("Использование: /cancel JOB_ID")
        return
    async with session_scope() as session:
        job = await services.get_job(session, int(value[1]), user=user)
        if job is None:
            await message.answer("Задача не найдена.")
            return
        if job.status != JobStatus.queued:
            await message.answer("Отменить можно только задачу, которая ещё в очереди.")
            return
        job.status = JobStatus.cancelled
        job.message = "Отменено пользователем через Telegram"
        job.project.status = job.project.status.draft
    await message.answer(f"Задача #{value[1]} отменена.")


@dp.message(Command("key"))
async def key_info(message: Message) -> None:
    user = await _user(message)
    value = (message.text or "").split(maxsplit=1)
    # Пароль подписи в Telegram — то же чувствительное чтение, что и на сайте,
    # поэтому право берётся из общей матрицы (§5.4a), а не из отдельной
    # проверки роли, которая разошлась бы с сайтом при первой же правке
    if user is None or not allows(user.role, Permission.sensitive_read) or len(value) != 2:
        await message.answer("Использование: /key PROJECT_KEY (только для администратора)")
        return
    async with session_scope() as session:
        project = await session.scalar(
            select(Project).options(selectinload(Project.keystore)).where(Project.key == value[1].strip())
        )
        if project is None or project.keystore is None:
            await message.answer("Проект или ключ не найдены.")
            return
        keystore = project.keystore
        store_password = crypto.decrypt(keystore.store_password_enc)
        key_password = crypto.decrypt(keystore.key_password_enc)
        text = (f"<b>{project.key}</b>\nФайл: {keystore.file_path}\n"
                f"Alias: <code>{keystore.alias}</code>\n"
                f"Store password: <code>{store_password}</code>\n"
                f"Key password: <code>{key_password}</code>\n\n"
                "⚠️ Это приватный ключ подписи. Не пересылай его другим людям и "
                "не храни в открытом облачном доступе.")
        key_path = keystore.file_path
        key_filename = f"{project.key}.jks"
    await message.answer(text, parse_mode="HTML")
    path = Path(key_path)
    if not path.is_file():
        await message.answer("Файл ключа не найден на сервере.")
        return
    await message.answer_document(FSInputFile(path, filename=key_filename))


@dp.message(Command("start", "login", "code"))
async def send_login_code(message: Message) -> None:
    """Выдать код входа.

    Проверка доступа здесь намеренно не делается: бот выдаёт код кому угодно,
    а решает, пускать ли, сайт — при обмене кода. Иначе правило «кому можно»
    жило бы в двух местах и однажды разошлось бы. Чужой код бесполезен: он
    привязан к telegram_id того, кто его запросил.
    """
    user = message.from_user
    if user is None:
        return

    async with session_scope() as session:
        issued = await auth.issue_code(session, user.id, user.username)
        minutes = int((await auth.load_policy(session)).code_ttl.total_seconds() // 60)

    await message.answer(
        f"Код для входа:\n\n<code>{issued.code}</code>\n\n"
        f"Действует {minutes} минут. Введи его на странице входа.",
        parse_mode="HTML",
    )
    logger.info("Код выдан: telegram_id=%s", user.id)


@dp.message(Command("whoami"))
async def whoami(message: Message) -> None:
    """Свой telegram_id — он нужен, чтобы попасть в whitelist."""
    if message.from_user:
        await message.answer(f"Твой Telegram ID: <code>{message.from_user.id}</code>",
                             parse_mode="HTML")


@dp.message(F.text)
async def fallback(message: Message) -> None:
    await message.answer("Отправь /start, чтобы получить код для входа на сайт.")


async def main() -> None:
    settings = get_settings()
    if not settings.telegram_bot_token:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN не задан в .env — получить токен можно у @BotFather"
        )

    bot = Bot(settings.telegram_bot_token)
    logger.info("Бот запущен")
    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
