"""Which agent's data a store reads and writes: one project, in one environment (and, for
Try and check runs, one session)."""

from dataclasses import dataclass
from typing import Literal, cast

Env = Literal["deployed", "preview", "check"]
_ENVS = ("deployed", "preview", "check")
_PREFIX = "native/"


@dataclass(frozen=True)
class AgentScope:
    project_id: str
    env: Env
    session: str = ""

    def name(self) -> str:
        return f"{_PREFIX}{self.project_id}/{self.env}/{self.session}"


def parse(name: str) -> AgentScope | None:
    """The scope a `name()` was made from; None for anything else."""
    if not name.startswith(_PREFIX):
        return None
    parts = name[len(_PREFIX) :].split("/", 2)
    if len(parts) != 3 or not parts[0] or parts[1] not in _ENVS:
        return None
    return AgentScope(parts[0], cast(Env, parts[1]), parts[2])


def is_native(name: str | None) -> bool:
    return name is not None and parse(name) is not None
