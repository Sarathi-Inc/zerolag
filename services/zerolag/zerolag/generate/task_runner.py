"""Run a rendered `task` (long-running) agent as a local process and check it against its
test cases, including a restart in the middle of a task.

The package is written to a temp dir with its own `data/` dir (its task store and DBOS
checkpoints) and started with `python -m uvicorn` on a free local port. Its model and tool
calls reach this Zerolag app through a `GatewayRelay`, with a `preview` token that carries
the plan's tool cap and `long_running` (like every token of a task agent). A kill case
sends SIGKILL after so many events, starts the same package on the same data again, and
follows the task to its end: the durable workflow must resume, not start over. No Docker.
"""

import asyncio
import contextlib
import inspect
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import sys
import tempfile
from collections import Counter
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import yaml
from fastapi import FastAPI

from zerolag.builder.prd import TaskPlan
from zerolag.generate.cases import BatchTask, TaskCase, effective_limits, evaluate_task
from zerolag.generate.gateway_relay import GatewayRelay
from zerolag.generate.runner import (
    TIMEOUT_MESSAGE,
    CapReached,
    CaseResult,
    OnCase,
    OnStarted,
    SearchUnavailable,
    StartFailed,
    _cap_message,
    _revoke_shielded,
    _search_down,
    _write,
    issue_preview_token,
    tool_trace,
)

log = logging.getLogger(__name__)

HEALTH_TIMEOUT_S = 60.0  # the first start, and a start after a failed case
RESTART_WAIT_S = 60.0  # /health after a restart (tests lower it)
CASE_TIMEOUT_S = 10 * 60.0  # one attempt of a case, its restart included
STOP_WAIT_S = 10.0
POLL_S = 0.2
NO_RESTART_MESSAGE = "The agent didn't come back after a restart."
REDID_MESSAGE = "The agent redid finished work after a restart."
STOPPED_MESSAGE = "The agent stopped while it was working on the task."
UNANSWERED_MESSAGE = "The agent stopped answering while it was working on the task."
TASK_REFUSED_MESSAGE = "The agent refused the task ({status}){detail}"
NOT_KILLED_MESSAGE = (
    "The task ended after {seen} events, before the restart planned after event {kill}."
)
# A call finished before the kill may run again once after it (the call in flight).
REDO_AFTER_KILL = 1
_LOG_TAIL = 4000


async def run_task_cases(
    app: FastAPI,
    owner_id: str,
    files: dict[str, str],
    cases: list[TaskCase],
    on_case: OnCase,
    on_started: OnStarted | None = None,
    project_id: str | None = None,
    tools: Sequence[str] = (),
    actor_user_id: str | None = None,
    personal_token_id: str | None = None,
) -> list[CaseResult]:
    """Start the agent from `files` as a process, check /health (then call `on_started`),
    run every case as a task (a failure is rerun once; passing then marks it flaky) and
    call `on_case` after each. Raises `StartFailed`, `CapReached` and `SearchUnavailable`
    as `runner.run_cases` does. `actor_user_id`: the collaborator who started the build."""
    tmp = Path(tempfile.mkdtemp(prefix="zerolag-task-build-"))
    token_id: str | None = None
    relay: GatewayRelay | None = None
    agent: AgentProcess | None = None
    try:
        package = _write(tmp / "package", files)
        (package / "data").mkdir(exist_ok=True)
        plan = _task_plan(files)
        plaintext, token_id = await issue_preview_token(
            app,
            owner_id,
            project_id,
            tools,
            max_tool_calls=plan.limits.tool_calls,
            long_running=True,
            actor_user_id=actor_user_id,
            personal_token_id=personal_token_id,
        )
        relay = GatewayRelay(app)
        relay_url = await relay.start()
        agent_key = secrets.token_urlsafe(32)
        env = {
            "AGENT_API_KEY": agent_key,
            "MODEL_API_KEY": plaintext,
            "MODEL_BASE_URL": f"{relay_url}/gateway",
            "ZEROLAG_TOOLS_URL": relay_url,
        }
        agent = AgentProcess(package, env, tmp / "agent.log")
        if not await agent.start(HEALTH_TIMEOUT_S):
            raise StartFailed(agent.start_failure(HEALTH_TIMEOUT_S))
        if on_started is not None:
            started = on_started()
            if inspect.isawaitable(started):
                await started
        async with httpx2.AsyncClient(
            base_url=agent.url,
            headers={"Authorization": f"Bearer {agent_key}"},
            timeout=httpx2.Timeout(30.0),
        ) as client:
            run = _Run(app, owner_id, plan, agent, relay, client)
            run.token_id = token_id
            results: list[CaseResult] = []
            for index, case in enumerate(cases):
                result = await run.case(index, case)
                results.append(result)
                done = on_case(result)
                if inspect.isawaitable(done):
                    await done
            return results
    finally:
        # each step on its own: a second cancellation in one can't skip the next
        try:
            if agent is not None:
                await agent.stop()
        finally:
            try:
                if relay is not None:
                    await relay.stop()
            finally:
                try:
                    shutil.rmtree(tmp, ignore_errors=True)
                finally:
                    if token_id is not None:
                        await _revoke_shielded(app, token_id)


def _task_plan(files: dict[str, str]) -> TaskPlan:
    """The plan's task settings, from the package's agent.yaml (rendered from the plan)."""
    try:
        task = yaml.safe_load(files["agent.yaml"])["task"]
        return TaskPlan.model_validate(
            {
                "shape": task["shape"],
                "limits": task["limits"],
                "concurrency": task["concurrency"],
                "item_concurrency": task["item_concurrency"],
                "summary": task["summary"],
            }
        )
    except Exception as e:
        raise StartFailed("The package's agent.yaml has no valid task section.") from e


def _argv(port: int) -> list[str]:
    return [
        sys.executable,
        "-m",
        "uvicorn",
        "--factory",
        "app.main:create_app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
        "--no-access-log",
    ]


# What a restart runs: the same command (a test swaps it for one that never answers).
_restart_argv = _argv


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class AgentProcess:
    """The agent as a local process on one port, started again on the same package and
    data. Its environment is only what it needs (never Zerolag's own secrets)."""

    def __init__(self, package: Path, env: dict[str, str], log_path: Path) -> None:
        self.package = package
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(package.parent),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            **env,
        }
        self.log_path = log_path
        self.proc: asyncio.subprocess.Process | None = None
        self.exit_code: int | None = None  # how the last process ended, when it exited itself

    async def start(self, wait_s: float, *, restart: bool = False) -> bool:
        """Start the process and wait up to `wait_s` for /health. False when it didn't
        answer in time or exited (it is then stopped)."""
        await self.stop()
        self.exit_code = None
        argv = _restart_argv(self.port) if restart else _argv(self.port)
        out = await asyncio.to_thread(open, self.log_path, "ab")
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=self.package,
                env=self.env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=out,
                stderr=out,
            )
        finally:
            out.close()  # the process has its own copy
        if await self._healthy(wait_s):
            return True
        log.warning("a task agent didn't answer /health: %s", self.log_tail())
        if self.proc is not None:
            self.exit_code = self.proc.returncode
        await self.stop()
        return False

    async def _healthy(self, wait_s: float) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        async with httpx2.AsyncClient(base_url=self.url, timeout=2.0) as client:
            while loop.time() < deadline:
                if not self.alive():
                    return False
                with contextlib.suppress(httpx2.HTTPError):
                    r = await client.get("/health", headers={"Authorization": self._bearer()})
                    if r.status_code == 200:
                        return True
                await asyncio.sleep(POLL_S)
        return False

    def _bearer(self) -> str:
        return f"Bearer {self.env['AGENT_API_KEY']}"

    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def start_failure(self, wait_s: float) -> str:
        code = self.exit_code
        if code is not None:
            return f"The agent didn't start: it stopped with exit code {code}."
        return f"The agent didn't start: it didn't answer /health within {wait_s:.0f} seconds."

    def kill(self) -> None:
        if self.alive():
            assert self.proc is not None
            with contextlib.suppress(ProcessLookupError):
                self.proc.send_signal(signal.SIGKILL)

    async def stop(self) -> None:
        """Kill the process (its data stays) and reap it."""
        proc, self.proc = self.proc, None
        if proc is None:
            return
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.send_signal(signal.SIGKILL)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(proc.wait()), STOP_WAIT_S)

    def log_tail(self) -> str:
        try:
            return self.log_path.read_bytes()[-_LOG_TAIL:].decode("utf-8", "replace")
        except OSError:
            return ""


@dataclass
class _Followed:
    """What following one task saw."""

    seen: int = 0  # events, keep-alives not counted
    last_seq: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)  # tool_call event data
    killed: bool = False
    kill_at: int | None = None  # the relay's tool-call count when the kill was sent
    failure: str | None = None


class _Run:
    def __init__(
        self,
        app: FastAPI,
        owner_id: str,
        plan: TaskPlan,
        agent: AgentProcess,
        relay: GatewayRelay,
        client: httpx2.AsyncClient,
    ) -> None:
        self.app, self.owner_id, self.plan = app, owner_id, plan
        self.token_id: str | None = None  # the run's token (a helper allowance check)
        self.agent, self.relay, self.client = agent, relay, client
        self.abandoned: list[str] = []  # tasks left behind by a failed restart

    async def case(self, index: int, case: TaskCase) -> CaseResult:
        shown = _shown(case)
        failures = await self._timed_attempt(case)
        if not failures:
            return CaseResult(index, shown, passed=True)
        if NO_RESTART_MESSAGE in failures:  # not flakiness: say so now, not after a rerun
            return CaseResult(index, shown, passed=False, failures=failures)
        if not await self._timed_attempt(case):
            return CaseResult(index, shown, passed=True, flaky=True)
        return CaseResult(index, shown, passed=False, failures=failures)

    async def _timed_attempt(self, case: TaskCase) -> list[str]:
        # a failed restart left it down: start it afresh
        if not self.agent.alive():
            if not await self.agent.start(HEALTH_TIMEOUT_S):
                raise StartFailed(self.agent.start_failure(HEALTH_TIMEOUT_S))
            # the same data: the abandoned task's workflow resumes, so stop it spending
            for abandoned in self.abandoned:
                await self._cancel_quietly(abandoned)
            self.abandoned.clear()
        task_id: list[str] = []
        try:
            async with asyncio.timeout(CASE_TIMEOUT_S):
                return await self._attempt(case, task_id)
        except TimeoutError:
            if task_id:
                await self._cancel_quietly(task_id[0])
            return [TIMEOUT_MESSAGE]
        except httpx2.HTTPError:  # the tasks API itself (the event stream handles its own)
            return [STOPPED_MESSAGE if not self.agent.alive() else UNANSWERED_MESSAGE]

    async def _cancel_quietly(self, task_id: str) -> None:
        with contextlib.suppress(Exception):
            async with asyncio.timeout(10):
                await self.client.post(f"/v1/tasks/{task_id}/cancel")

    async def _attempt(self, case: TaskCase, out_id: list[str]) -> list[str]:
        refused_before = self.relay.refused
        calls_before = len(self.relay.tool_calls)
        r = await self.client.post("/v1/tasks", json=_body(case, self.plan))
        if r.status_code not in (200, 202):
            return [TASK_REFUSED_MESSAGE.format(status=r.status_code, detail=_detail(r))]
        task_id = r.json()["id"]
        out_id.append(task_id)
        seen = await self._follow(task_id, case)
        if seen.failure is not None:
            if self.agent.alive():
                await self._cancel_quietly(task_id)
            else:
                self.abandoned.append(task_id)
            return [seen.failure]
        r = await self.client.get(f"/v1/tasks/{task_id}")
        r.raise_for_status()
        task_json = r.json()
        trace = tool_trace({"tool_calls": seen.tool_calls})
        if _search_down(trace):
            raise SearchUnavailable()
        if self.relay.refused > refused_before and (
            message := await _cap_message(self.app, self.owner_id, self.token_id)
        ):
            raise CapReached(message)
        failures = await asyncio.to_thread(evaluate_task, case, task_json, trace)
        if case.kill_after_events is not None:
            if not seen.killed:
                failures.append(
                    NOT_KILLED_MESSAGE.format(seen=seen.seen, kill=case.kill_after_events)
                )
            elif seen.kill_at is not None and redid(
                self.relay.tool_calls[calls_before : seen.kill_at],
                self.relay.tool_calls[seen.kill_at :],
                task_id,
            ):
                failures.append(REDID_MESSAGE)
        return failures

    async def _follow(self, task_id: str, case: TaskCase) -> _Followed:
        """Follow the task's events to its end (`status:end`, or the task found ended),
        reconnecting after `Last-Event-ID`. Kills and restarts the agent, or cancels the
        task, after the case's number of events."""
        seen = _Followed()
        cancelled = False
        while True:
            act = False
            try:
                async with contextlib.aclosing(self._events(task_id, seen.last_seq)) as events:
                    async for seq, kind, data in events:
                        if _note(seen, seq, kind, data):
                            return seen
                        if case.kill_after_events == seen.seen and not seen.killed:
                            act = True
                            break
                        if case.cancel_after_events == seen.seen and not cancelled:
                            cancelled = True
                            r = await self.client.post(f"/v1/tasks/{task_id}/cancel")
                            if r.status_code != 200:
                                seen.failure = (
                                    f"The agent couldn't cancel the task ({r.status_code})."
                                )
                                return seen
            except httpx2.HTTPError:
                if not self.agent.alive():
                    seen.failure = STOPPED_MESSAGE
                    return seen
            if act:
                seen.killed = True
                seen.kill_at = len(self.relay.tool_calls)
                self.agent.kill()
                if not await self.agent.start(RESTART_WAIT_S, restart=True):
                    seen.failure = NO_RESTART_MESSAGE
                    return seen
                continue
            if not self.agent.alive():
                seen.failure = STOPPED_MESSAGE
                return seen
            r = await self.client.get(f"/v1/tasks/{task_id}")
            if r.status_code == 200 and r.json().get("status") in _TERMINAL:
                # ended without its final event (or the stream closed): take what is left
                async with contextlib.aclosing(self._events(task_id, seen.last_seq)) as events:
                    async for seq, kind, data in events:
                        _note(seen, seq, kind, data)
                return seen
            await asyncio.sleep(POLL_S)

    async def _events(self, task_id: str, after: int) -> AsyncIterator[tuple[int, str, Any]]:
        """The task's SSE events after seq `after`: (seq, type, data)."""
        headers = {"Last-Event-ID": str(after)} if after else {}
        async with self.client.stream(
            "GET",
            f"/v1/tasks/{task_id}/events",
            headers=headers,
            timeout=httpx2.Timeout(30.0, read=60.0),
        ) as r:
            if r.status_code != 200:
                return
            seq, kind, data = 0, "message", ""
            async for line in r.aiter_lines():
                if line == "":
                    if data:
                        try:
                            parsed = json.loads(data)
                        except ValueError:
                            parsed = None
                        yield seq, kind, parsed
                    kind, data = "message", ""
                elif line.startswith(":"):
                    continue
                else:
                    name, _, value = line.partition(":")
                    value = value.removeprefix(" ")
                    if name == "id":
                        with contextlib.suppress(ValueError):
                            seq = int(value)
                    elif name == "event":
                        kind = value
                    elif name == "data":
                        data = f"{data}\n{value}" if data else value


_TERMINAL = frozenset({"succeeded", "failed", "stopped", "cancelled", "interrupted"})


def _note(seen: _Followed, seq: int, kind: str, data: Any) -> bool:
    """Count one event and keep its tool call; True for the task's final `status` event."""
    seen.last_seq = seq
    seen.seen += 1
    if kind == "tool_call" and isinstance(data, dict):
        seen.tool_calls.append(data)
    return kind == "status" and isinstance(data, dict) and data.get("status") in _TERMINAL


def redid(before: Sequence[Any], after: Sequence[Any], run_id: str) -> bool:
    """Whether the restarted agent redid finished work in the run `run_id` (the task): a
    tool call (same tool, same input) that Zerolag answered with a 2xx before the kill ran
    again after it more than REDO_AFTER_KILL times. One rerun is allowed: the call in
    flight when the kill landed may have been answered without the agent seeing it.
    Calls repeated before the kill, or never answered, are the agent's own business."""
    done = {_key(c) for c in before if c.run_id == run_id and _ok(c.status)}
    again = Counter(_key(c) for c in after if c.run_id == run_id and _key(c) in done)
    return any(n > REDO_AFTER_KILL for n in again.values())


def _ok(status: int | None) -> bool:
    return status is not None and 200 <= status < 300


def _key(call: Any) -> tuple[str, str]:
    try:
        body = json.dumps(json.loads(call.body), sort_keys=True)
    except ValueError:
        body = call.body.decode("utf-8", "replace")
    return call.name, body


def _body(case: TaskCase, plan: TaskPlan) -> dict[str, Any]:
    limits = effective_limits(case, plan)
    body: dict[str, Any] = {
        "limits": {
            "time_minutes": limits.time_minutes,
            "tool_calls": limits.tool_calls,
            "cost_usd": limits.cost_usd,
        }
    }
    if isinstance(case.task, BatchTask):
        body["items"] = case.task.items
        if case.task.instruction is not None:
            body["instruction"] = case.task.instruction
    else:
        body["input"] = case.task.input
    return body


def _shown(case: TaskCase) -> str:
    if isinstance(case.task, BatchTask):
        text = f"{len(case.task.items)} items"
        if case.task.instruction:
            text += f": {case.task.instruction}"
        return text
    return case.task.input


def _detail(r: httpx2.Response) -> str:
    try:
        d = r.json().get("detail")
    except ValueError:
        return "."
    return f": {d}" if isinstance(d, str) else "."
