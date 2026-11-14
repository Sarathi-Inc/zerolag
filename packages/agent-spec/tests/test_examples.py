"""The specs in examples/ are documentation; these tests keep them honest."""

import re
from pathlib import Path

import pytest

from agent_spec.validation import validate_file

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"
VALID = sorted(EXAMPLES.glob("*.yaml"))
INVALID = sorted((EXAMPLES / "invalid").glob("*.yaml"))


def expected_codes(path: Path) -> set[str]:
    match = re.search(r"^# expect: (.+)$", path.read_text(encoding="utf-8"), re.MULTILINE)
    assert match, f"{path.name} needs an '# expect: <codes>' header"
    return {code.strip() for code in match.group(1).split(",")}


def test_examples_exist():
    assert len(VALID) >= 3
    assert len(INVALID) >= 5


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_valid_example(path):
    report = validate_file(path)
    assert report.issues == [], [str(i) for i in report.issues]


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_invalid_example(path):
    report = validate_file(path)
    assert not report.ok
    missing = expected_codes(path) - report.codes()
    assert not missing, f"expected {missing}, got {[str(i) for i in report.issues]}"
