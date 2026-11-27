from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from zerolag.models_catalog.catalog import Catalog
from zerolag.models_catalog.router import Complexity as RouterComplexity
from zerolag.models_catalog.router import pick_tier
from zerolag.models_catalog.routing import configured_providers


class _Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", populate_by_name=True, alias_generator=to_camel, serialize_by_alias=True
    )


class Example(_Strict):
    input: str
    checks: Annotated[list[str], Field(min_length=1, max_length=4)]


class Complexity(_Strict):
    multi_step: bool = False
    long_or_nuanced_writing: bool = False
    strict_structured_output: bool = False
    long_input: bool = False
    high_stakes: bool = False
    user_facing: bool = False


class Prd(_Strict):
    name: Annotated[str, Field(min_length=1, max_length=60)]
    job: Annotated[str, Field(max_length=240)]
    template: Literal["chat", "io"]
    input: str
    output: str
    rules: Annotated[list[str], Field(min_length=1, max_length=10)]
    out_of_scope: Annotated[list[str], Field(max_length=8)]
    tone: str
    examples: Annotated[list[Example], Field(min_length=3, max_length=5)]
    complexity: Complexity


class ModelTier(_Strict):
    tier: Literal["small", "standard"]
    reason: str
    model_id: str


class PrdView(Prd):
    """A stored PRD as the server returns it: server-set tier and version added."""

    model_tier: ModelTier
    version: int


_SMALL_REASON = "Fast and low-cost — a short, single-purpose job."
_FACTS = (
    ("high_stakes", "it gives advice where mistakes matter"),
    ("multi_step", "it works through several steps"),
    ("long_or_nuanced_writing", "it writes long or nuanced text"),
    ("strict_structured_output", "it must return exact structured output"),
    ("long_input", "it reads very long input"),
)


def tier_for(
    prd: Prd,
    catalog: Catalog,
    keys: Mapping[str, str],
    override: Literal["small", "standard"] | None = None,
) -> ModelTier:
    tier = override or pick_tier(RouterComplexity(**prd.complexity.model_dump(by_alias=False)))
    assert tier != "large"
    model = catalog.resolve_tier(
        tier, prefer_provider="anthropic", configured_providers=configured_providers(catalog, keys)
    )
    if tier == "small":
        reason = _SMALL_REASON
    else:
        fact = next((p for f, p in _FACTS if getattr(prd.complexity, f)), None)
        reason = f"Smarter, costs more — {fact}." if fact else "Smarter, costs more."
    return ModelTier(tier=tier, reason=reason, model_id=model.id)


_DIFF_FIELDS = (
    "name", "job", "template", "input", "output", "rules", "out_of_scope", "tone", "examples",
)  # fmt: skip


def diff_fields(old: Prd, new: Prd) -> list[str]:
    """camelCase names of the UI PrdField values that differ; a complexity change that
    moves the picked tier shows as modelTier."""
    changed = [to_camel(f) for f in _DIFF_FIELDS if getattr(old, f) != getattr(new, f)]
    if old.complexity != new.complexity:
        changed.append("modelTier")
    return changed
