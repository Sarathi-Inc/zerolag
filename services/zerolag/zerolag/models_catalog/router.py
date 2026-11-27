from dataclasses import dataclass

from zerolag.models_catalog.catalog import Tier


@dataclass
class Complexity:
    multi_step: bool = False
    long_or_nuanced_writing: bool = False
    strict_structured_output: bool = False
    long_input: bool = False
    high_stakes: bool = False
    user_facing: bool = False


def pick_tier(c: Complexity) -> Tier:
    """Standard if any of the first five facts holds, else small. Never large."""
    if (
        c.multi_step
        or c.long_or_nuanced_writing
        or c.strict_structured_output
        or c.long_input
        or c.high_stakes
    ):
        return "standard"
    return "small"
