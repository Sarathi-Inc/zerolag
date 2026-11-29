import copy
import importlib.util
import re
from pathlib import Path

import httpx2
import pytest
import yaml


def _shared():
    """templates/conftest.py's helpers (conftest isn't importable by name here)."""
    path = Path(__file__).resolve().parents[2] / "conftest.py"
    spec = importlib.util.spec_from_file_location("templates_conftest_task", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_c = _shared()
AGENT_KEY, PROMPT, TASK_PRD, import_main, render = (
    _c.AGENT_KEY,
    _c.PROMPT,
    _c.TASK_PRD,
    _c.import_main,
    _c.render,
)


def build(tmp_path, **extra):
    return render("task", copy.deepcopy(TASK_PRD), {"prompt.md": PROMPT}, tmp_path, extra=extra)


def settings(main, package, **kw):
    return main.Settings(
        **{"agent_api_key": AGENT_KEY, "model_api_key": "k", "root": package, **kw}
    )


async def test_renders_and_serves_health(tmp_path):
    package = build(tmp_path)
    main = import_main(package)
    app = main.create_app(settings(main, package))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://agent.test"
    ) as client:
        r = await client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_agent_yaml_has_task_section(tmp_path):
    spec = yaml.safe_load((build(tmp_path) / "agent.yaml").read_text())
    assert spec["template"] == "task@1.0"
    assert spec["task"]["shape"] == "research"
    assert spec["task"]["limits"] == {"time_minutes": 30, "tool_calls": 150, "cost_usd": 2.0}
    assert spec["build"] == "local"
    assert spec["prices"] is None


def test_app_version(tmp_path):
    package = build(tmp_path)
    main = import_main(package)
    assert settings(main, package).app_version == "task@1.0+local"
    other = build(tmp_path / "b", build="bld_x")
    main2 = import_main(other)
    assert settings(main2, other).app_version == "task@1.0+bld_x"


def test_dbos_url_follows_database_url(tmp_path):
    package = build(tmp_path)
    main = import_main(package)
    s = settings(main, package)
    assert s.dbos_url.endswith("/data/dbos.sqlite")
    assert s.database_url.endswith("/data/tasks.db")
    pg = settings(main, package, database_url="postgres://u:p@h/db")
    assert pg.dbos_url == "postgresql://u:p@h/db"
    assert pg.database_url == "postgresql+asyncpg://u:p@h/db"


def test_settings_task_reads_and_validates_limits(tmp_path):
    package = build(tmp_path)
    main = import_main(package)
    task = settings(main, package).task
    assert (task.shape, task.output, task.concurrency, task.item_concurrency) == (
        "research",
        "text",
        3,
        4,
    )
    assert task.limits.time_s == 1800 and task.limits.cost_usd == 2.0
    for key, value in [
        ("time_minutes", 241),
        ("tool_calls", 1001),
        ("cost_usd", 20.5),
    ]:
        spec = yaml.safe_load((package / "agent.yaml").read_text())
        spec["task"]["limits"][key] = value
        with pytest.raises(ValueError, match="can't raise"):
            settings(main, package, spec=spec)
    for key, value in [("concurrency", 11), ("item_concurrency", 9), ("concurrency", 0)]:
        spec = yaml.safe_load((package / "agent.yaml").read_text())
        spec["task"][key] = value
        with pytest.raises(ValueError, match="between"):
            settings(main, package, spec=spec)


def test_only_durable_modules_import_dbos(tmp_path):
    package = build(tmp_path)
    offenders = [
        p.name
        for p in (package / "app").rglob("*.py")
        if re.search(r"^\s*(import dbos|from dbos)", p.read_text(), re.MULTILINE)
        and p.name not in {"durable.py", "workflows.py"}
    ]
    assert offenders == []
