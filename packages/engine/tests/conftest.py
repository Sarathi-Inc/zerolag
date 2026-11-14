import itertools
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_engine import Engine, FakeClock, InMemoryStore
from agent_spec import AgentSpec, parse_spec

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"


def example(name: str) -> dict[str, Any]:
    return yaml.safe_load((EXAMPLES / f"{name}.yaml").read_text())


def spec_of(name_or_data: str | dict[str, Any]) -> AgentSpec:
    data = example(name_or_data) if isinstance(name_or_data, str) else name_or_data
    return parse_spec(data)


def find(data: dict[str, Any], node_id: str) -> dict[str, Any]:
    def search(nodes):
        for n in nodes:
            if n["id"] == node_id:
                return n
            for b in n.get("branches", []):
                if (r := search(b["nodes"])) is not None:
                    return r
            if "body" in n and (r := search(n["body"]["nodes"])) is not None:
                return r
        return None

    found = search(data["workflow"]["nodes"])
    assert found is not None, node_id
    return found


class Harness:
    def __init__(self, spec: AgentSpec, **executors: Any) -> None:
        self.clock = FakeClock()
        self.store = InMemoryStore()
        ids = itertools.count(1)
        self.executors = executors
        self.spec = spec
        self.engine = self.make_engine(new_id=lambda: f"exec_{next(ids)}")

    def make_engine(self, **kw: Any) -> Engine:
        """A new engine over the same store and clock: a restarted worker."""
        return Engine(
            self.spec,
            store=self.store,
            clock=self.clock,
            new_token=lambda: "tok_secret",
            **self.executors,
            **kw,
        )


@pytest.fixture
def harness():
    return Harness
