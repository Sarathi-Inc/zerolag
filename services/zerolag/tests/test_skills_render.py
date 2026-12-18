"""Chat, io and task packages carry their skills (skills plan, Task 6)."""

import yaml
from test_generate_static import CASES, PROMPT, prd

from zerolag.generate import checks, templates
from zerolag.skills import tools as employee_skills
from zerolag.skills.library import SkillDoc
from zerolag.tools import skills_local


def _doc(name="lead-follow-up", version=3, files=None) -> SkillDoc:
    return SkillDoc(
        name=name,
        description=f"{name} desc",
        version=version,
        body=f"Body of {name} v{version}.",
        files=files if files is not None else {"references/tone.md": "Be warm."},
        source="yours",
    )


TASK = {
    "shape": "research",
    "limits": {"timeMinutes": 30, "toolCalls": 150, "costUsd": 2.0},
    "concurrency": 3,
    "itemConcurrency": 4,
    "summary": False,
}


def _render(template="chat", skills=(), **slots):
    p = prd(
        template=template, **({"task": TASK, "tools": ["web_search"]} if template == "task" else {})
    )
    return p, templates.render(
        p, {"prompt.md": PROMPT, "tests/cases.yaml": CASES} | slots, skills=skills
    )


def test_render_packs_pinned_versions() -> None:
    for template in ("chat", "io", "task"):
        _, files = _render(template, [_doc(), _doc("plain", 1, {})])
        assert files["skills/lead-follow-up/SKILL.md"] == "Body of lead-follow-up v3."
        assert files["skills/lead-follow-up/references/tone.md"] == "Be warm."
        assert files["skills/plain/SKILL.md"] == "Body of plain v1."
        data = yaml.safe_load(files["agent.yaml"])
        assert data["skills"] == [
            {"name": "lead-follow-up", "description": "lead-follow-up desc", "version": 3},
            {"name": "plain", "description": "plain desc", "version": 1},
        ]


def test_agents_without_skills_render_as_before() -> None:
    for template in ("chat", "io", "task"):
        _, files = _render(template)
        assert not any(p.startswith("skills/") for p in files)
        assert "skills" not in yaml.safe_load(files["agent.yaml"])


def test_static_checks_pass_with_skills() -> None:
    skills = [_doc()]
    p, files = _render("chat", skills)
    assert all(r.passed for r in checks.static(p, files, skills=skills))
    del files["skills/lead-follow-up/SKILL.md"]
    last = checks.static(p, files, skills=skills)[-1]
    assert not last.passed and "skills/lead-follow-up/SKILL.md" in last.detail


def test_standalone_files_keep_skills() -> None:
    skills = [_doc()]
    p = prd(tools=["knowledge_search"])
    built = templates.render(p, {"prompt.md": PROMPT, "tests/cases.yaml": CASES}, skills=skills)
    out = templates.standalone_files(p, built, skills=skills)
    assert out["skills/lead-follow-up/SKILL.md"] == "Body of lead-follow-up v3."
    assert yaml.safe_load(out["agent.yaml"])["skills"][0]["version"] == 3
    assert out["Dockerfile"] != built["Dockerfile"]  # still re-rendered for standalone use


def test_local_texts_match_the_employee_tools() -> None:
    assert skills_local.SKILL_RULE == employee_skills.SKILL_RULE
    assert skills_local.TOO_MANY == employee_skills.TOO_MANY
    assert skills_local.NOT_YOURS == employee_skills.NOT_YOURS
    assert skills_local.NOT_AVAILABLE == employee_skills.NOT_AVAILABLE
    assert skills_local.NO_FILE == employee_skills.NO_FILE
    assert skills_local.MAX_SKILL_CALLS == employee_skills.MAX_SKILL_CALLS
