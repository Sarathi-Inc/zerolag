"""An AI employee's plan: its role, the apps it may use, its routines, its knowledge bases and
what needs approval. The builder's PRD carries it as `Prd.employee` (template "employee");
approving the plan activates the employee (`employees.identity.activate`).

Same conventions as the PRD models: unknown fields are refused, camelCase on the wire,
snake_case in Python. No code imports the builder from here (the PRD imports this).
"""

import re
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.alias_generators import to_camel

MAX_GOALS = 5
MAX_ROUTINES = 10
MAX_APPS = 20
MAX_KNOWLEDGE_BASES = 10

# What one routine run may use: the defaults, and the bounds a plan may set up to.
DEFAULT_RUN_STEPS = 150
DEFAULT_RUN_USD = Decimal("3.00")
DEFAULT_RUN_MINUTES = 60
MAX_RUN_STEPS = 400
MAX_RUN_USD = Decimal("10.00")  # also `settings.employee_run_usd_max`
MAX_RUN_MINUTES = 180

KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
APP = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
ACTION = re.compile(r"^[A-Za-z0-9_]{1,128}$")


class _Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", populate_by_name=True, alias_generator=to_camel, serialize_by_alias=True
    )


Line = Annotated[str, Field(min_length=1, max_length=200)]


class Role(_Strict):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    goals: Annotated[list[Line], Field(min_length=1, max_length=MAX_GOALS)]
    instructions: Annotated[str, Field(min_length=1, max_length=8000)]

    @field_validator("name", "instructions")
    @classmethod
    def _not_blank(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("can't be blank")
        return text.strip()


class AppGrant(_Strict):
    """An app the employee may use. `actions` None: every action of the app (risky ones still
    ask for approval); a list: only those."""

    app: str
    actions: Annotated[list[str], Field(min_length=1, max_length=100)] | None = None

    @field_validator("app")
    @classmethod
    def _slug(cls, app: str) -> str:
        app = app.strip().lower()
        if not APP.fullmatch(app):
            raise ValueError("an app is its short name, like gmail")
        return app

    @field_validator("actions")
    @classmethod
    def _names(cls, actions: list[str] | None) -> list[str] | None:
        if actions is None:
            return None
        if not all(ACTION.fullmatch(a) for a in actions):
            raise ValueError("an action is its plain name, like GMAIL_FETCH_EMAILS")
        return list(dict.fromkeys(actions))


class RunLimits(_Strict):
    """What one run of a routine may use, below the bounds."""

    max_steps: Annotated[int, Field(ge=1, le=MAX_RUN_STEPS)] = DEFAULT_RUN_STEPS
    max_usd: Annotated[Decimal, Field(ge=Decimal("0.10"), le=MAX_RUN_USD)] = DEFAULT_RUN_USD
    max_minutes: Annotated[int, Field(ge=1, le=MAX_RUN_MINUTES)] = DEFAULT_RUN_MINUTES


class Routine(_Strict):
    """One piece of recurring work: on a schedule (`cron` in `timezone`), or when new mail
    arrives. `key` stays the same across plan versions, so a changed plan keeps its state."""

    key: str
    name: Annotated[str, Field(min_length=1, max_length=80)]
    kind: Literal["schedule", "new_mail"]
    cron: str | None = None
    timezone: str = "UTC"
    instructions: Annotated[str, Field(min_length=1, max_length=8000)]
    limits: RunLimits | None = None

    @field_validator("key")
    @classmethod
    def _key(cls, key: str) -> str:
        if not KEY.fullmatch(key):
            raise ValueError("a routine key is lowercase letters, digits and _")
        return key

    @field_validator("timezone")
    @classmethod
    def _zone(cls, zone: str) -> str:
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("an unknown time zone") from None
        return zone

    @model_validator(mode="after")
    def _cron(self) -> "Routine":
        if self.kind == "schedule":
            if not self.cron or not _valid_cron(self.cron):
                raise ValueError("a schedule needs a cron line of 5 fields")
        elif self.cron is not None:
            raise ValueError("only a schedule has a cron line")
        return self


def _valid_cron(line: str) -> bool:
    from croniter import croniter

    return len(line.split()) == 5 and bool(croniter.is_valid(line))


class EmployeePlan(_Strict):
    role: Role
    apps: Annotated[list[AppGrant], Field(max_length=MAX_APPS)] = Field(default_factory=list)
    routines: Annotated[list[Routine], Field(max_length=MAX_ROUTINES)] = Field(default_factory=list)
    knowledge_bases: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=120)]],
        Field(max_length=MAX_KNOWLEDGE_BASES),
    ] = Field(default_factory=list)
    approvals: Annotated[str, Field(min_length=1, max_length=1000)]

    @field_validator("apps")
    @classmethod
    def _unique_apps(cls, apps: list[AppGrant]) -> list[AppGrant]:
        if len({a.app for a in apps}) != len(apps):
            raise ValueError("each app can be listed only once")
        return apps

    @field_validator("routines")
    @classmethod
    def _unique_keys(cls, routines: list[Routine]) -> list[Routine]:
        if len({r.key for r in routines}) != len(routines):
            raise ValueError("each routine needs its own key")
        return routines

    @field_validator("knowledge_bases")
    @classmethod
    def _unique_names(cls, names: list[str]) -> list[str]:
        names = [" ".join(n.split()) for n in names]  # one line, single spaces
        if any(not n for n in names):
            raise ValueError("a knowledge base name can't be blank")
        if len({n.casefold() for n in names}) != len(names):
            raise ValueError("each knowledge base can be listed only once")
        return names


EMPLOYEE = "employee"


class EmployeeNotBuilt(RuntimeError):
    """Code that builds, tests or runs an agent package was handed an AI employee's plan. An
    employee is activated on approval and never built, so this is a programming error."""


def never_employee(template: str) -> str:
    """`template`, unless it is an AI employee's: then raise. Guards every switch on the
    template in the build, checks, cases, runner and runtime target."""
    if template == EMPLOYEE:
        raise EmployeeNotBuilt("An AI employee has no agent package to build, test or run.")
    return template
