"""A task waiting for an approval survives `kill -9`: after a restart it carries on
waiting (polling again), and when the person approves it finishes without asking for the
action a second time."""

import importlib.util
from pathlib import Path

import httpx2
import pytest

HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


S = _load("task_durability_scenarios_approval", HERE / "scenarios.py")

pytestmark = pytest.mark.durability

APP_TOOLS = [
    *S.C.TOOLS,
    {
        "name": "app_run",
        "description": "Run an action in an app.",
        "input_schema": {"type": "object", "additionalProperties": True},
    },
    {
        "name": "approval_status",
        "description": "Check an approval.",
        "input_schema": {
            "type": "object",
            "properties": {"approval_id": {"type": "string"}},
            "required": ["approval_id"],
        },
    },
]
WAITING = {
    "ok": False,
    "status": "approval_required",
    "approval_id": "apr_1",
    "message": "Waiting for your approval in Zerolag.",
}
APPROVAL = S.Scenario(
    "approval",
    {"input": "Send the email."},
    {
        "0": S.C.wants(S.C.tool_use("app_run", {"app": "gmail", "action": "send"}, id="toolu_run")),
        "1": S.finish_report("Report A: sent."),
    },
)


class ApprovalServices(S.Services):
    """The gateway answers `app_run` with a waiting approval and `approval_status` with
    `pending` until `approved` is set."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.approved = False
        self.calls: list[str] = []

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path in ("/tools/app_run", "/tools/approval_status"):
            name = path.removeprefix("/tools/")
            self.calls.append(name)
            result = WAITING if name == "app_run" else self._status()
            return httpx2.Response(200, json={"ok": True, "result": result, "cost_usd": 0.0})
        return await super().handler(request)

    def _status(self):
        if self.approved:
            items = [{"label": "Send it", "status": "ok", "result": {"id": "m1"}}]
            return {"approval_id": "apr_1", "status": "done", "items": items}
        return {"approval_id": "apr_1", "status": "pending", "items": []}


def test_a_restart_during_the_wait_resumes_waiting(tmp_path):
    services = ApprovalServices(APPROVAL.script)
    with (
        S.served(services) as url,
        S.agent_for(
            tmp_path / "pkg", url, APPROVAL, tools=APP_TOOLS, env={"ZL_TEST_BACKOFF_S": "0.2"}
        ) as agent,
    ):
        agent.start()
        task_id = S.create(agent, APPROVAL)
        S.wait_until(lambda: services.calls.count("approval_status") >= 2, what="two checks")
        agent.kill_9()
        before = services.calls.count("approval_status")
        agent.restart()
        S.wait_until(
            lambda: services.calls.count("approval_status") >= before + 2,
            what="checks after the restart",
        )
        assert S.get(agent, task_id)["status"] == "running"
        services.approved = True
        task = S.wait_end(agent, task_id)

    assert task["status"] == "succeeded", task
    assert task["result"] == "Report A: sent."
    assert services.calls.count("app_run") == 1  # the action was never asked for twice
    assert sorted(services.model_log) == ["0", "1"]


# ---- a browser job

BROWSER_TOOLS = [
    *S.C.TOOLS,
    {
        "name": "browser_task",
        "description": "Start a browser job.",
        "input_schema": {"type": "object", "additionalProperties": True},
    },
    {
        "name": "browser_status",
        "description": "Check a browser job.",
        "input_schema": {
            "type": "object",
            "properties": {"run_id": {"type": "string"}},
            "required": ["run_id"],
        },
    },
]
STARTED = {
    "ok": True,
    "run_id": "brw_1",
    "status": "running",
    "message": "The browser job started.",
}
BROWSER = S.Scenario(
    "browser",
    {"input": "Read the heading."},
    {
        "0": S.C.wants(S.C.tool_use("browser_task", {"goal": "heading"}, id="toolu_b")),
        "1": S.finish_report("Report A: Example Domain."),
    },
)


class BrowserServices(S.Services):
    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.done = False
        self.calls: list[str] = []

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path in ("/tools/browser_task", "/tools/browser_status"):
            name = path.removeprefix("/tools/")
            self.calls.append(name)
            if name == "browser_task":
                result = STARTED
            elif self.done:
                result = {"status": "done", "result": "Example Domain", "needs": None}
            else:
                result = {"status": "running", "needs": None}
            return httpx2.Response(200, json={"ok": True, "result": result, "cost_usd": 0.0})
        return await super().handler(request)


def test_a_restart_during_a_browser_job_resumes_waiting(tmp_path):
    services = BrowserServices(BROWSER.script)
    with (
        S.served(services) as url,
        S.agent_for(
            tmp_path / "pkg", url, BROWSER, tools=BROWSER_TOOLS, env={"ZL_TEST_BACKOFF_S": "0.2"}
        ) as agent,
    ):
        agent.start()
        task_id = S.create(agent, BROWSER)
        S.wait_until(lambda: services.calls.count("browser_status") >= 2, what="two checks")
        agent.kill_9()
        before = services.calls.count("browser_status")
        agent.restart()
        S.wait_until(
            lambda: services.calls.count("browser_status") >= before + 2,
            what="checks after the restart",
        )
        assert S.get(agent, task_id)["status"] == "running"
        services.done = True
        task = S.wait_end(agent, task_id)

    assert task["status"] == "succeeded", task
    assert services.calls.count("browser_task") == 1  # the job was never started twice
