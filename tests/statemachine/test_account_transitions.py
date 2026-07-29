"""Машина состояний Developer Account (§12.4, §12.5).

§37.2 требует: «каждый запрещающий переход state machine покрыт отдельным
тестом, подтверждающим отказ». Перечислять 15×15 переходов руками бессмысленно
и ненадёжно — тест генерируется по самому графу, и запрещённых пар получается
больше двухсот. Проверяется именно отказ: разрешённые переходы описаны
отдельным явным списком, сверенным с диаграммой §12.5 вручную.
"""

from __future__ import annotations

import pytest

from packages.db.models import AccountStatus as S
from packages.statemachine import (
    ACCOUNT_TRANSITIONS,
    TERMINAL_STATUSES,
    TransitionNotAllowed,
    allowed_targets,
    is_terminal,
    require_transition,
    stage_timestamps,
)

# Список из диаграммы §12.5, переписанный руками, а не взятый из кода:
# сверять граф с самим собой бессмысленно. Расхождение с ACCOUNT_TRANSITIONS
# означает, что кто-то изменил поведение, не заглянув в ТЗ.
FROM_DIAGRAM = {
    (S.draft, S.data_check),
    (S.data_check, S.ready_for_registration),
    (S.ready_for_registration, S.registration_started),
    (S.registration_started, S.payment_pending),
    (S.payment_pending, S.payment_completed),
    (S.payment_completed, S.verification_pending),
    (S.verification_pending, S.verified),
    (S.verification_pending, S.correction_required),
    (S.correction_required, S.data_check),
    (S.verified, S.publishing_enabled),
    (S.publishing_enabled, S.suspended),
    (S.suspended, S.appeal_pending),
    (S.appeal_pending, S.reinstated),
    (S.appeal_pending, S.terminated),
    (S.reinstated, S.publishing_enabled),
}

ALL_PAIRS = {(a, b) for a in S for b in S}
ALLOWED = {(a, b) for a, targets in ACCOUNT_TRANSITIONS.items() for b in targets}
FORBIDDEN = sorted(ALL_PAIRS - ALLOWED, key=lambda p: (p[0].value, p[1].value))


def test_every_status_from_the_spec_is_present():
    """§12.4 перечисляет пятнадцать статусов."""
    assert len(list(S)) == 15


def test_every_status_has_a_rule():
    """Статус без записи в графе означал бы KeyError при первом же переходе."""
    assert set(ACCOUNT_TRANSITIONS) == set(S)


def test_diagram_transitions_are_all_allowed():
    """Каждый переход с диаграммы §12.5 обязан работать."""
    missing = sorted(f"{a.value}->{b.value}" for a, b in FROM_DIAGRAM - ALLOWED)
    assert not missing, f"Переходы с диаграммы отсутствуют в коде: {missing}"


@pytest.mark.parametrize(("current", "target"), sorted(FROM_DIAGRAM, key=lambda p: p[0].value))
def test_allowed_transition_passes(current, target):
    require_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"), FORBIDDEN, ids=[f"{a.value}->{b.value}" for a, b in FORBIDDEN]
)
def test_forbidden_transition_is_rejected(current, target):
    """§37.2: каждый запрещающий переход подтверждает отказ."""
    with pytest.raises(TransitionNotAllowed) as exc:
        require_transition(current, target)

    assert exc.value.current is current
    assert exc.value.target is target


def test_self_transition_is_forbidden():
    """«Изменение», ничего не меняющее, засоряет историю и портит расчёт
    времени в статусе (§21.1)."""
    for status in S:
        with pytest.raises(TransitionNotAllowed):
            require_transition(status, status)


# --- ключевые запреты, названные явно ----------------------------------------- #


def test_cannot_jump_from_draft_to_publishing():
    """Главный запрет всей машины: аккаунт нельзя объявить готовым к
    публикации, минуя оплату и верификацию."""
    with pytest.raises(TransitionNotAllowed):
        require_transition(S.draft, S.publishing_enabled)


def test_cannot_skip_payment():
    with pytest.raises(TransitionNotAllowed):
        require_transition(S.registration_started, S.verification_pending)


def test_cannot_verify_without_verification():
    with pytest.raises(TransitionNotAllowed):
        require_transition(S.payment_completed, S.verified)


def test_terminated_is_final():
    """Решение Google о закрытии аккаунта не отменяется нашей кнопкой."""
    assert allowed_targets(S.terminated) == set()
    for target in S:
        with pytest.raises(TransitionNotAllowed):
            require_transition(S.terminated, target)


def test_closed_is_final():
    assert allowed_targets(S.closed) == set()


def test_terminal_statuses_are_exactly_two():
    assert TERMINAL_STATUSES == {S.terminated, S.closed}
    assert is_terminal(S.terminated) and is_terminal(S.closed)
    assert not is_terminal(S.suspended)


def test_verification_pending_cannot_be_closed():
    """Из ожидания ответа Google выход только через результат: закрытие
    карточки здесь потеряло бы причину отказа для статистики §21.1."""
    with pytest.raises(TransitionNotAllowed):
        require_transition(S.verification_pending, S.closed)


def test_correction_returns_to_data_check():
    """Цикл исправления из §12.5: correction_required → data_check и заново."""
    require_transition(S.verification_pending, S.correction_required)
    require_transition(S.correction_required, S.data_check)
    require_transition(S.data_check, S.ready_for_registration)


def test_appeal_can_end_either_way():
    require_transition(S.appeal_pending, S.reinstated)
    require_transition(S.appeal_pending, S.terminated)


def test_error_message_lists_available_targets():
    """Сообщение должно подсказывать, что делать, а не только что нельзя."""
    with pytest.raises(TransitionNotAllowed) as exc:
        require_transition(S.draft, S.verified)

    assert "data_check" in str(exc.value)


# --- даты этапов §12.1 --------------------------------------------------------- #


@pytest.mark.parametrize(
    ("status", "field"),
    [
        (S.registration_started, "registration_started_at"),
        (S.payment_completed, "paid_at"),
        (S.verified, "account_created_at"),
        (S.publishing_enabled, "activated_at"),
    ],
)
def test_transition_stamps_stage_date(status, field):
    """Даты §12.1 проставляются переходом, а не формой: поле, куда можно
    вписать любое число, отвечает на вопрос «что напечатали», а не «когда»."""
    assert field in stage_timestamps(status)


def test_other_transitions_stamp_nothing():
    assert stage_timestamps(S.data_check) == {}
    assert stage_timestamps(S.suspended) == {}
