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
    max_turns: int = 5
    max_cost_usd: Decimal = Decimal("0.15")


class EvalCase(_Strict):
    id: Annotated[str, Field(pattern=r"^[a-z0-9-]+$")]
    prompt: str
    answers: list[str] = []
    # Apps the eval user has connected (active) before the conversation starts.
    connections: list[str] = []
    build: bool = False
    expect: Expect


_CASES = TypeAdapter(list[EvalCase])


def load_cases(path: Path) -> list[EvalCase]:
    cases = _CASES.validate_python(yaml.safe_load(path.read_text()))
    dupes = sorted(i for i, n in Counter(c.id for c in cases).items() if n > 1)
    if dupes:
        raise ValueError(f"duplicate case id: {', '.join(dupes)}")
    return cases
