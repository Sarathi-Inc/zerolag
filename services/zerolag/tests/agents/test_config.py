"""An agent's rendered package read into one config."""

import copy

import pytest

from zerolag.agents import config as cfg
from zerolag.agents.version import RUNTIME_VERSION
from zerolag.builder.prd import PrdView
from zerolag.generate.templates import render

PRD = {
    "name": "Refund helper",
    "job": "Answers refund questions.",
    "template": "chat",
    "input": "A message",
    "output": "A short reply",
    "rules": ["Ask for the order number first"],
    "outOfScope": ["Legal advice"],
    "tone": "Warm",
    "examples": [{"input": "hi", "checks": ["greets"]}] * 3,
    "complexity": {"userFacing": True},
    "modelTier": {"tier": "small", "reason": "r", "modelId": "anthropic/claude-haiku-5-5"},
    "version": 3,
    "tools": ["web_search"],
}


def _files(**over):
    prd = PrdView.model_validate({**copy.deepcopy(PRD), **over})
    return render(prd, {"prompt.md": "You help.\nLearned rule.\n"})


def test_runtime_version():
    assert RUNTIME_VERSION == "agents-2"


def test_from_rendered_chat():
    files = _files(memory={"remember": ["preferences"], "retentionDays": 30})
    files["skills/x/SKILL.md"] = "# X"
    c = cfg.from_files(files)
    assert (c.template, c.name, c.model) == ("chat", "Refund helper", "anthropic/claude-haiku-5-5")
    assert c.prompt == "You help.\nLearned rule.\n"
    assert [t["name"] for t in c.tool_specs] == ["web_search"]
    assert c.output_format == "text" and c.output_schema is None
    assert c.memory == {"remember": ["preferences"], "retentionDays": 30}
    assert c.skills == {"skills/x/SKILL.md": "# X"}
    assert c.plan_version == 3 and c.job == "Answers refund questions."


def test_from_rendered_io_json():
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    c = cfg.from_files(_files(template="io", outputFormat="json", outputSchema=schema))
    assert c.template == "io" and c.output_format == "json" and c.output_schema == schema
    assert c.memory is None


def test_unknown_template_refused():
    files = _files()
    files["agent.yaml"] = files["agent.yaml"].replace("template: chat@", "template: other@")
    with pytest.raises(ValueError):
        cfg.from_files(files)
    with pytest.raises(ValueError):
        cfg.from_files({"prompt.md": "x"})
    assert cfg.is_native_template("io") and not cfg.is_native_template("task")


async def test_for_build_is_cached(app, monkeypatch):
    calls = []
    packages = {"b1": _files(), "b2": _files(name="Other")}

    async def fake(db, build_id):
        calls.append(build_id)
        return packages[build_id]

    monkeypatch.setattr(cfg.images, "package_files", fake)
    a = await cfg.for_build(app, "b1")
    assert await cfg.for_build(app, "b1") is a
    assert calls == ["b1"]
    assert (await cfg.for_build(app, "b2")).name == "Other"
    assert app.state.agent_configs.keys() >= {"b1", "b2"}
