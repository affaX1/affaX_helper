"""Машины состояний предметной области."""

from packages.statemachine.accounts import (
    ACCOUNT_TRANSITIONS,
    TERMINAL_STATUSES,
    TransitionNotAllowed,
    allowed_targets,
    is_terminal,
    require_transition,
    stage_timestamps,
)
from packages.statemachine.publishing import (
    PUBLISHING_TRANSITIONS,
    REQUIRES_CHECKLIST,
    PublishingTransitionNotAllowed,
    Stage,
    stage_of,
)
from packages.statemachine.publishing import allowed_targets as publishing_targets
from packages.statemachine.publishing import require_transition as require_publishing_transition

__all__ = [
    "ACCOUNT_TRANSITIONS",
    "PUBLISHING_TRANSITIONS",
    "REQUIRES_CHECKLIST",
    "TERMINAL_STATUSES",
    "PublishingTransitionNotAllowed",
    "Stage",
    "TransitionNotAllowed",
    "allowed_targets",
    "is_terminal",
    "publishing_targets",
    "require_publishing_transition",
    "require_transition",
    "stage_of",
    "stage_timestamps",
]
