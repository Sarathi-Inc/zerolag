"""A task package read into an AgentConfig and served inside Zerolag: a port of
`templates/task/tests/test_scaffold.py`. The template's container settings (`app_version`,
`dbos_url`, `database_url`) and its "only durable modules import dbos" rule have no
counterpart here (one DBOS, Zerolag's; the surfaces' own check is in test_mcp_a2a); what
remains is the rendered agent.yaml, its task section read and checked as the template's
`Settings.task` did, and the app answering /health."""

import copy
import dataclasses

import httpx2
import pytest
import yaml

from agents.fakes import PRD, PROMPT, TOOLS
from agents.task.served import served
from zerolag.agents import config as cfg
from zerolag.agents.task.settings import TaskSpec
from zerolag.builder.prd import PrdView
from zerolag.generate.templates import render
from zerolag.skills.library import SkillDoc

TASK_PRD = {
    **PRD,
    "template": "task",
    "tools": ["web_search", "read_page"],
    "task": {
        "shape": "research",
        "limits": {"timeMinutes": 30, "toolCalls": 150, "costUsd": 2.0},
        "concurrency": 3,
        "itemConcurrency": 4,
        "summary": False,
    },
}


def files(skills=(), **over):
    prd = PrdView.model_validate({**copy.deepcopy(TASK_PRD), **over})
    return render(prd, {"prompt.md": PROMPT}, skills=list(skills))


def with_task(found: dict[str, str], **changes) -> dict[str, str]:
    spec = yaml.safe_load(found["agent.yaml"])
    spec["task"].update(changes)
    return {**found, "agent.yaml": yaml.safe_dump(spec)}


def with_limit(found: dict[str, str], key: str, value) -> dict[str, str]:
    spec = yaml.safe_load(found["agent.yaml"])
    spec["task"]["limits"][key] = value
    return {**found, "agent.yaml": yaml.safe_dump(spec)}


def test_agent_yaml_has_task_section():
    spec = yaml.safe_load(files()["agent.yaml"])
    assert spec["template"] == "task@1.0"
    assert spec["task"]["shape"] == "research"
    assert spec["task"]["limits"] == {"time_minutes": 30, "tool_calls": 150, "cost_usd": 2.0}
    # Zerolag renders the model's prices in (the template's local render had none)
    assert set(spec["prices"]) == {"input_per_mtok", "output_per_mtok"}


def test_from_files_reads_the_task_section():
    c = cfg.from_files(files())
    assert c.template == "task" and c.name == PRD["name"] and c.prompt == PROMPT
    task = c.task
    assert isinstance(task, TaskSpec)
    assert (task.shape, task.output, task.concurrency, task.item_concurrency) == (
        "research",
        "text",
        3,
        4,
    )
    assert task.limits.time_s == 1800 and task.limits.cost_usd == 2.0
    assert task.summary is False
    assert task.prices == yaml.safe_load(files()["agent.yaml"])["prices"]


def test_from_files_reads_a_batch_with_json_output():
    found = with_task(files(), shape="batch", output="json", concurrency=5, item_concurrency=2)
    c = cfg.from_files(found)
    assert (c.task.shape, c.task.output, c.task.concurrency, c.task.item_concurrency) == (
        "batch",
        "json",
        5,
        2,
    )


def test_chat_and_io_have_no_task_section():
    chat = cfg.from_files(render(PrdView.model_validate(PRD), {"prompt.md": PROMPT}))
    assert chat.task is None


def test_task_limits_and_concurrency_are_checked():
    """As the template's `Settings.task`: the sentence says what is wrong."""
    for key, value in [("time_minutes", 241), ("tool_calls", 1001), ("cost_usd", 20.5)]:
        with pytest.raises(ValueError, match="can't raise"):
            cfg.from_files(with_limit(files(), key, value))
    for key, value in [("concurrency", 11), ("item_concurrency", 9), ("concurrency", 0)]:
        with pytest.raises(ValueError, match="between"):
            cfg.from_files(with_task(files(), **{key: value}))


def test_task_runs_inside_zerolag_everywhere():
    """Task packages are read (`NATIVE_TEMPLATES`), and deployed, tried and checked inside
    Zerolag since plan 2 (Tasks 9-11)."""
    assert cfg.NATIVE_TEMPLATES == ("chat", "io", "task")
    assert cfg.is_native_template("task")
    assert cfg.tried_natively("task") and cfg.deploys_natively("task")


async def test_renders_and_serves_health(running):
    skill = SkillDoc(
        name="report-style", description="d", version=1, body="b", files={}, source="own"
    )
    config = dataclasses.replace(cfg.from_files(files([skill])), tool_specs=tuple(TOOLS))
    async with served(running, config=config) as s:
        async with httpx2.AsyncClient(base_url=str(s.client.base_url)) as bare:
            r = await bare.get("/health")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}


def test_a_task_section_of_the_wrong_kind_is_unreadable():
    """Never a Python message (or an AttributeError the callers don't catch)."""
    unreadable = "This agent's package can't be read."
    base = yaml.safe_load(files()["agent.yaml"])
    for task in (
        "not a mapping",
        ["a"],
        {"concurrency": "abc"},
        {"limits": [1]},
        {"limits": {"time_minutes": "abc"}},
        {"item_concurrency": [2]},
        {"concurrency": True},
    ):
        spec = {**base, "task": task}
        with pytest.raises(ValueError) as e:
            cfg.from_files({**files(), "agent.yaml": yaml.safe_dump(spec)})
        assert str(e.value) == unreadable, task
    spec = {**base, "output": "text"}
    with pytest.raises(ValueError) as e:
        cfg.from_files({**files(), "agent.yaml": yaml.safe_dump(spec)})
    assert str(e.value) == unreadable
