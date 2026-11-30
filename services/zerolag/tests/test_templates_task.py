"""Rendering `task` packages, and the 1.0 template versions."""

import asyncio
import copy
import dataclasses
import importlib
import importlib.util
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from dbos import DBOS
from test_generate_static import CASES, PRD, PROMPT

from zerolag.builder.prd import PrdView
from zerolag.config import REPO_ROOT
from zerolag.generate import templates
from zerolag.models_catalog.catalog import Catalog

TASK = {
    "shape": "research",
    "limits": {"timeMinutes": 30, "toolCalls": 150, "costUsd": 2.0},
    "concurrency": 3,
    "itemConcurrency": 4,
    "summary": False,
}


def _prd(template: str, **over: Any) -> PrdView:
    data = {**copy.deepcopy(PRD), "template": template, **over}
    if template == "task":
        data["task"] = TASK
        data["tools"] = ["web_search"]
    return PrdView.model_validate(data)


def _write(files: dict[str, str], dest: Path) -> Path:
    for path, text in files.items():
        (dest / path).parent.mkdir(parents=True, exist_ok=True)
        (dest / path).write_text(text)
    return dest


def test_renders_a_task_package(tmp_path: Path) -> None:
    files = templates.render(
        _prd("task"), {"prompt.md": PROMPT, "tests/cases.yaml": CASES}, build_id="b-123"
    )
    assert "app/durable.py" in files
    spec = yaml.safe_load(files["agent.yaml"])
    price = Catalog.load(REPO_ROOT / "config" / "models.yaml").get("anthropic/claude-haiku-5-5")
    assert price is not None
    assert spec["template"] == "task@1.0"
    assert spec["build"] == "b-123"
    assert spec["prices"] == {
        "input_per_mtok": float(price.input_per_mtok),
        "output_per_mtok": float(price.output_per_mtok),
    }
    assert spec["task"] == {
        "shape": "research",
        "output": "text",
        "limits": {"time_minutes": 30, "tool_calls": 150, "cost_usd": 2.0},
        "concurrency": 3,
        "item_concurrency": 4,
        "summary": False,
    }
    pkg = _write(files, tmp_path)
    name = f"agent_{uuid.uuid4().hex}"
    DBOS.destroy(destroy_registry=True)
    try:
        init = pkg / "app" / "__init__.py"
        spec_ = importlib.util.spec_from_file_location(
            name, init, submodule_search_locations=[str(init.parent)]
        )
        assert spec_ and spec_.loader
        module = importlib.util.module_from_spec(spec_)
        sys.modules[name] = module
        spec_.loader.exec_module(module)
        main = importlib.import_module(f"{name}.main")
        settings = main.Settings(
            model="anthropic/claude-haiku-5-5",
            model_api_key="k",
            model_base_url="http://gateway.test/gateway",
            agent_api_key="a" * 32,
            database_url=f"sqlite+aiosqlite:///{pkg / 'runs.db'}",
        )
        app = main.create_app(settings)

        async def go() -> int:
            async with (
                app.router.lifespan_context(app),
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app), base_url="http://agent.test"
                ) as c,
            ):
                return (await c.get("/health")).status_code

        assert asyncio.run(go()) == 200
    finally:
        DBOS.destroy(destroy_registry=True)
        for key in [k for k in sys.modules if k == name or k.startswith(f"{name}.")]:
            del sys.modules[key]


def test_prices_come_from_the_given_catalog() -> None:
    base = Catalog.load(REPO_ROOT / "config" / "models.yaml")
    model = base.get("anthropic/claude-haiku-5-5")
    assert model is not None
    custom = Catalog(
        [dataclasses.replace(model, input_per_mtok=Decimal(7), output_per_mtok=Decimal(9))],
        base.providers,
    )
    files = templates.render(
        _prd("task"), {"prompt.md": PROMPT, "tests/cases.yaml": CASES}, catalog=custom
    )
    assert yaml.safe_load(files["agent.yaml"])["prices"] == {
        "input_per_mtok": 7.0,
        "output_per_mtok": 9.0,
    }


def test_default_build_id_and_unknown_model_prices() -> None:
    ctx = templates.context(_prd("chat"))
    assert ctx["build"] == "local"
    other = _prd("chat", modelTier={"tier": "small", "reason": "r", "modelId": "nope/none"})
    assert templates.context(other)["model_prices"] is None


@pytest.mark.parametrize("template", ["chat", "io"])
def test_chat_and_io_stamp_1_0(template: str) -> None:
    files = templates.render(_prd(template), {"prompt.md": PROMPT, "tests/cases.yaml": CASES})
    assert yaml.safe_load(files["agent.yaml"])["template"] == f"{template}@1.0"
    assert templates.template_version(template) == "1.0"


def test_stamp_version_reads_old_stamps() -> None:
    assert templates.stamp_version("chat@1") == "1.0"
    assert templates.stamp_version("io@1.0") == "1.0"
    assert templates.stamp_version("task@1.0") == "1.0"
