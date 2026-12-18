"""Static checks 1-4 on a rendered package (design 5.5). Status is computed here, not by the
model."""

import ast
import re
from collections.abc import Sequence
from typing import Any

import yaml
from pydantic import BaseModel

from zerolag.builder.prd import PrdView
from zerolag.employees.plan import never_employee
from zerolag.generate import templates
from zerolag.generate.cases import parse_cases
from zerolag.skills.library import SkillDoc

PLACEHOLDER = re.compile(
    r"\b(?:TODO|FIXME)\b|lorem\s+ipsum|\[\s*(?:placeholder|insert|your)[^\]]*\]"
    r"|\{\{.*?\}\}|<\s*insert\b[^>]*>",
    re.IGNORECASE,
)
PROMPT_MAX = 8000

CHECK_NAMES = (
    "The plan file is valid and matches the plan",
    "The instructions are complete",
    "The test cases cover every example",
    "The package builds",
)


class CheckResult(BaseModel):
    name: str
    passed: bool
    detail: str = ""


def _agent_yaml(prd: PrdView, files: dict[str, str]) -> str:
    try:
        data = yaml.safe_load(files.get("agent.yaml", ""))
    except yaml.YAMLError:
        return "agent.yaml is not valid YAML"
    if not isinstance(data, dict):
        return "agent.yaml is missing or empty"
    expected: dict[str, Any] = {
        "name": prd.name,
        "model": prd.model_tier.model_id,
        "job": prd.job,
        "rules": prd.rules,
        "out_of_scope": prd.out_of_scope,
        "tone": prd.tone,
        "plan_version": prd.version,
    }
    for key, want in expected.items():
        if data.get(key) != want:
            return f"agent.yaml '{key}' doesn't match the approved plan"
    if not str(data.get("template", "")).startswith(f"{never_employee(prd.template)}@"):
        return "agent.yaml uses a different template than the plan"
    if (data.get("output") or {}).get("format") != prd.output_format:
        return "agent.yaml's output format doesn't match the plan"
    # Absent or empty both mean no tools; otherwise exactly the plan's, from the registry.
    if (data.get("tools") or []) != templates.tool_specs(list(prd.tools)):
        return "agent.yaml 'tools' doesn't match the approved plan"
    return ""


def _prompt(files: dict[str, str]) -> str:
    text = files.get("prompt.md", "")
    if not text.strip():
        return "prompt.md is missing or empty"
    if len(text) > PROMPT_MAX:
        return f"prompt.md is {len(text)} characters; the limit is {PROMPT_MAX}"
    if m := PLACEHOLDER.search(text):
        return f"prompt.md still contains placeholder text ('{m.group(0)}')"
    return ""


def _cases(prd: PrdView, files: dict[str, str]) -> str:
    text = files.get("tests/cases.yaml")
    if text is None or not text.strip():
        return "tests/cases.yaml is missing or empty"
    try:
        template = never_employee(prd.template)
        cases = parse_cases(text, tools=prd.tools, template=template, task=prd.task)
    except ValueError as e:
        return str(e)
    want = len(prd.examples)
    if len(cases) != want:
        return f"There are {len(cases)} test cases but the plan has {want} examples"
    indexes = sorted(c.example for c in cases)
    if indexes != list(range(want)):
        missing = sorted(set(range(want)) - set(indexes))
        if missing:
            return "No test case for example " + ", ".join(str(i + 1) for i in missing)
        return "Each example needs exactly one test case"
    return ""


def _builds(prd: PrdView, files: dict[str, str], skills: Sequence[SkillDoc] = ()) -> str:
    try:
        expected = templates.render(prd, {}, skills=skills)
    except Exception as e:  # noqa: BLE001 - any render failure is a failed check
        return f"The template didn't render: {e}"
    missing = sorted(p for p in expected if p not in files)
    if missing:
        return f"Missing files: {', '.join(missing)}"
    for path, text in files.items():
        if path.endswith(".py"):
            try:
                ast.parse(text)
            except SyntaxError:
                return f"{path} isn't valid Python"
    return ""


def static(
    prd: PrdView, files: dict[str, str], skills: Sequence[SkillDoc] = ()
) -> list[CheckResult]:
    """`skills`: the plan's pinned skills, so the package is compared with a render that has
    them."""
    never_employee(prd.template)  # raised here, not swallowed as a failed render below
    details = [
        _agent_yaml(prd, files),
        _prompt(files),
        _cases(prd, files),
        _builds(prd, files, skills),
    ]
    return [
        CheckResult(name=n, passed=not d, detail=d)
        for n, d in zip(CHECK_NAMES, details, strict=True)
    ]
