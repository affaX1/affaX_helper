"""Журнал действий §18.1 и §28.2.

Главное требование, которое здесь проверяется: секреты не попадают в события.
Журнал читают чаще, чем базу, и он же выгружается наружу при экспорте — пароль
подписи, случайно попавший в `new_values`, утечёт первым.
"""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from packages import audit
from packages.db.models import AuditEvent, Base


@pytest_asyncio.fixture
async def session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/audit.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        yield db
    await engine.dispose()


async def _record(session, **kwargs) -> AuditEvent:
    await audit.record(session, "test.event", **kwargs)
    await session.flush()
    return await session.scalar(select(AuditEvent).order_by(AuditEvent.id.desc()))


async def test_event_keeps_actor_and_correlation(session):
    actor = audit.ActorContext(
        user_id=7, ip="10.0.0.1", user_agent="Firefox", correlation_id="abc-123"
    )
    event = await _record(session, actor=actor, entity_type="company", entity_id=42)

    assert (event.actor_id, event.entity_type, event.entity_id) == (7, "company", 42)
    assert event.correlation_id == "abc-123"
    assert event.ip == "10.0.0.1"


async def test_passwords_never_reach_the_journal(session):
    event = await _record(
        session,
        new_values={"alias": "upload", "store_password": "hunter2", "key_password": "hunter2"},
    )

    assert event.new_values["alias"] == "upload"
    assert "hunter2" not in str(event.new_values)


async def test_masking_matches_by_substring(session):
    """Поле называется не ровно `password`, а `keystore_store_password` —
    точное совпадение имени пропустило бы его."""
    event = await _record(
        session,
        new_values={
            "keystore_store_password": "secret",
            "user_api_key": "sk-1",
            "totp_seed": "JBSWY3DP",
            "card_number": "4111111111111111",
        },
    )

    assert "secret" not in str(event.new_values)
    assert "sk-1" not in str(event.new_values)
    assert "JBSWY3DP" not in str(event.new_values)
    assert "4111111111111111" not in str(event.new_values)


async def test_masking_goes_into_nested_structures(session):
    event = await _record(
        session, new_values={"keystore": {"alias": "upload", "password": "hunter2"}}
    )

    assert event.new_values["keystore"]["password"] == audit.recorder.MASK
    assert event.new_values["keystore"]["alias"] == "upload"


async def test_bytes_are_never_stored(session):
    """Зашифрованный пароль — тоже пароль: в журнале он бесполезен, а утечь
    вместе с мастер-ключом может."""
    event = await _record(session, new_values={"blob": b"\x00\x01"})

    assert event.new_values["blob"] == audit.recorder.MASK


async def test_long_values_are_truncated(session):
    event = await _record(session, new_values={"description": "x" * 5000})

    assert len(event.new_values["description"]) <= audit.recorder.MAX_VALUE_LENGTH + 1


async def test_diff_keeps_only_changed_fields():
    before = {"legal_name": "ООО Ромашка", "country": "RU", "status": "draft"}
    after = {"legal_name": "ООО Ромашка", "country": "RU", "status": "active"}

    old, new = audit.diff(before, after)

    assert old == {"status": "draft"}
    assert new == {"status": "active"}


async def test_record_does_not_commit(session):
    """Событие обязано попасть в ту же транзакцию, что и само изменение:
    иначе возможна запись «статус изменён» при откатившемся изменении."""
    await audit.record(session, "test.event")
    await session.rollback()

    assert await session.scalar(select(AuditEvent)) is None
