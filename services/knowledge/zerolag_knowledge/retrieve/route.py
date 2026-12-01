"""Which questions get graph expansion. Rules only, no model call.

`multihop` (graph expansion) when any of these holds:
- comparison or aggregation words ("compare", "both", "total", "how many", "cheapest", ...);
- a relative clause that names something by another fact: "which … that …", "the project that
  has …", "the company that is developing …", "the project led by …";
- the question links two or more separate entities (`linked_names`, from `link`); names where one
  contains the other ("Orchid Square Bengaluru" and "Orchid Square Bengaluru · 3 BHK") count once;
- time-sensitive wording ("current", "currently", "revised", "latest", "now", "after the
  revision"): the answer may depend on which of two dated facts is newer, and the graph keeps
  effective dates, so these also get graph facts (ruling, 2026-12-01).

Everything else is `lookup` and runs the plain text pipeline.
"""

import re
from collections.abc import Sequence

_AGGREGATE = re.compile(
    r"\b(compare|compared|comparison|versus|vs|difference|differ|differs|both|total|sum|"
    r"combined|altogether|average|how many|more than|less than|fewer|cheaper|cheapest|"
    r"costlier|costliest|most|least|highest|lowest|between|each of|all of)\b"
)
_WHICH_THAT = re.compile(r"\bwhich\b.+\b(that|who|whose)\b")
_RELATIVE = re.compile(r"\b(the|a|an)\s+\w+(?:\s+\w+)?\s+(that|which|who|whose)\s+\w+")
_REDUCED_RELATIVE = re.compile(
    r"\bthe\s+\w+(?:\s+\w+)?\s+(led|run|managed|headed|owned|developed|built|launched|sold|"
    r"handled|marketed|designed|developing|building|selling)\s+by\b"
)
_TEMPORAL = re.compile(r"\b(current|currently|revised|latest|now)\b|\bafter the revision\b")

LOOKUP = "lookup"
MULTIHOP = "multihop"


def _tokens(name: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", name.lower()))


def _separate(names: Sequence[str]) -> int:
    """Number of names left after folding any name whose words are contained in another's."""
    sets = sorted({_tokens(n) for n in names if _tokens(n)}, key=len, reverse=True)
    kept: list[frozenset[str]] = []
    for s in sets:
        if not any(s <= k or k <= s for k in kept):
            kept.append(s)
    return len(kept)


def route_reason(question: str, linked_names: Sequence[str] = ()) -> str | None:
    q = " ".join(question.lower().split())
    if _AGGREGATE.search(q):
        return "aggregation"
    if _WHICH_THAT.search(q) or _RELATIVE.search(q) or _REDUCED_RELATIVE.search(q):
        return "relative_clause"
    if _TEMPORAL.search(q):
        return "temporal"
    if _separate(linked_names) >= 2:
        return "linked_entities"
    return None


def route(question: str, linked_names: Sequence[str] = ()) -> str:
    """`multihop` (graph expansion) or `lookup` (text only)."""
    return MULTIHOP if route_reason(question, linked_names) else LOOKUP
