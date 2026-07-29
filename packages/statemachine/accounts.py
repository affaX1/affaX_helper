"""Машина состояний Developer Account (ТЗ §12.4, §12.5).

Граф переходов взят из диаграммы §12.5 буквально. Смысл ограничений не
формальный: статус — это утверждение о проделанной работе. Переход
`draft → publishing_enabled` одним PATCH означал бы, что аккаунт объявлен
верифицированным, хотя верификацию никто не проходил, — и вся аналитика §21
превратилась бы в набор чисел, не связанных с реальностью.

Поэтому переходы выполняются серверными командами (§12.5), а произвольная
запись в поле статуса не предусмотрена нигде выше этого модуля.
"""

from __future__ import annotations

from datetime import UTC, datetime

from packages.db.models import AccountStatus as S

ACCOUNT_TRANSITIONS: dict[S, set[S]] = {
    S.draft: {S.data_check, S.closed},
    S.data_check: {S.ready_for_registration, S.closed},
    S.ready_for_registration: {S.registration_started, S.data_check, S.closed},
    S.registration_started: {S.payment_pending, S.closed},
    S.payment_pending: {S.payment_completed, S.closed},
    S.payment_completed: {S.verification_pending, S.closed},
    S.verification_pending: {S.verified, S.correction_required},
    S.correction_required: {S.data_check, S.closed},
    S.verified: {S.publishing_enabled, S.suspended},
    S.publishing_enabled: {S.suspended, S.closed},
    S.suspended: {S.appeal_pending, S.terminated, S.closed},
    S.appeal_pending: {S.reinstated, S.terminated},
    S.reinstated: {S.publishing_enabled, S.suspended},
    S.terminated: set(),
    S.closed: set(),
}
"""Разрешённые переходы.

Отступления от диаграммы §12.5 и их основания:

* `closed` в диаграмме не показан, но перечислен в §12.4 как статус. Он
  добавлен как административное закрытие из любого незавершённого состояния:
  от аккаунта отказались, регистрация брошена, компания расторгла договор.
  Из `verification_pending` закрытие не разрешено — там ждут ответа Google, и
  ответ надо дождаться и записать, иначе теряется статистика причин отказов
  (§21.1);
* `ready_for_registration → data_check` и `suspended → terminated` добавлены
  как очевидные обратные шаги: данные могут оказаться неполными уже после
  подготовки, а Google закрывает аккаунт и без апелляции.
"""

TERMINAL_STATUSES = frozenset({S.terminated, S.closed})
"""Из них выхода нет. `terminated` — решение Google, `closed` — наше
собственное; переоткрытие означало бы новый аккаунт и новую карточку."""

_STAGE_FIELDS: dict[S, str] = {
    S.registration_started: "registration_started_at",
    S.payment_completed: "paid_at",
    S.verified: "account_created_at",
    S.publishing_enabled: "activated_at",
}
"""Какой переход какую дату §12.1 проставляет.

Даты заполняются переходом, а не формой: поле, куда можно вписать любое
число, не отвечает на вопрос «когда это произошло» — оно отвечает на вопрос
«что кто-то напечатал».
"""


class TransitionNotAllowed(Exception):
    """Переход запрещён графом §12.5."""

    def __init__(self, current: S, target: S) -> None:
        self.current = current
        self.target = target
        self.code = "ACCOUNT_TRANSITION_NOT_ALLOWED"
        allowed = ", ".join(sorted(s.value for s in ACCOUNT_TRANSITIONS[current])) or "—"
        super().__init__(
            f"Переход {current.value} → {target.value} не разрешён. "
            f"Из текущего статуса доступны: {allowed}"
        )


def allowed_targets(current: S) -> set[S]:
    """Куда можно перейти. Используется интерфейсом, чтобы не показывать
    заведомо недоступные команды."""
    return set(ACCOUNT_TRANSITIONS[current])


def is_terminal(status: S) -> bool:
    return status in TERMINAL_STATUSES


def require_transition(current: S, target: S) -> None:
    """Проверить переход. Ничего не возвращает — либо проходит, либо бросает.

    Переход в тот же статус тоже запрещён: «изменение», ничего не меняющее,
    засоряет историю и портит расчёт времени в статусе (§21.1).
    """
    if target not in ACCOUNT_TRANSITIONS[current]:
        raise TransitionNotAllowed(current, target)


def stage_timestamps(target: S, *, now: datetime | None = None) -> dict[str, datetime]:
    """Даты этапа, которые проставляет переход в `target` (§12.1)."""
    field = _STAGE_FIELDS.get(target)
    if field is None:
        return {}
    return {field: now or datetime.now(UTC)}
