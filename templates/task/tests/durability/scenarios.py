"""Scripted tasks for the durability suite (test_kill_points.py, test_replay_corpus.py) and
the corpus recorder (record_corpus.py).

One local server, `Services`, stands in for everything outside the agent:
- the model: each Messages call is answered from a script keyed by the turn it is for
  (`model_key`: the number of tool exchanges in the context, the batch item's text, or
  `finalise` for the call with no tools), so a run, a re-run and a replay get the same
  answers. Every call's key is logged in `model_log`.
- the tool gateway: every scripted tool call searches for its own step's name (`R1`,
  `B-gamma`), so `tool_log` counts how many times each tool step really called the tool.
- a webhook receiver (`/hook`): answers `hook_statuses` in turn and logs each request's
  `webhook-id` with the status it answered.

A hold (`hold_model`, `hold_tool`, `hold_hook`) keeps the first request for that key
waiting until `release()`: `wait_held()` returns once it arrived, which is the moment a
test kills the agent (never a fixed sleep).

Each agent process runs one scenario's task; `Scenario.body` is its `POST /v1/tasks`.
"""

import asyncio
import importlib.util
import json
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2

HERE = Path(__file__).resolve().parent
TERMINAL = ("succeeded", "failed", "cancelled", "stopped", "interrupted")
HOOK_URL = "https://hooks.example.com/hook"
WEBHOOK_SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


H = _load("task_durability_harness_scenarios", HERE / "harness.py")
C = H._conftest()


# ---- the scripts


def search(query: str) -> dict[str, Any]:
    return C.wants(C.tool_use("web_search", {"query": query}, id=f"toolu_{query}"))


def finish_report(report: str) -> dict[str, Any]:
    return C.wants(C.tool_use("finish", {"report": report}, id="toolu_finish"))


def finish_item(result: str) -> dict[str, Any]:
    return C.wants(C.tool_use("finish", {"result": result}, id="toolu_finish"))


@dataclass(frozen=True)
class Scenario:
    name: str
    body: dict[str, Any]
    script: dict[str, Any]  # model_key -> reply
    status: str = "succeeded"  # how an uninterrupted run ends
    spec_task: dict[str, Any] = field(default_factory=dict)  # agent.yaml `task:` changes


REPORT_R = "# Report R\n\nAll three sources agree.\n\n## Sources\n\n- https://r.example"
RESEARCH = Scenario(
    "research",
    {"input": "Research scenario R."},
    {"0": search("R0"), "1": search("R1"), "2": search("R2"), "3": finish_report(REPORT_R)},
)
# a limit of 2 tool calls: turn 2 finds it reached, so `research_finalise` asks for the result
FINALISE = Scenario(
    "finalise",
    {"input": "Research scenario F.", "limits": {"tool_calls": 2}},
    {"0": search("F0"), "1": search("F1"), "2": search("F2"), "finalise": "Partial report F."},
    status="stopped",
)
ITEMS = ["alpha", "beta", "gamma", "delta"]
BATCH = Scenario(
    "batch",
    {"items": ITEMS, "instruction": "Look each one up."},
    {
        **{f"{item}:0": search(f"B-{item}") for item in ITEMS},
        **{f"{item}:1": finish_item(f"Result for {item}.") for item in ITEMS},
    },
    spec_task={"shape": "batch", "item_concurrency": 1},  # one item at a time
)
WEBHOOK = Scenario(
    "webhook",
    {"input": "Research scenario W.", "webhook_url": HOOK_URL},
    {"0": finish_report("Report W.")},
)
CANCEL = Scenario(
    "cancel",
    {"input": "Research scenario C."},
    {"0": search("C0"), "1": search("C1"), "2": search("C2"), "3": finish_report("C.")},
)
SCENARIOS = {s.name: s for s in (RESEARCH, FINALISE, BATCH, WEBHOOK, CANCEL)}


def model_key(body: dict[str, Any]) -> str:
    """Which turn a Messages call is for: `finalise` (offered no tools), else the number
    of tool exchanges in its context, after `{item}:` for a batch item."""
    if not body.get("tools"):
        return "finalise"
    first = body["messages"][0]["content"]
    text = first if isinstance(first, str) else " ".join(b.get("text", "") for b in first)
    turn = sum(1 for m in body["messages"] if m["role"] == "assistant")
    marker = "## The item\n\n"
    if marker in text:
        return f"{text.split(marker, 1)[1].strip()}:{turn}"
    return str(turn)


# ---- the fake services


class Services:
    def __init__(
        self,
        script: dict[str, Any],
        *,
        hold_model: str | None = None,
        hold_tool: str | None = None,
        hold_hook: bool = False,
        hook_statuses: tuple[int, ...] = (200,),
    ) -> None:
        self.script = script
        self.model_log: list[str] = []
        self.tool_log: list[str] = []
        self.hook_log: list[dict[str, Any]] = []  # {"id": webhook-id, "status": answered}
        self.hook_statuses = hook_statuses
        self.held = threading.Event()
        self._released = threading.Event()
        self._holds: dict[str, str | None] = {
            "model": hold_model,
            "tool": hold_tool,
            "hook": "1" if hold_hook else None,
        }
        self.model = C.FakeModel(respond=self._reply)
        self.gateway = C.FakeGateway()

    def _reply(self, body: dict[str, Any]) -> Any:
        key = model_key(body)
        return self.script.get(key, f"Nothing scripted for turn {key}.")

    async def _hold(self, kind: str, key: str) -> bool:
        if self._holds[kind] != key:
            return False
        self._holds[kind] = None  # the first request only: a re-run isn't held
        self.held.set()
        while not self._released.is_set():
            await asyncio.sleep(0.02)
        return True

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path.startswith("/tools/"):
            query = str(json.loads(request.content or b"{}").get("query", ""))
            self.tool_log.append(query)
            await self._hold("tool", query)
            return await self.gateway.handler(request)
        if path == "/hook":
            entry: dict[str, Any] = {"id": request.headers.get("webhook-id"), "status": None}
            self.hook_log.append(entry)
            if await self._hold("hook", str(len(self.hook_log))):
                entry["status"] = 503  # held until the agent was killed: never a 2xx
            else:
                answered = sum(1 for e in self.hook_log if e["status"] is not None)
                entry["status"] = self.hook_statuses[min(answered, len(self.hook_statuses) - 1)]
            return httpx2.Response(entry["status"])
        self.model_log.append(model_key(json.loads(request.content)))
        await self._hold("model", self.model_log[-1])
        return await self.model.handler(request)

    def wait_held(self, timeout: float = 30) -> None:
        if not self.held.wait(timeout):
            raise AssertionError("the request to hold never arrived")

    def release(self) -> None:
        self._released.set()

    def twoxx(self) -> list[dict[str, Any]]:
        return [e for e in self.hook_log if e["status"] is not None and 200 <= e["status"] < 300]


def served(services: Services, host: str = "127.0.0.1") -> Any:
    """`with served(services) as url:` serves them on a local port (`host` `0.0.0.0` to be
    reached from a container)."""
    return H.FakeModelServer(services, host)


# ---- driving an agent


def agent_for(
    dest: Path,
    url: str,
    scenario: Scenario,
    *,
    database_url: str = "",
    env: dict[str, str] | None = None,
    tools: list[dict[str, Any]] | None = None,
) -> Any:
    """A rendered agent (not started) for `scenario`, its model, tools and webhooks all
    pointed at `url`."""
    agent = H.AgentProcess.build(
        dest,
        model_url=url,
        database_url=database_url,
        tools=tools or C.TOOLS,
        env={"WEBHOOK_SECRET": WEBHOOK_SECRET, "ZL_TEST_WEBHOOK_TO": url, **(env or {})},
    )
    if scenario.spec_task:
        agent.edit_spec(lambda s: s["task"].update(scenario.spec_task))
    return agent


def create(agent: Any, scenario: Scenario) -> str:
    r = agent.request("POST", "/v1/tasks", json=scenario.body)
    assert r.status_code == 202, r.text
    return r.json()["id"]


def get(agent: Any, task_id: str) -> dict[str, Any]:
    r = agent.request("GET", f"/v1/tasks/{task_id}")
    assert r.status_code == 200, r.text
    return r.json()


def items(agent: Any, task_id: str) -> list[dict[str, Any]]:
    r = agent.request("GET", f"/v1/tasks/{task_id}/items", params={"limit": 100})
    return [{k: i[k] for k in ("index", "status", "result", "error")} for i in r.json()["items"]]


def wait_until(check: Any, timeout: float = 30, what: str = "the condition") -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def wait_end(agent: Any, task_id: str, timeout: float = 45) -> dict[str, Any]:
    """The task once it ended and its final `status` event is written."""

    def ended() -> dict[str, Any] | None:
        t = agent.request("GET", f"/_test/tasks/{task_id}").json()
        if t["status"] not in TERMINAL:
            return None
        final = [e for e in t["events"] if e["type"] == "status"]
        if final and final[-1]["data"].get("status") == t["status"]:
            return get(agent, task_id)
        return None

    try:
        return wait_until(ended, timeout, "the task to end")
    except AssertionError:
        raise AssertionError(f"the task didn't end:\n{agent.log()[-4000:]}") from None


def outcome(agent: Any, task_id: str, scenario: Scenario) -> dict[str, Any]:
    """What must match between runs: status, error, result (and each item's)."""
    task = wait_end(agent, task_id)
    out = {"status": task["status"], "error": task["error"], "result": task["result"]}
    if scenario.spec_task.get("shape") == "batch":
        out["items"] = items(agent, task_id)
    return out


def run_uninterrupted(dest: Path, scenario: Scenario) -> dict[str, Any]:
    services = Services(scenario.script)
    with served(services) as url, agent_for(dest, url, scenario) as agent:
        agent.start()
        return outcome(agent, create(agent, scenario), scenario)


def check_counts(
    log: list[str], expected: set[str], finished: set[str], *, label: str
) -> Counter[str]:
    """Every expected call made; those finished before the kill exactly once; any other at
    most twice (the one in flight), and at most one of them twice."""
    counts = Counter(log)
    assert set(counts) == expected, (label, counts)
    for key in finished:
        assert counts[key] == 1, (label, key, counts)
    assert all(n <= 2 for n in counts.values()), (label, counts)
    assert sum(1 for n in counts.values() if n == 2) <= 1, (label, counts)
    return counts
