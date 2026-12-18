"""Builder eval cases: a requirement, the replies to give, and what the plan must look like."""

from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from zerolag.builder.prd import ToolName


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


Template = Literal["chat", "io", "task", "employee"]


class Expect(_Strict):
    outcome: Literal["plan", "decline"]
    template: Template | None = None
    template_not: Template | None = None
    shape: Literal["research", "batch"] | None = None
    tools_include: list[ToolName] = []
    tools_exclude: list[ToolName] = []
    tools_exact: list[ToolName] | None = None
    tier: Literal["small", "standard"] | None = None
    output_format: Literal["text", "json"] | None = None
    knowledge: bool | None = None  # whether the plan has a knowledge section
    memory: bool | None = None  # whether the plan has a memory section
    # An AI employee's plan: apps it must have, and the kinds its routines must include.
    apps_include: list[str] = []
    routine_kinds: list[Literal["schedule", "new_mail"]] = []
    # Whether the employee's plan names at least one knowledge base.
    knowledge_bases: bool | None = None
    # Level 9 teams: whether the plan has a team, the seeded agents (by name) it must reuse,
    # and the fewest new members it must add.
    team: bool | None = None
    team_reuses: list[str] = []
    team_new_min: int | None = None
    # Skills the plan must attach (by name), or, with skills_exact, exactly these ([] = none).
    skills_include: list[str] = []
    skills_exact: list[str] | None = None
    max_turns: int = 5
    max_cost_usd: Decimal = Decimal("0.15")


class SeedAgent(_Strict):
    """An agent the eval user already has (built and, by default, deployed): what a team can
    reuse. Chat and io agents only."""

    name: str
    template: Literal["chat", "io"]
    job: str
    deployed: bool = True


class SeedSkill(_Strict):
    """A skill the eval user already has in their library: what list_skills reports."""

    name: Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")]
    description: str


class EvalCase(_Strict):
    id: Annotated[str, Field(pattern=r"^[a-z0-9-]+$")]
    prompt: str
    answers: list[str] = []
    # Apps the eval user has connected (active) before the conversation starts.
    connections: list[str] = []
    # Agents the eval user already has before the conversation starts.
    agents: list[SeedAgent] = []
    # Skills the eval user has in their library before the conversation starts.
    skills: list[SeedSkill] = []
    build: bool = False
    # Driven by a personal token on `/v1` (start_agent, send_builder_message, get_turn), as
    # someone's own AI tool would, instead of the Studio's session routes.
    via_token: bool = False
    expect: Expect


_CASES = TypeAdapter(list[EvalCase])


def load_cases(path: Path) -> list[EvalCase]:
    cases = _CASES.validate_python(yaml.safe_load(path.read_text()))
    dupes = sorted(i for i, n in Counter(c.id for c in cases).items() if n > 1)
    if dupes:
        raise ValueError(f"duplicate case id: {', '.join(dupes)}")
    return cases
