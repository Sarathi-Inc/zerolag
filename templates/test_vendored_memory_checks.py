"""The package's `app/memory_checks.py` is a copy of Zerolag's `memory/checks.py`; this keeps
them identical (the AST, ignoring the module docstring)."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COPY = ROOT / "templates/chat/skeleton/app/memory_checks.py"
ORIGINAL = ROOT / "services/zerolag/zerolag/memory/checks.py"


def _dump(path: Path) -> list[str]:
    body = ast.parse(path.read_text()).body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]  # the module docstring
    return [ast.dump(n) for n in body]


def test_memory_checks_match_zerolags() -> None:
    assert _dump(COPY) == _dump(ORIGINAL)


def test_the_drift_test_catches_a_change(tmp_path: Path) -> None:
    changed = tmp_path / "checks.py"
    changed.write_text(ORIGINAL.read_text().replace("{12,}", "{11,}", 1))
    assert _dump(changed) != _dump(ORIGINAL)


def test_the_docstring_is_ignored(tmp_path: Path) -> None:
    text = ORIGINAL.read_text()
    other = tmp_path / "checks.py"
    other.write_text('"""Another."""' + text[text.index('"""', 3) + 3 :])
    assert _dump(other) == _dump(ORIGINAL)
