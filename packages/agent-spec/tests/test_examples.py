"""The specs in examples/ are documentation; these tests keep them honest."""

import re
from pathlib import Path

import pytest

from agent_spec.catalog import load_catalog
from agent_spec.validation import validate_file

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "examples"
CATALOG = load_catalog(ROOT / "connectors" / "catalog", EXAMPLES / "catalog")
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
    report = validate_file(path, CATALOG)
    assert report.issues == [], [str(i) for i in report.issues]


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_invalid_example(path):
    report = validate_file(path, CATALOG)
    assert not report.ok
    missing = expected_codes(path) - report.codes()
    assert not missing, f"expected {missing}, got {[str(i) for i in report.issues]}"
