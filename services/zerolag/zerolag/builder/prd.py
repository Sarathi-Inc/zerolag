from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

from zerolag.generate.schema import vet_schema
from zerolag.models_catalog.catalog import Catalog
from zerolag.models_catalog.router import Complexity as RouterComplexity
from zerolag.models_catalog.router import pick_tier
from zerolag.models_catalog.routing import configured_providers


class _Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", populate_by_name=True, alias_generator=to_camel, serialize_by_alias=True
    )


Text = Annotated[str, Field(min_length=1)]

# The built-in tools a plan may give its agent (the tool registry's names; a test keeps the
# two in step), each in the plain words the plan shows.
TOOL_WORDS: dict[str, str] = {
    "web_search": "Search the web",
    "read_page": "Read web pages",
    "fetch_json": "Fetch public data",
    "calculator": "Calculate exactly",
    "datetime_now": "Know today's date and time zones",
}
ToolName = Literal["web_search", "read_page", "fetch_json", "calculator", "datetime_now"]


def tool_words(tools: list[str]) -> list[str]:
    return [TOOL_WORDS[t] for t in tools]


class Example(_Strict):
    input: Text
    checks: Annotated[list[Text], Field(min_length=1, max_length=4)]


class Complexity(_Strict):
    multi_step: bool = False
    long_or_nuanced_writing: bool = False
    strict_structured_output: bool = False
    long_input: bool = False
    high_stakes: bool = False
    user_facing: bool = False


class Prd(_Strict):
    name: Annotated[str, Field(min_length=1, max_length=60)]
    job: Annotated[str, Field(min_length=1, max_length=240)]
    template: Literal["chat", "io", "task"]
    input: Text
    output: Text
    rules: Annotated[list[Text], Field(min_length=1, max_length=10)]
    out_of_scope: Annotated[list[Text], Field(max_length=8)]
    tone: Text
    examples: Annotated[list[Example], Field(min_length=3, max_length=5)]
    complexity: Complexity
    # Optional so plans stored before these existed still validate.
    output_format: Literal["text", "json"] = "text"
    output_schema: dict[str, Any] | None = None
    tools: list[ToolName] = Field(default_factory=list)
    # A `task` plan's job settings (camelCase keys); Task 4 gives it a typed model.
    task: dict[str, Any] | None = None

    @field_validator("tools")
    @classmethod
    def _unique_tools(cls, tools: list[str]) -> list[str]:
        if len(set(tools)) != len(tools):
            raise ValueError("each tool can be listed only once")
        return tools

    @field_validator("output_schema")
    @classmethod
    def _bounded_schema(cls, schema: dict[str, Any] | None) -> dict[str, Any] | None:
        if schema is not None:
            vet_schema(schema)
        return schema


class ModelTier(_Strict):
    tier: Literal["small", "standard"]
    reason: str
    model_id: str


class PrdView(Prd):
    """A stored PRD as the server returns it: server-set tier, version and the fields
    changed since the previous version. `prd_versions.data` holds this, by alias."""

    model_tier: ModelTier
    version: int
    changed: list[str] = Field(default_factory=list)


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
    tier = override or _picked(prd)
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


def _picked(prd: Prd) -> str:
    return pick_tier(RouterComplexity(**prd.complexity.model_dump(by_alias=False)))


_DIFF_FIELDS = (
    "name", "job", "template", "input", "output", "rules", "out_of_scope", "tone", "examples",
    "tools",
)  # fmt: skip


def diff_fields(old: Prd, new: Prd) -> list[str]:
    """camelCase names of the UI PrdField values that differ, plus modelTier when the
    complexity change moves the picked tier (a fact that leaves the tier alone is not shown)."""
    changed = [to_camel(f) for f in _DIFF_FIELDS if getattr(old, f) != getattr(new, f)]
    if _picked(old) != _picked(new):
        changed.append("modelTier")
    return changed
