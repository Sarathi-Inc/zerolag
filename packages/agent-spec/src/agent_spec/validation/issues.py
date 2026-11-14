"""Validation issues and reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Stage(StrEnum):
    SHAPE = "shape"
    STRUCTURAL = "structural"
    SEMANTIC = "semantic"
    SECURITY = "security"
    OPERATIONAL = "operational"


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class Issue:
    stage: Stage
    code: str
    path: str
    message: str
    severity: Severity = Severity.ERROR

    def __str__(self) -> str:
        return f"{self.severity:<7} {self.stage:<11} {self.path}: {self.message} [{self.code}]"


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity is Severity.ERROR]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity is Severity.WARNING]

    @property
    def ok(self) -> bool:
        return not self.errors

    def codes(self) -> set[str]:
        return {i.code for i in self.issues}


class Collector:
    """Accumulates issues for one stage."""

    def __init__(self, stage: Stage) -> None:
        self.stage = stage
        self.issues: list[Issue] = []

    def error(self, code: str, path: str, message: str) -> None:
        self.issues.append(Issue(self.stage, code, path, message))

    def warning(self, code: str, path: str, message: str) -> None:
        self.issues.append(Issue(self.stage, code, path, message, Severity.WARNING))
