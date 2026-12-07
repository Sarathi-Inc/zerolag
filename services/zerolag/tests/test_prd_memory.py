import pytest
from pydantic import ValidationError
from tests.test_prd import make

from zerolag.builder.prd import MemoryPlan, diff_fields, memory_words


def mem(**over):
    return {"remember": ["Preferred name"], "retentionDays": 30} | over


def test_memory_defaults_to_none_and_round_trips_by_alias():
    assert make().memory is None
    p = make(memory=mem())
    assert p.model_dump(by_alias=True)["memory"] == {
        "remember": ["Preferred name"],
        "retentionDays": 30,
    }


@pytest.mark.parametrize(
    "over",
    [
        {"remember": []},
        {"remember": [f"k{i}" for i in range(7)]},
        {"remember": ["x" * 121]},
        {"remember": ["  "]},
        {"remember": ["Name", "name"]},
        {"retentionDays": 0},
        {"retentionDays": 3651},
    ],
)
def test_memory_bounds_refused(over):
    with pytest.raises(ValidationError):
        make(memory=mem(**over))


def test_memory_bounds_allowed():
    assert make(memory=mem(retentionDays=None)).memory.retention_days is None
    assert make(memory=mem(remember=[f"k{i}" for i in range(6)], retentionDays=3650))
    assert make(memory=mem(remember=["  Name  "])).memory.remember == ["Name"]


@pytest.mark.parametrize("template", ["io", "task"])
def test_memory_only_for_chat(template):
    extra = {"task": {"shape": "batch"}} if template == "task" else {}
    with pytest.raises(ValidationError, match="Memory is for chat agents."):
        make(template=template, memory=mem(), **extra)


def test_diff_includes_memory():
    assert "memory" in diff_fields(make(), make(memory=mem()))
    assert "memory" not in diff_fields(make(memory=mem()), make(memory=mem()))


def test_memory_words():
    assert memory_words(MemoryPlan(remember=["A", "B"], retention_days=30)) == [
        "A",
        "B",
        "Kept for 30 days",
    ]
    assert memory_words(MemoryPlan(remember=["A"], retention_days=None))[-1] == "Kept until deleted"
