"""Triggers: how a published agent starts itself (ADR 0018).

A spec declares its triggers; a person turns one on, and its runs run as them. Each
trigger is one kind (`schedule`, or `gmail`, #242) and an input mapping: how a firing
becomes the run's input, from constants and what the firing provides
(`trigger.scheduled_at`, `trigger.previous_at`, or a Gmail message's fields). The
mapping's own references are only these: a workflow can't read `trigger.*`.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Any

from pydantic import Discriminator, Field, Tag, field_validator, model_validator

from .common import Identifier, SpecModel

# What each kind of firing provides to the input mapping.
PROVIDED = {
    "schedule": ("scheduled_at", "previous_at"),
    "gmail": ("message",),  # message.id, .thread_id, .from, .subject, .date, .snippet, .labels
}
MESSAGE_FIELDS = ("id", "thread_id", "from", "subject", "date", "snippet", "labels")
_REF = re.compile(r"^trigger\.(scheduled_at|previous_at|message(\.[a-z_]+)?)$")

# Five fields: minute hour day-of-month month day-of-week (at most once a minute).
_FIELD = r"(\*|\d+(-\d+)?)(/\d+)?"
_CRON_FIELD = re.compile(rf"^{_FIELD}(,{_FIELD})*$")
_NAMES = re.compile(r"^[A-Za-z]{3}(-[A-Za-z]{3})?$")  # MON-FRI, JAN
_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


def check_cron(expression: str) -> str:
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError("a schedule is five fields: minute hour day-of-month month day-of-week")
    for text, (low, high) in zip(fields, _RANGES, strict=True):
        if _NAMES.match(text) and fields.index(text) >= 3:
            continue  # month or weekday names; Temporal checks them
        if not _CRON_FIELD.match(text):
            raise ValueError(f"'{text}' isn't a cron field")
        for number in re.findall(r"\d+", text.split("/")[0]):
            if not low <= int(number) <= high:
                raise ValueError(f"'{text}': {number} is outside {low}-{high}")
    return expression


class TriggerRef(SpecModel):
    """A value the firing provides, e.g. `{ ref: trigger.scheduled_at }`."""

    ref: str

    @field_validator("ref")
    @classmethod
    def _known(cls, value: str) -> str:
        match = _REF.match(value)
        if not match:
            raise ValueError(
                "a trigger's input can use trigger.scheduled_at, trigger.previous_at or "
                "trigger.message[.field]"
            )
        field = (match.group(2) or "").lstrip(".")
        if field and field not in MESSAGE_FIELDS:
            raise ValueError(f"a message has no field '{field}' ({', '.join(MESSAGE_FIELDS)})")
        return value

    @property
    def provided(self) -> str:
        return self.ref.split(".")[1]


class TriggerConst(SpecModel):
    const: Any


def _value_tag(value: Any) -> str | None:
    if isinstance(value, TriggerRef | TriggerConst):
        return "ref" if isinstance(value, TriggerRef) else "const"
    if isinstance(value, dict):
        return "ref" if "ref" in value else "const" if "const" in value else None
    return None


TriggerValue = Annotated[
    Annotated[TriggerRef, Tag("ref")] | Annotated[TriggerConst, Tag("const")],
    Discriminator(
        _value_tag, custom_error_message="expected { ref: trigger.<value> } or { const: <value> }"
    ),
]


class Schedule(SpecModel):
    cron: str = Field(min_length=9, max_length=200)
    # An IANA name. Only its shape here: specs are parsed inside workflows too, where the
    # time zone database isn't reachable; publishing checks the zone exists.
    timezone: str = Field(default="UTC", pattern=r"^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*$")

    @field_validator("cron")
    @classmethod
    def _cron(cls, value: str) -> str:
        return check_cron(value)


def known_timezone(name: str) -> bool:
    """Whether the time zone exists (not inside a workflow: it reads the zone files)."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


_LABEL = r"^[A-Za-z0-9_][A-Za-z0-9_ /.-]{0,99}$"


class Gmail(SpecModel):
    """New email, polled from a saved position (ADR 0018 §5, #242).

    Which new messages count: those carrying every one of `labels` (Gmail's label IDs:
    INBOX, UNREAD, a label's own ID), whose sender and subject contain the given text
    (case-insensitive). Not Gmail's search syntax: the poll runs the vetted piece's own
    actions, which filter on these and nothing a message could reshape."""

    connector: Identifier  # the spec's connector name, a gmail one
    labels: tuple[Annotated[str, Field(pattern=_LABEL)], ...] = ("INBOX",)
    from_contains: str = Field(default="", max_length=320)
    subject_contains: str = Field(default="", max_length=500)
    every_minutes: int = Field(default=5, ge=1, le=1440)
    max_messages: int = Field(default=20, ge=1, le=100)


class Overlap(StrEnum):
    SKIP = "skip"  # the previous run is still going: start nothing (recorded)
    BUFFER_ONE = "buffer_one"  # start one when it's done
    ALLOW_ALL = "allow_all"


class Trigger(SpecModel):
    schedule: Schedule | None = None
    gmail: Gmail | None = None
    input: dict[str, TriggerValue] = Field(default_factory=dict)
    overlap: Overlap = Overlap.SKIP
    catchup_minutes: int = Field(default=10, ge=0, le=1440)

    @model_validator(mode="after")
    def _one_kind(self) -> Trigger:
        kinds = [k for k in ("schedule", "gmail") if getattr(self, k) is not None]
        if len(kinds) != 1:
            raise ValueError("a trigger is exactly one of: schedule, gmail")
        provided = PROVIDED[kinds[0]]
        for name, value in self.input.items():
            if isinstance(value, TriggerRef) and value.provided not in provided:
                raise ValueError(
                    f"input '{name}': a {kinds[0]} trigger provides "
                    + ", ".join(f"trigger.{p}" for p in provided)
                )
        return self

    @property
    def kind(self) -> str:
        return "schedule" if self.schedule is not None else "gmail"


__all__ = ["Gmail", "Overlap", "Schedule", "Trigger", "TriggerConst", "TriggerRef", "check_cron"]
