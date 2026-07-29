"""Выдать код входа из консоли.

Нужен в двух случаях: пока бот не настроен, и когда бот недоступен, а войти
надо. Работает с той же таблицей и тем же сроком жизни, что и бот, — то есть
проверяет ровно тот путь, которым будут пользоваться.

    python -m scripts.issue_code 123456789
    python -m scripts.issue_code 123456789 --username affaX1

Свой telegram_id можно узнать у @userinfobot.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from apps.api import auth
from packages.db.session import dispose_engine, session_scope


async def main() -> int:
    parser = argparse.ArgumentParser(description="Выдать одноразовый код входа")
    parser.add_argument("telegram_id", type=int, help="Telegram ID пользователя")
    parser.add_argument("--username", default=None, help="Имя без @, только для отображения")
    args = parser.parse_args()

    async with session_scope() as session:
        issued = await auth.issue_code(session, args.telegram_id, args.username)

    await dispose_engine()

    minutes = int(auth.CODE_TTL.total_seconds() // 60)
    print(f"\n  Код: {issued.code}")
    print(f"  Действует {minutes} минут, до {issued.expires_at:%H:%M:%S} UTC\n")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
