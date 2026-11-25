"""Data reference grammar (ADR 0004).

This module checks references *syntactically*: the grammar, the allowed roots and
the fixed shape of each root. Whether a reference is visible from a given node,
and what type it has, is decided by the semantic validator.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator

from .common import CEL_RESERVED_WORDS

_IDENT = re.compile(r"[a-z][a-z0-9_]*")
_INDEX = re.compile(r"\[(0|[1-9][0-9]*)\]")
_KEY = re.compile(r'\["([^"\\]*)"\]')


class Root(StrEnum):
    INPUT = "input"
    NODES = "nodes"
    EACH = "each"
    RUN = "run"
    # A chat agent's conversation (ADR 0020 §2): its ID, and the earlier messages.
    CONVERSATION = "conversation"


RUN_FIELDS = frozenset({"execution_id", "agent_id", "agent_version"})
CONVERSATION_FIELDS = frozenset({"id", "history"})
ERROR_FIELDS = frozenset({"code", "message", "retryable", "attempts"})


@dataclass(frozen=True, slots=True)
class Name:
    name: str


@dataclass(frozen=True, slots=True)
class Index:
    value: int


@dataclass(frozen=True, slots=True)
class Key:
    value: str


Segment = Name | Index | Key


class InvalidReferenceError(ValueError):
    """Raised when a string is not a valid data reference."""


@dataclass(frozen=True, slots=True)
class Reference:
    root: Root
    segments: tuple[Segment, ...]

    @property
    def node_id(self) -> str | None:
        """The node or foreach ID for `nodes.*` and `each.*` references."""
        if self.root in (Root.NODES, Root.EACH):
            return _name_at(self.segments, 0, "a node ID")
        return None


def _bad(message: str, text: str) -> InvalidReferenceError:
    return InvalidReferenceError(f"{message}: {text!r}")


def _tokenize(text: str) -> list[Segment]:
    if not text:
        raise InvalidReferenceError("reference is empty")
    match = _IDENT.match(text)
    if not match:
        raise _bad("reference must start with a lowercase identifier", text)
    segments: list[Segment] = [Name(match.group())]
    pos = match.end()
    while pos < len(text):
        char = text[pos]
        if char == ".":
            match = _IDENT.match(text, pos + 1)
            if not match:
                raise _bad(f"expected an identifier after '.' at position {pos}", text)
            segments.append(Name(match.group()))
        elif char == "[":
            if match := _INDEX.match(text, pos):
                segments.append(Index(int(match.group(1))))
            elif match := _KEY.match(text, pos):
                segments.append(Key(match.group(1)))
            else:
                raise _bad(f'expected a constant index [n] or key ["k"] at position {pos}', text)
        else:
            raise _bad(f"unexpected character {char!r} at position {pos}", text)
        pos = match.end()
    return segments


def _name_at(segments: Sequence[Segment], i: int, what: str, text: str = "") -> str:
    seg = segments[i] if i < len(segments) else None
    if not isinstance(seg, Name):
        raise _bad(f"expected {what}", text)
    return seg.name


def parse_reference(text: str) -> Reference:
    """Parse and syntactically check a data reference such as `nodes.lookup.output.email`."""
    segments = _tokenize(text)
    head = _name_at(segments, 0, "a root", text)
    try:
        root = Root(head)
    except ValueError:
        roots = ", ".join(r.value for r in Root)
        raise _bad(f"unknown reference root {head!r}; expected one of {roots}", text) from None

    rest = segments[1:]
    if root is Root.RUN:
        if len(rest) != 1 or _name_at(rest, 0, "a run field", text) not in RUN_FIELDS:
            allowed = ", ".join(f"run.{f}" for f in sorted(RUN_FIELDS))
            raise _bad(f"run references must be one of {allowed}", text)
    elif root is Root.CONVERSATION:
        field = _name_at(rest, 0, "a conversation field", text) if rest else ""
        if field not in CONVERSATION_FIELDS or (field == "id" and len(rest) != 1):
            raise _bad("conversation references are conversation.id or conversation.history",
                       text)  # fmt: skip
    elif root in (Root.NODES, Root.EACH):
        _check_scoped(root, rest, text)
    # Root.INPUT: any path below the caller input is syntactically valid.
    return Reference(root=root, segments=tuple(rest))


def _check_scoped(root: Root, rest: list[Segment], text: str) -> None:
    node_id = _name_at(rest, 0, f"a node ID after '{root.value}.'", text)
    if node_id in CEL_RESERVED_WORDS:
        raise _bad(f"{node_id!r} is a CEL reserved word", text)
    part = _name_at(rest, 1, f"a field after '{root.value}.{node_id}.'", text)
    tail = rest[2:]
    if root is Root.NODES:
        if part == "output":
            return
        if part != "error":
            raise _bad("expected 'output' or 'error' after the node ID", text)
        if not tail:
            return
        if len(tail) != 1 or _name_at(tail, 0, "an error field", text) not in ERROR_FIELDS:
            raise _bad(f"error references may only select one of {sorted(ERROR_FIELDS)}", text)
    elif part == "index":
        if tail:
            raise _bad("each.<id>.index has no sub-fields", text)
    elif part != "item":
        raise _bad("expected 'item' or 'index' after the foreach ID", text)


def _check_reference(value: str) -> str:
    parse_reference(value)
    return value


ReferenceStr = Annotated[str, AfterValidator(_check_reference)]
"""A string that must be a syntactically valid data reference."""
