"""Вход по одноразовому коду из Telegram и сессии веб-интерфейса.

Схема входа: бот выдаёт код, человек вводит его на сайте в течение пяти
минут. Ровно поэтому, а не через Telegram Login Widget: виджет требует домен,
зарегистрированный в @BotFather, и HTTPS — на localhost войти им нельзя,
а сюда заходят и с локальной машины.

Что защищает эту дверь: за ней лежат пароли ключей подписи. Потеря доступа к
ним означает, что чужой человек может выложить обновление твоего приложения
в Google Play. Отсюда все меры ниже — они не «на всякий случай».
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.settings import get_settings
from packages.db.models import (
    AppSettings,
    LoginAttempt,
    LoginCode,
    TelegramAllowlist,
    User,
    UserRole,
    UserSession,
)

CODE_LENGTH = 6

# Значения по умолчанию из ТЗ §5.3. Действуют, пока в базе нет строки
# настроек: бот выдаёт коды и до первого входа администратора, когда читать
# настройки ещё неоткуда.
CODE_TTL = timedelta(minutes=5)
MAX_ATTEMPTS_PER_CODE = 5
LOCKOUT = timedelta(minutes=15)
SESSION_IDLE = timedelta(minutes=30)
SESSION_TTL = timedelta(hours=12)
REAUTH_VALID = timedelta(minutes=5)

SESSION_COOKIE = "affax_session"


@dataclass(frozen=True)
class Policy:
    """Параметры входа, прочитанные из настроек (§5.3).

    Собраны в один объект, чтобы каждая функция не ходила в базу за пятью
    отдельными числами и чтобы одна попытка входа считалась по одному
    согласованному набору правил.
    """

    code_ttl: timedelta = CODE_TTL
    max_attempts: int = MAX_ATTEMPTS_PER_CODE
    lockout: timedelta = LOCKOUT
    session_idle: timedelta = SESSION_IDLE
    session_ttl: timedelta = SESSION_TTL
    reauth_valid: timedelta = REAUTH_VALID


async def load_policy(session: AsyncSession) -> Policy:
    row = await session.get(AppSettings, 1)
    if row is None:
        return Policy()
    return Policy(
        code_ttl=timedelta(minutes=row.login_code_ttl_minutes),
        max_attempts=row.login_max_attempts,
        lockout=timedelta(minutes=row.login_lockout_minutes),
        session_idle=timedelta(minutes=row.session_idle_minutes),
        session_ttl=timedelta(hours=row.session_max_hours),
        reauth_valid=timedelta(minutes=row.reauth_valid_minutes),
    )


class AuthError(Exception):
    """Показывается пользователю, поэтому текст — на русском и без деталей.

    Детали («код не найден» против «код просрочен») подсказывали бы
    перебирающему, в какую сторону копать.
    """


@dataclass(frozen=True)
class IssuedCode:
    code: str
    expires_at: datetime


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def hash_token(value: str) -> str:
    """Хэш токена сессии. Публичный, потому что искать сессию по токену
    приходится и вне этого модуля — например, при проверке повторного входа."""
    return _hash(value)


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    """SQLite отдаёт datetime без зоны, Postgres — с ней. Сравнивать наивное
    с осведомлённым нельзя, поэтому приводим к UTC на выходе из базы."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


# --- журнал и ограничение попыток ------------------------------------------- #
#
# Счётчик живёт в таблице login_attempt, а не в памяти процесса: та же таблица
# по §5.3 обязана хранить журнал входов с IP и user agent, и считать по ней
# дешевле, чем вести второе, параллельное и расходящееся с журналом состояние.
# Заодно лимит переживает рестарт и действует одинаково во всех воркерах —
# счётчик в памяти сбрасывался перезапуском, то есть обходился.


async def _log_attempt(
    session: AsyncSession,
    *,
    succeeded: bool,
    telegram_id: int | None = None,
    user_id: int | None = None,
    reason: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
    device_fingerprint: str | None = None,
) -> None:
    session.add(
        LoginAttempt(
            succeeded=succeeded,
            telegram_id=telegram_id,
            user_id=user_id,
            failure_reason=reason,
            ip=ip,
            user_agent=(user_agent or "")[:256] or None,
            device_fingerprint=device_fingerprint,
        )
    )
    await session.flush()


async def _is_locked_out(
    session: AsyncSession, policy: Policy, *, ip: str | None, telegram_id: int | None
) -> bool:
    """Блокировка после серии неудач (§5.3: 15 минут после 5 подряд).

    Считаются подряд идущие неудачи, а не все за окно: успешный вход обнуляет
    серию, иначе человек, ошибшийся пять раз за день, оказался бы заблокирован
    после нормального входа между ошибками.
    """
    if not ip and telegram_id is None:
        return False

    conditions = []
    if ip:
        conditions.append(LoginAttempt.ip == ip)
    if telegram_id is not None:
        conditions.append(LoginAttempt.telegram_id == telegram_id)

    since = _now() - policy.lockout
    recent = list(
        await session.scalars(
            select(LoginAttempt)
            .where(or_(*conditions), LoginAttempt.ts >= since)
            .order_by(LoginAttempt.id.desc())
            .limit(policy.max_attempts)
        )
    )
    return len(recent) >= policy.max_attempts and not any(a.succeeded for a in recent)


async def failed_attempts_since_success(session: AsyncSession, ip: str | None) -> int:
    """Сколько неудач подряд с этого IP. Для страницы входа и тестов."""
    if not ip:
        return 0
    rows = list(
        await session.scalars(
            select(LoginAttempt)
            .where(LoginAttempt.ip == ip)
            .order_by(LoginAttempt.id.desc())
            .limit(50)
        )
    )
    count = 0
    for row in rows:
        if row.succeeded:
            break
        count += 1
    return count


# --- выдача кода ------------------------------------------------------------ #


async def issue_code(
    session: AsyncSession, telegram_id: int, username: str | None = None
) -> IssuedCode:
    """Выдать одноразовый код. Вызывается ботом, а не веб-интерфейсом.

    Прошлые невыданные коды этого же человека гасятся: иначе он копил бы
    десяток живых кодов, и перебор становился бы во столько же раз легче.
    """
    for stale in await session.scalars(
        select(LoginCode).where(LoginCode.telegram_id == telegram_id, LoginCode.used_at.is_(None))
    ):
        stale.used_at = _now()

    policy = await load_policy(session)
    code = "".join(secrets.choice("0123456789") for _ in range(CODE_LENGTH))
    expires_at = _now() + policy.code_ttl
    session.add(
        LoginCode(
            telegram_id=telegram_id,
            username=username,
            code_hash=_hash(code),
            expires_at=expires_at,
        )
    )
    await session.flush()
    return IssuedCode(code=code, expires_at=expires_at)


# --- проверка кода ---------------------------------------------------------- #


async def redeem_code(
    session: AsyncSession,
    code: str,
    *,
    ip: str | None = None,
    user_agent: str | None = None,
    device_fingerprint: str | None = None,
) -> User:
    """Обменять код на пользователя. Код после этого мёртв.

    Поиск идёт по хэшу, а не перебором с compare_digest по всем записям:
    хэш детерминирован, индекс по нему есть, и лишнего чтения таблицы нет.

    Каждая попытка — удачная и нет — попадает в журнал входов (§5.3).
    """
    policy = await load_policy(session)

    async def fail(reason: str, message: str, telegram_id: int | None = None) -> AuthError:
        await _log_attempt(
            session,
            succeeded=False,
            telegram_id=telegram_id,
            reason=reason,
            ip=ip,
            user_agent=user_agent,
            device_fingerprint=device_fingerprint,
        )
        return AuthError(message)

    if await _is_locked_out(session, policy, ip=ip, telegram_id=None):
        minutes = int(policy.lockout.total_seconds() // 60)
        # Заблокированная попытка тоже пишется в журнал: без этого не видно,
        # что перебор продолжается, — виден только момент его начала
        raise await fail(
            "locked_out", f"Слишком много попыток. Подожди {minutes} минут."
        )

    entered = code.strip().replace(" ", "")
    if not entered.isdigit() or len(entered) != CODE_LENGTH:
        raise await fail("malformed", "Код состоит из шести цифр")

    row = await session.scalar(
        select(LoginCode)
        .where(LoginCode.code_hash == _hash(entered), LoginCode.used_at.is_(None))
        .order_by(LoginCode.id.desc())
    )

    # Формулировка одна на «не нашёлся» и «просрочен»: разные ответы говорили
    # бы перебирающему, что код угадан и не хватило только скорости
    if row is None or _aware(row.expires_at) < _now():
        raise await fail("invalid_or_expired", "Код неверный или устарел — запроси новый в боте")

    try:
        user = await _resolve_user(session, row.telegram_id, row.username)
    except AuthError as exc:
        raise await fail("not_allowed", str(exc), telegram_id=row.telegram_id) from exc

    row.used_at = _now()
    await session.flush()
    await _log_attempt(
        session,
        succeeded=True,
        telegram_id=row.telegram_id,
        user_id=user.id,
        ip=ip,
        user_agent=user_agent,
        device_fingerprint=device_fingerprint,
    )
    return user


async def is_allowed(session: AsyncSession, telegram_id: int) -> bool:
    """Есть ли Telegram ID в whitelist (§5.3).

    Два источника: таблица `telegram_allowlist`, редактируемая из интерфейса,
    и список из окружения. Окружение оставлено как запасной вход: если из базы
    случайно удалить последнюю активную запись, доступ в систему пропал бы
    навсегда, а править .env можно и без входа в неё.
    """
    row = await session.scalar(
        select(TelegramAllowlist).where(
            TelegramAllowlist.telegram_id == telegram_id,
            TelegramAllowlist.is_active.is_(True),
        )
    )
    if row is not None:
        return True
    return telegram_id in get_settings().telegram_allowed_ids


async def _resolve_user(session: AsyncSession, telegram_id: int, username: str | None) -> User:
    """Найти или завести пользователя.

    Первый вошедший становится владельцем — иначе систему нечем начать
    пользоваться: whitelist пуст, а добавить себя в него некому. Все
    последующие обязаны быть в whitelist: подтверждённый Telegram ID говорит,
    кто человек, но не то, что ему сюда можно.
    """
    user = await session.scalar(select(User).where(User.telegram_id == telegram_id))

    if user is not None:
        if not user.is_active:
            raise AuthError("Доступ отключён")
        if username and user.username != username:
            user.username = username
        return user

    is_first = (await session.scalar(select(User.id).limit(1))) is None

    if not is_first and not await is_allowed(session, telegram_id):
        raise AuthError("Этот Telegram-аккаунт не имеет доступа")

    user = User(
        telegram_id=telegram_id,
        username=username,
        role=UserRole.super_admin if is_first else UserRole.operator,
    )
    session.add(user)
    await session.flush()
    return user


# --- сессии ----------------------------------------------------------------- #


@dataclass(frozen=True)
class OpenedSession:
    token: str
    is_new_device: bool
    """Устройство раньше не встречалось — повод уведомить в Telegram (§5.3)."""


async def open_session(
    session: AsyncSession,
    user: User,
    *,
    ip: str | None = None,
    user_agent: str | None = None,
    device_fingerprint: str | None = None,
) -> OpenedSession:
    """Создать сессию и вернуть токен для cookie. В базе только хэш.

    Срок жизни — жёсткие 12 часов (§5.3), а не скользящее окно: сессия,
    продлевающаяся от активности, у постоянно открытой вкладки не истекает
    никогда, и требование «далее обязательный повторный вход» не выполняется.
    Бездействие обрывает сессию раньше — это проверяет `load_user`.

    `last_reauth_at` ставится сразу: человек только что подтвердил личность
    кодом из Telegram, требовать этого второй раз в ту же минуту бессмысленно.
    """
    policy = await load_policy(session)
    is_new_device = False
    if device_fingerprint:
        seen = await session.scalar(
            select(func.count(LoginAttempt.id)).where(
                LoginAttempt.user_id == user.id,
                LoginAttempt.device_fingerprint == device_fingerprint,
                LoginAttempt.succeeded.is_(True),
            )
        )
        # Текущий вход уже записан в журнал, поэтому «знакомое устройство»
        # начинается со второй записи, а не с первой
        is_new_device = (seen or 0) <= 1

    token = secrets.token_urlsafe(32)
    now = _now()
    session.add(
        UserSession(
            user_id=user.id,
            token_hash=_hash(token),
            expires_at=now + policy.session_ttl,
            last_seen_at=now,
            last_reauth_at=now,
            ip=ip,
            user_agent=(user_agent or "")[:256] or None,
            device_fingerprint=device_fingerprint,
        )
    )
    await session.flush()
    return OpenedSession(token=token, is_new_device=is_new_device)


async def load_user(session: AsyncSession, token: str | None) -> User | None:
    """Пользователь по токену из cookie, либо None."""
    if not token:
        return None

    row = await session.scalar(select(UserSession).where(UserSession.token_hash == _hash(token)))
    if row is None:
        return None

    policy = await load_policy(session)
    now = _now()

    # Два независимых предела: жёсткий срок и бездействие (§5.3). Истёкшая
    # по любому из них сессия удаляется, а не просто отвергается, — иначе
    # таблица растёт мёртвыми строками, по которым продолжает идти поиск
    if _aware(row.expires_at) < now or _aware(row.last_seen_at) + policy.session_idle < now:
        await session.delete(row)
        return None

    user = await session.get(User, row.user_id)
    if user is None or not user.is_active:
        await session.delete(row)
        return None

    row.last_seen_at = now
    return user


async def mark_reauth(session: AsyncSession, token: str | None) -> bool:
    """Отметить успешное повторное подтверждение личности в этой сессии."""
    if not token:
        return False
    row = await session.scalar(select(UserSession).where(UserSession.token_hash == _hash(token)))
    if row is None:
        return False
    row.last_reauth_at = _now()
    await session.flush()
    return True


async def has_fresh_reauth(session: AsyncSession, token: str | None) -> bool:
    """Действует ли ещё повторное подтверждение (§5.3)."""
    if not token:
        return False
    row = await session.scalar(select(UserSession).where(UserSession.token_hash == _hash(token)))
    if row is None or row.last_reauth_at is None:
        return False
    policy = await load_policy(session)
    return _aware(row.last_reauth_at) + policy.reauth_valid >= _now()


async def close_session(session: AsyncSession, token: str | None) -> None:
    if not token:
        return
    row = await session.scalar(select(UserSession).where(UserSession.token_hash == _hash(token)))
    if row is not None:
        await session.delete(row)


async def close_all_sessions(session: AsyncSession, user: User) -> int:
    """Выход на всех устройствах. Возвращает число закрытых сессий."""
    rows = list(await session.scalars(select(UserSession).where(UserSession.user_id == user.id)))
    for row in rows:
        await session.delete(row)
    return len(rows)


def cookie_kwargs(ttl: timedelta = SESSION_TTL) -> dict[str, object]:
    """Параметры cookie сессии.

    secure только в проде: с ним cookie не поставится по http, а локально
    сайт открывается именно по http, и вход просто не сработал бы.

    SameSite=Strict по §5.3. Отличие от прежнего lax практическое: по внешней
    ссылке на любую страницу системы человек попадёт на форму входа, даже
    будучи залогиненным, — первый переход идёт без cookie. Для внутренней
    админки это приемлемая цена за то, что cookie не уходит вообще ни в
    одном межсайтовом запросе.
    """
    return {
        "httponly": True,
        "samesite": "strict",
        "secure": get_settings().is_prod,
        "max_age": int(ttl.total_seconds()),
        "path": "/",
    }


def verify_telegram_hash(data: dict[str, str], bot_token: str) -> bool:
    """Проверка подписи Telegram Login Widget.

    Виджет мы не используем (ему нужен домен и HTTPS), но проверка оставлена:
    если позже появится домен, добавить второй способ входа будет нечем, кроме
    неё. compare_digest — не ради педантизма: обычное сравнение строк выходит
    на первом же несовпавшем байте, и по времени ответа подпись подбирается.
    """
    received = data.get("hash", "")
    payload = "\n".join(f"{k}={v}" for k, v in sorted(data.items()) if k != "hash")
    secret = hashlib.sha256(bot_token.encode()).digest()
    expected = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received)
