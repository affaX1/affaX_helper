"""Машина состояний Publishing Case (ТЗ §17.4).

Четырнадцать статусов. В отличие от §12.5, диаграммы переходов ТЗ не даёт —
только список. Граф ниже выведен из смысла процесса и из порядка, в котором
статусы перечислены: подготовка → загрузка → отправка → ответ → жизнь после
публикации.

Ключевое ограничение то же, что и у аккаунтов: статус меняется командой, а не
записью в поле. `submitted` без пройденного checklist §17.5 означал бы, что
проверка ничего не значит.
"""

from __future__ import annotations

import enum

from packages.db.models import PublishingStatus as P


class Stage(str, enum.Enum):
    """Крупные фазы — для интерфейса и аналитики §21.3."""

    preparation = "preparation"
    review = "review"
    live = "live"
    closed = "closed"


PUBLISHING_TRANSITIONS: dict[P, set[P]] = {
    # Подготовка: между черновиком и готовностью можно ходить свободно —
    # это работа над материалами, а не утверждения о её результате
    P.draft: {P.assets_pending, P.declarations_pending, P.compliance_check, P.removed},
    P.assets_pending: {P.declarations_pending, P.compliance_check, P.draft, P.removed},
    P.declarations_pending: {P.compliance_check, P.assets_pending, P.draft, P.removed},
    P.compliance_check: {P.ready, P.assets_pending, P.declarations_pending, P.removed},
    # Готово → загрузка → отправка: обратный ход из ready разрешён, из
    # uploading уже нет — файл поехал
    P.ready: {P.uploading, P.compliance_check, P.removed},
    P.uploading: {P.submitted, P.ready},
    P.submitted: {P.in_review, P.rejected, P.approved},
    P.in_review: {P.approved, P.rejected, P.changes_requested},
    # Ответ Google
    P.changes_requested: {P.draft, P.ready, P.removed},
    P.rejected: {P.draft, P.removed},
    P.approved: {P.published, P.halted},
    # Жизнь после публикации
    P.published: {P.halted, P.removed},
    P.halted: {P.published, P.removed},
    P.removed: set(),
}

TERMINAL_STATUSES = frozenset({P.removed})

STAGES: dict[P, Stage] = {
    P.draft: Stage.preparation,
    P.assets_pending: Stage.preparation,
    P.declarations_pending: Stage.preparation,
    P.compliance_check: Stage.preparation,
    P.ready: Stage.preparation,
    P.uploading: Stage.review,
    P.submitted: Stage.review,
    P.in_review: Stage.review,
    P.changes_requested: Stage.review,
    P.rejected: Stage.closed,
    P.approved: Stage.live,
    P.published: Stage.live,
    P.halted: Stage.live,
    P.removed: Stage.closed,
}

REQUIRES_CHECKLIST = frozenset({P.ready, P.uploading, P.submitted})
"""Статусы, в которые нельзя войти без пройденного checklist §17.5.
Проверка выполняется сервисом: машина состояний знает про порядок, но не
про содержимое проверок."""


class PublishingTransitionNotAllowed(Exception):
    def __init__(self, current: P, target: P) -> None:
        self.current = current
        self.target = target
        self.code = "PUBLISHING_TRANSITION_NOT_ALLOWED"
        allowed = ", ".join(sorted(s.value for s in PUBLISHING_TRANSITIONS[current])) or "—"
        super().__init__(
            f"Переход {current.value} → {target.value} не разрешён. "
            f"Из текущего статуса доступны: {allowed}"
        )


def allowed_targets(current: P) -> set[P]:
    return set(PUBLISHING_TRANSITIONS[current])


def is_terminal(status: P) -> bool:
    return status in TERMINAL_STATUSES


def stage_of(status: P) -> Stage:
    return STAGES[status]


def require_transition(current: P, target: P) -> None:
    if target not in PUBLISHING_TRANSITIONS[current]:
        raise PublishingTransitionNotAllowed(current, target)
