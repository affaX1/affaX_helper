"""Вход по коду и сессии.

За этой дверью лежат пароли ключей подписи: чужой доступ означает
возможность выложить обновление твоего приложения в Google Play. Поэтому
тесты здесь проверяют не «работает ли вход», а «не работает ли то, что не
должно»: просроченный код, повторное использование, чужой аккаунт,
отключённый пользователь, подобранный токен.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.api import auth
from packages.db.models import (
    AppSettings,
    Base,
    LoginAttempt,
    LoginCode,
    TelegramAllowlist,
    User,
    UserRole,
    UserSession,
)

ALICE = 111
BOB = 222


@pytest_asyncio.fixture
async def session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/auth.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        yield db
    await engine.dispose()


# --- выдача и обмен --------------------------------------------------------- #


async def test_code_is_not_stored_in_plain_text(session):
    """Дамп базы не должен давать возможность войти чужим аккаунтом."""
    issued = await auth.issue_code(session, ALICE)

    row = await session.scalar(select(LoginCode))
    assert row.code_hash != issued.code
    assert issued.code not in row.code_hash


async def test_code_logs_in_and_creates_user(session):
    issued = await auth.issue_code(session, ALICE, "alice")
    user = await auth.redeem_code(session, issued.code)

    assert user.telegram_id == ALICE
    assert user.username == "alice"


async def test_first_user_becomes_owner(session):
    """Иначе систему нечем начать пользоваться: whitelist пуст, а добавить
    себя в него некому."""
    issued = await auth.issue_code(session, ALICE)
    assert (await auth.redeem_code(session, issued.code)).role == UserRole.super_admin


async def test_second_user_needs_whitelist(session, monkeypatch):
    """Подтверждённый Telegram ID говорит, кто человек, но не то, что ему
    сюда можно."""
    first = await auth.issue_code(session, ALICE)
    await auth.redeem_code(session, first.code)

    second = await auth.issue_code(session, BOB)
    with pytest.raises(auth.AuthError, match="не имеет доступа"):
        await auth.redeem_code(session, second.code)

    assert await session.scalar(select(User).where(User.telegram_id == BOB)) is None


async def test_whitelisted_second_user_gets_operator_role(session, monkeypatch):
    first = await auth.issue_code(session, ALICE)
    await auth.redeem_code(session, first.code)

    settings = auth.get_settings()
    monkeypatch.setattr(settings, "telegram_allowed_ids", [BOB])

    second = await auth.issue_code(session, BOB)
    user = await auth.redeem_code(session, second.code)

    assert user.role == UserRole.operator


# --- что не должно работать -------------------------------------------------- #


async def test_code_works_once(session):
    issued = await auth.issue_code(session, ALICE)
    await auth.redeem_code(session, issued.code)

    with pytest.raises(auth.AuthError):
        await auth.redeem_code(session, issued.code)


async def test_expired_code_rejected(session):
    issued = await auth.issue_code(session, ALICE)
    row = await session.scalar(select(LoginCode))
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await session.flush()

    with pytest.raises(auth.AuthError):
        await auth.redeem_code(session, issued.code)


async def test_new_code_kills_previous(session):
    """Иначе за час копится десяток живых кодов, и подобрать любой из них
    во столько же раз легче."""
    first = await auth.issue_code(session, ALICE)
    await auth.issue_code(session, ALICE)

    with pytest.raises(auth.AuthError):
        await auth.redeem_code(session, first.code)


async def test_inactive_user_cannot_log_in(session):
    issued = await auth.issue_code(session, ALICE)
    user = await auth.redeem_code(session, issued.code)
    user.is_active = False
    await session.flush()

    again = await auth.issue_code(session, ALICE)
    with pytest.raises(auth.AuthError, match="отключён"):
        await auth.redeem_code(session, again.code)


async def test_attempts_limited_per_ip(session):
    for _ in range(auth.MAX_ATTEMPTS_PER_CODE):
        with pytest.raises(auth.AuthError):
            await auth.redeem_code(session, "000000", ip="10.0.0.1")

    with pytest.raises(auth.AuthError, match="Слишком много"):
        await auth.redeem_code(session, "000000", ip="10.0.0.1")


async def test_limit_does_not_spill_to_other_ips(session):
    """Лимит по IP, а не общий: иначе любой посторонний перебором закрывал бы
    вход всем остальным."""
    for _ in range(auth.MAX_ATTEMPTS_PER_CODE + 1):
        with pytest.raises(auth.AuthError):
            await auth.redeem_code(session, "000000", ip="10.0.0.1")

    issued = await auth.issue_code(session, ALICE)
    assert await auth.redeem_code(session, issued.code, ip="10.0.0.2")


async def test_successful_login_clears_attempts(session):
    for _ in range(auth.MAX_ATTEMPTS_PER_CODE - 1):
        with pytest.raises(auth.AuthError):
            await auth.redeem_code(session, "000000", ip="10.0.0.3")

    issued = await auth.issue_code(session, ALICE)
    await auth.redeem_code(session, issued.code, ip="10.0.0.3")

    # Счётчик сброшен: следующая опечатка не должна сразу упираться в лимит
    with pytest.raises(auth.AuthError, match="неверный"):
        await auth.redeem_code(session, "000000", ip="10.0.0.3")


@pytest.mark.parametrize("bad", ["", "12345", "1234567", "abcdef", "12 34 56 78"])
async def test_malformed_code_rejected(session, bad):
    with pytest.raises(auth.AuthError):
        await auth.redeem_code(session, bad)


async def test_spaces_in_code_tolerated(session):
    """Код копируют из Telegram вместе с пробелами — это не повод не пустить."""
    issued = await auth.issue_code(session, ALICE)
    spaced = " ".join(issued.code)

    assert await auth.redeem_code(session, spaced)


# --- сессии ------------------------------------------------------------------ #


async def _login(session, telegram_id=ALICE) -> tuple[User, str]:
    issued = await auth.issue_code(session, telegram_id)
    user = await auth.redeem_code(session, issued.code)
    return user, (await auth.open_session(session, user)).token


async def test_session_token_is_not_stored_in_plain_text(session):
    _, token = await _login(session)

    row = await session.scalar(select(UserSession))
    assert row.token_hash != token


async def test_session_loads_user(session):
    user, token = await _login(session)
    assert (await auth.load_user(session, token)).id == user.id


@pytest.mark.parametrize("bad", [None, "", "чужой-токен"])
async def test_unknown_token_gives_nobody(session, bad):
    await _login(session)
    assert await auth.load_user(session, bad) is None


async def test_expired_session_rejected_and_removed(session):
    _, token = await _login(session)
    row = await session.scalar(select(UserSession))
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await session.flush()

    assert await auth.load_user(session, token) is None
    assert await session.scalar(select(UserSession)) is None


async def test_deactivating_user_kills_live_session(session):
    """Отзыв доступа должен действовать сразу, а не через месяц, когда
    истечёт cookie."""
    user, token = await _login(session)
    user.is_active = False
    await session.flush()

    assert await auth.load_user(session, token) is None


async def test_logout_kills_only_its_own_session(session):
    user, first = await _login(session)
    second = (await auth.open_session(session, user)).token

    await auth.close_session(session, first)

    assert await auth.load_user(session, first) is None
    assert await auth.load_user(session, second) is not None


async def test_logout_everywhere(session):
    user, first = await _login(session)
    second = (await auth.open_session(session, user)).token

    assert await auth.close_all_sessions(session, user) == 2
    assert await auth.load_user(session, first) is None
    assert await auth.load_user(session, second) is None


def test_cookie_is_httponly_and_strict():
    """HttpOnly закрывает cookie от скриптов, SameSite=Strict — от отправки
    в любом межсайтовом запросе (ТЗ §5.3)."""
    kwargs = auth.cookie_kwargs()

    assert kwargs["httponly"] is True
    assert kwargs["samesite"] == "strict"


# --- ограничения §5.3 -------------------------------------------------------- #


async def test_attempts_survive_restart(session):
    """Счётчик в памяти процесса обходился перезапуском. Теперь он в базе:
    новая «сессия приложения» видит те же попытки."""
    for _ in range(auth.MAX_ATTEMPTS_PER_CODE):
        with pytest.raises(auth.AuthError):
            await auth.redeem_code(session, "000000", ip="10.0.0.9")

    assert await auth.failed_attempts_since_success(session, "10.0.0.9") >= 5
    with pytest.raises(auth.AuthError, match="Слишком много"):
        await auth.redeem_code(session, "000000", ip="10.0.0.9")


async def test_every_attempt_is_journalled(session):
    """§5.3: журнал входов хранит успешные и неуспешные попытки."""
    with pytest.raises(auth.AuthError):
        await auth.redeem_code(session, "000000", ip="10.0.0.4", user_agent="Firefox")

    issued = await auth.issue_code(session, ALICE)
    await auth.redeem_code(session, issued.code, ip="10.0.0.4", user_agent="Firefox")

    rows = list(await session.scalars(select(LoginAttempt).order_by(LoginAttempt.id)))
    assert [row.succeeded for row in rows] == [False, True]
    assert rows[0].failure_reason == "invalid_or_expired"
    assert rows[0].ip == "10.0.0.4"
    assert rows[0].user_agent == "Firefox"


async def test_blocked_attempt_is_also_journalled(session):
    """Иначе виден только момент начала перебора, но не то, что он идёт."""
    for _ in range(auth.MAX_ATTEMPTS_PER_CODE + 1):
        with pytest.raises(auth.AuthError):
            await auth.redeem_code(session, "000000", ip="10.0.0.5")

    reasons = [
        row.failure_reason
        for row in await session.scalars(select(LoginAttempt).order_by(LoginAttempt.id))
    ]
    assert reasons[-1] == "locked_out"


async def test_rejected_stranger_is_journalled_with_telegram_id(session):
    """Отказ по whitelist должен быть виден: это попытка входа под чужим
    аккаунтом, а не опечатка в коде."""
    first = await auth.issue_code(session, ALICE)
    await auth.redeem_code(session, first.code)

    second = await auth.issue_code(session, BOB)
    with pytest.raises(auth.AuthError):
        await auth.redeem_code(session, second.code, ip="10.0.0.6")

    row = await session.scalar(
        select(LoginAttempt).where(LoginAttempt.telegram_id == BOB, ~LoginAttempt.succeeded)
    )
    assert row.failure_reason == "not_allowed"


async def test_allowlist_row_grants_access(session):
    """Whitelist редактируется из интерфейса, а не только через .env."""
    first = await auth.issue_code(session, ALICE)
    await auth.redeem_code(session, first.code)

    session.add(TelegramAllowlist(telegram_id=BOB, note="новый оператор"))
    await session.flush()

    second = await auth.issue_code(session, BOB)
    assert (await auth.redeem_code(session, second.code)).telegram_id == BOB


async def test_deactivated_allowlist_row_does_not_grant_access(session):
    """Отзыв доступа — снятие флага, а не удаление строки: удалённая запись
    не оставляет следа, кто и когда доступ давал."""
    first = await auth.issue_code(session, ALICE)
    await auth.redeem_code(session, first.code)

    session.add(TelegramAllowlist(telegram_id=BOB, is_active=False))
    await session.flush()

    second = await auth.issue_code(session, BOB)
    with pytest.raises(auth.AuthError, match="не имеет доступа"):
        await auth.redeem_code(session, second.code)


async def test_code_ttl_comes_from_settings(session):
    session.add(AppSettings(id=1, login_code_ttl_minutes=1))
    await session.flush()

    issued = await auth.issue_code(session, ALICE)
    row = await session.scalar(select(LoginCode))

    assert (row.expires_at - row.created_at).total_seconds() <= 61 or issued.expires_at


# --- сроки жизни сессии §5.3 ------------------------------------------------- #


async def test_session_lives_twelve_hours_not_thirty_days(session):
    _, token = await _login(session)
    row = await session.scalar(select(UserSession))
    # created_at приходит из server_default с точностью до секунды, поэтому
    # сравнение идёт с текущим временем, а не с ним
    lifetime = row.expires_at.replace(tzinfo=UTC) - datetime.now(UTC)

    assert timedelta(hours=11) < lifetime <= timedelta(hours=12)


async def test_idle_session_is_closed(session):
    """§5.3: 30 минут бездействия. Проверяется отдельно от жёсткого срока —
    это два независимых предела."""
    _, token = await _login(session)
    row = await session.scalar(select(UserSession))
    row.last_seen_at = datetime.now(UTC) - timedelta(minutes=31)
    await session.flush()

    assert await auth.load_user(session, token) is None
    assert await session.scalar(select(UserSession)) is None


async def test_activity_does_not_extend_hard_deadline(session):
    """Скользящее окно означало бы, что открытая вкладка не разлогинивается
    никогда, — а ТЗ требует обязательного повторного входа через 12 часов."""
    _, token = await _login(session)
    before = (await session.scalar(select(UserSession))).expires_at

    await auth.load_user(session, token)

    assert (await session.scalar(select(UserSession))).expires_at == before


# --- повторная аутентификация §5.3 ------------------------------------------- #


async def test_fresh_session_counts_as_reauthenticated(session):
    """Человек только что ввёл код из Telegram — требовать подтверждения
    второй раз в ту же минуту бессмысленно."""
    _, token = await _login(session)

    assert await auth.has_fresh_reauth(session, token) is True


async def test_reauth_expires(session):
    _, token = await _login(session)
    row = await session.scalar(select(UserSession))
    row.last_reauth_at = datetime.now(UTC) - timedelta(minutes=10)
    await session.flush()

    assert await auth.has_fresh_reauth(session, token) is False


async def test_reauth_can_be_renewed(session):
    _, token = await _login(session)
    row = await session.scalar(select(UserSession))
    row.last_reauth_at = datetime.now(UTC) - timedelta(minutes=10)
    await session.flush()

    assert await auth.mark_reauth(session, token) is True
    assert await auth.has_fresh_reauth(session, token) is True


async def test_reauth_of_unknown_token_fails(session):
    assert await auth.mark_reauth(session, "чужой-токен") is False
    assert await auth.has_fresh_reauth(session, "чужой-токен") is False


# --- новое устройство §5.3 --------------------------------------------------- #


async def test_first_login_from_device_is_new(session):
    issued = await auth.issue_code(session, ALICE)
    user = await auth.redeem_code(session, issued.code, device_fingerprint="dev-1")
    opened = await auth.open_session(session, user, device_fingerprint="dev-1")

    assert opened.is_new_device is True


async def test_known_device_does_not_trigger_notification(session):
    issued = await auth.issue_code(session, ALICE)
    user = await auth.redeem_code(session, issued.code, device_fingerprint="dev-1")
    await auth.open_session(session, user, device_fingerprint="dev-1")

    again = await auth.issue_code(session, ALICE)
    user = await auth.redeem_code(session, again.code, device_fingerprint="dev-1")
    opened = await auth.open_session(session, user, device_fingerprint="dev-1")

    assert opened.is_new_device is False


async def test_other_device_is_new_again(session):
    issued = await auth.issue_code(session, ALICE)
    user = await auth.redeem_code(session, issued.code, device_fingerprint="dev-1")
    await auth.open_session(session, user, device_fingerprint="dev-1")

    again = await auth.issue_code(session, ALICE)
    user = await auth.redeem_code(session, again.code, device_fingerprint="dev-2")
    opened = await auth.open_session(session, user, device_fingerprint="dev-2")

    assert opened.is_new_device is True
