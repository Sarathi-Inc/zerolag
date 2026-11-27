import pytest

from zerolag.models_catalog.router import Complexity, pick_tier

FACTS = [
    "multi_step",
    "long_or_nuanced_writing",
    "strict_structured_output",
    "long_input",
    "high_stakes",
]


def test_pick_tier():
    assert pick_tier(Complexity()) == "small"
    assert pick_tier(Complexity(user_facing=True)) == "small"


@pytest.mark.parametrize("fact", FACTS)
def test_each_fact_alone_is_standard(fact):
    assert pick_tier(Complexity(**{fact: True})) == "standard"


def test_never_large():
    assert pick_tier(Complexity(**dict.fromkeys(FACTS + ["user_facing"], True))) == "standard"
