"""Generate the JSON Schema for the agent spec from the Pydantic models.

uv run python -m agent_spec.schema            # print the schema
uv run python -m agent_spec.schema --write    # update the checked-in file
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .common import SCHEMA_VERSION
from .spec import AgentSpec

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schema" / "agent-spec.schema.json"


def build_schema() -> dict[str, Any]:
    schema = AgentSpec.model_json_schema()
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://github.com/Sarathi-Inc/agent-builder/schema/agent-spec/{SCHEMA_VERSION}",
        **schema,
    }


def render_schema() -> str:
    return json.dumps(build_schema(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    rendered = render_schema()
    if "--write" in argv:
        SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
        SCHEMA_PATH.write_text(rendered, encoding="utf-8")
        print(f"wrote {SCHEMA_PATH}")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
