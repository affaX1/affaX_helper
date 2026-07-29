"""Примитивы checklist-движка (ТЗ §13.4, §17.5).

Проверки перед верификацией и перед публикацией — разные наборы, но одна
механика: у каждой проверки есть уровень, результат и понятное человеку
объяснение, а у набора — итог `READY | WARNING | BLOCKED`. Общая механика
живёт здесь, чтобы pre-publish checklist §17.5 не написал её заново со своими
формулировками и своим пониманием слова «критично».

Ключевое свойство: проверка, которую нельзя выполнить автоматически, не
считается пройденной. Она либо требует явного подтверждения человеком, либо
остаётся неизвестной — но никогда не превращается в «ок» по умолчанию.
Автоматический «ок» на непроверенном и есть тот случай, ради которого §4.5
вообще написан.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field


class Level(str, enum.Enum):
    """Насколько серьёзно несоответствие."""

    critical = "critical"
    """Блокирует действие. Отправка с таким несоответствием почти
    гарантированно закончится отказом Google."""

    warning = "warning"
    """Отправка разрешена после подтверждения человеком (§13.4)."""

    info = "info"
    """Справочная строка: проверка неприменима к этому случаю."""


class Outcome(str, enum.Enum):
    """Итог набора проверок (§13.4)."""

    ready = "READY"
    warning = "WARNING"
    blocked = "BLOCKED"


class Verdict(str, enum.Enum):
    """Результат отдельной проверки.

    Три значения, а не bool: «не удалось проверить» — это не «прошло» и не
    «не прошло». Смешав их с одним из двух, движок либо блокирует работу без
    основания, либо пропускает непроверенное.
    """

    passed = "passed"
    failed = "failed"
    manual_required = "manual_required"
    """Автоматически не проверяется — нужно подтверждение человека
    (например, «все страницы загружены» и «документ читаемый»)."""

    unknown = "unknown"
    """Данных для проверки нет вовсе."""


@dataclass(frozen=True)
class CheckResult:
    code: str
    level: Level
    verdict: Verdict
    message: str
    field: str | None = None

    @property
    def passed(self) -> bool:
        return self.verdict is Verdict.passed

    @property
    def blocks(self) -> bool:
        """Мешает ли эта проверка выполнить действие.

        Непройденная и неподтверждённая критическая — блокирует.
        `unknown` на критической проверке тоже блокирует: отсутствие данных
        для проверки личности означает, что личность не проверена.
        """
        return self.level is Level.critical and self.verdict is not Verdict.passed

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "level": self.level.value,
            "verdict": self.verdict.value,
            "passed": self.passed,
            "blocks": self.blocks,
            "message": self.message,
            "field": self.field,
        }


@dataclass
class CheckReport:
    results: list[CheckResult] = field(default_factory=list)

    @property
    def failed(self) -> list[CheckResult]:
        return [r for r in self.results if not r.passed and r.level is not Level.info]

    @property
    def blocking(self) -> list[CheckResult]:
        return [r for r in self.results if r.blocks]

    @property
    def manual_pending(self) -> list[CheckResult]:
        return [r for r in self.results if r.verdict is Verdict.manual_required]

    @property
    def outcome(self) -> Outcome:
        if self.blocking:
            return Outcome.blocked
        if self.failed:
            return Outcome.warning
        return Outcome.ready

    def as_dict(self) -> dict:
        return {
            "outcome": self.outcome.value,
            "blocking_count": len(self.blocking),
            "manual_pending": [r.code for r in self.manual_pending],
            "results": [r.as_dict() for r in self.results],
        }


def ok(code: str, level: Level, message: str, field_name: str | None = None) -> CheckResult:
    return CheckResult(code, level, Verdict.passed, message, field_name)


def fail(code: str, level: Level, message: str, field_name: str | None = None) -> CheckResult:
    return CheckResult(code, level, Verdict.failed, message, field_name)


def manual(code: str, level: Level, message: str, field_name: str | None = None) -> CheckResult:
    return CheckResult(code, level, Verdict.manual_required, message, field_name)


def unknown(code: str, level: Level, message: str, field_name: str | None = None) -> CheckResult:
    return CheckResult(code, level, Verdict.unknown, message, field_name)
