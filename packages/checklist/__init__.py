"""Checklist-движки: проверки, блокирующие действие при несоответствии (§4.5)."""

from packages.checklist.build import BuildOutcome
from packages.checklist.build import run as run_build_checks
from packages.checklist.core import (
    CheckReport,
    CheckResult,
    Level,
    Outcome,
    Verdict,
    fail,
    manual,
    ok,
    unknown,
)
from packages.checklist.publishing import MANUAL_CHECKS as PUBLISHING_MANUAL_CHECKS
from packages.checklist.publishing import PublishingSubject
from packages.checklist.publishing import run as run_publishing_checks
from packages.checklist.verification import MANUAL_CHECKS, VerificationSubject
from packages.checklist.verification import run as run_verification_checks

__all__ = [
    "MANUAL_CHECKS",
    "PUBLISHING_MANUAL_CHECKS",
    "BuildOutcome",
    "CheckReport",
    "CheckResult",
    "Level",
    "Outcome",
    "PublishingSubject",
    "Verdict",
    "VerificationSubject",
    "fail",
    "manual",
    "ok",
    "run_build_checks",
    "run_publishing_checks",
    "run_verification_checks",
    "unknown",
]
