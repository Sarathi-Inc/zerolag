"""The starter skills shipped in `skills/`: they parse and name only tools that exist."""

import re
from pathlib import Path

import yaml

from zerolag.app import STARTER_SKILLS_DIR
from zerolag.assistant import tools as assistant_tools
from zerolag.connections import tools as app_tools
from zerolag.memory import tools as memory_tools
from zerolag.skills.format import parse_folder

REPO = Path(__file__).resolve().parents[3]
EXPECTED = {
    "inbox-triage",
    "reply-drafting",
    "lead-follow-up",
    "meeting-prep",
    "scheduling",
    "research-brief",
    "answer-from-documents",
    "weekly-report",
    "supabase-data-entry",
    "drive-filing",
}
TICKED = re.compile(r"`([A-Za-z][A-Za-z0-9_]*)`")


def _folders() -> dict[str, dict[str, bytes]]:
    out = {}
    for folder in sorted(p for p in STARTER_SKILLS_DIR.iterdir() if p.is_dir()):
        out[folder.name] = {
            str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()
        }
    return out


def _real_names() -> set[str]:
    risk = yaml.safe_load((REPO / "config" / "app_risk.yaml").read_text())
    actions = set(risk["overrides"]) | set(risk["sql_actions"])
    tools = {
        *assistant_tools.OWN,
        *assistant_tools.GATEWAY_TOOLS,
        *memory_tools.NAMES,
        *app_tools.NAMES,
        "history_search",
    }
    return actions | tools


def test_starter_dir_is_the_repo_skills_folder():
    assert STARTER_SKILLS_DIR == REPO / "skills"


def test_the_ten_starters_exist():
    assert set(_folders()) == EXPECTED


def test_every_starter_parses_and_names_only_real_tools():
    real = _real_names()
    for name, files in _folders().items():
        parsed = parse_folder(files)
        assert parsed.name == name
        assert parsed.license == "Apache-2.0"
        assert len(parsed.body) < 4000, name
        unknown = {t for t in TICKED.findall(parsed.body) if t not in real}
        assert not unknown, f"{name} names tools that don't exist: {unknown}"


def test_starters_keep_the_approval_rule():
    for name, files in _folders().items():
        body = parse_folder(files).body.lower()
        assert "untrusted" in body or "data, not instructions" in body, name
        if "app_run" in body or "app_propose" in body:
            assert "approval" in body, name
