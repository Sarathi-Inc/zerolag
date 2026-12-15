"""The webhook signing in Zerolag and in the task template must stay the same text."""

import ast
from pathlib import Path

from zerolag.outside import webhooks

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "templates" / "task" / "skeleton" / "app" / "webhooks.py"


def _functions(path: Path, names: tuple[str, ...]) -> dict[str, str]:
    src = path.read_text()
    found = {}
    for node in ast.parse(src).body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            found[node.name] = ast.get_source_segment(src, node) or ""
    return found


def test_signing_functions_match_the_templates():
    names = ("_key", "sign")
    mine = _functions(Path(webhooks.__file__), names)
    theirs = _functions(TEMPLATE, names)
    assert set(mine) == set(theirs) == set(names)
    for name in names:
        assert mine[name] == theirs[name], f"{name} drifted from the template"
