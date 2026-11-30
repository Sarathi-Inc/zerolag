"""Run a rendered task agent as a real process, to kill it and start it again.

    with FakeModelServer(FakeModel()) as model_url:
        with AgentProcess.build(tmp_path, model_url=model_url) as agent:
            agent.start()                        # uvicorn on a free port; waits for /health
            r = agent.request("POST", "/_test/tasks", json={...})
            agent.kill_9()                       # no shutdown at all
            agent.restart(build="v2")            # agent.yaml edited, then started again

- `AgentProcess.build` renders `templates/task` into its own directory (so its own `data/`)
  and adds the test-only files: `app/_testing_workflows.py` (`noop_task`) and
  `_testing_app.py`, the factory uvicorn runs. That factory imports the test workflows
  before building the real app and adds two routes: `POST /_test/tasks`
  (`{"workflow", "input"}` -> `{"task_id"}`) and `GET /_test/tasks/{id}` (the task with its
  events). The shipped `app/main.py` has no test hook at all.
- `database_url` empty means SQLite in the package's `data/`; else that database is used
  (and DBOS's tables go into it too).
- `tools` renders the agent with those tool specs and points `ZEROLAG_TOOLS_URL` at the
  model server too (so one fake server can answer both: see `scenarios.Services`). `env`
  adds environment variables, among them the test-only hooks `_testing_app.py` reads:
  `ZL_TEST_WEBHOOK_TO` (webhook deliveries go to this local base URL instead, after the
  usual destination check against a fixed public address) and `ZL_TEST_BACKOFF_S` (each
  wait between webhook attempts is this many seconds, still a durable DBOS sleep).
- `FakeModelServer` serves a `FakeModel` (templates/conftest.py) over local HTTP, so the
  agent's `MODEL_BASE_URL` can point at it.
- The process log is `<package>/agent.log`; `log()` returns it (shown when startup fails).
"""

import copy
import importlib.util
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Self

import httpx2
import uvicorn
import yaml

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE.parents[2]
AGENT_KEY = "test-agent-key"

TESTING_APP = '''\
"""Test-only app factory, added by the durability harness. Never shipped."""

import os

import httpx
from fastapi import Request

from app import _testing_workflows  # noqa: F401  (registers noop_task before DBOS starts)
from app import durable as _durable
from app.main import create_app as _create_app


def _hooks(durable) -> None:
    """ZL_TEST_WEBHOOK_TO: deliveries reach this local base URL (same path, webhook-*
    headers and body). ZL_TEST_BACKOFF_S: the waits between attempts are that short."""
    to = os.environ.get("ZL_TEST_WEBHOOK_TO")
    if to:

        async def forward(request):
            body = await request.aread()
            headers = {k: v for k, v in request.headers.items() if k.lower().startswith("webhook-")}
            async with httpx.AsyncClient(trust_env=False, timeout=60) as client:
                r = await client.post(to + request.url.path, content=body, headers=headers)
            return httpx.Response(r.status_code)

        durable.webhook_resolver = lambda host: ["93.184.216.34"]
        durable.webhook_client = lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(forward), trust_env=False
        )
    backoff = os.environ.get("ZL_TEST_BACKOFF_S")
    if backoff:

        async def short(_seconds):
            await _durable.DBOS.sleep_async(float(backoff))

        durable.sleeper = short


def create_app():
    app = _create_app()
    _hooks(app.state.durable)

    @app.post("/_test/tasks")
    async def start(request: Request) -> dict:
        body = await request.json()
        settings, store, durable = app.state.settings, app.state.store, app.state.durable
        task, _ = await store.create(
            input=body.get("input"),
            items=None,
            instruction=None,
            limits={},
            webhook_url=None,
            idempotency_key=None,
            plan_snapshot={"shape": settings.task.shape},
        )
        await durable.start(task.id, body.get("workflow", "noop_task"))
        return {"task_id": task.id}

    @app.get("/_test/tasks/{task_id}")
    async def get(task_id: str) -> dict:
        store = app.state.store
        task = await store.get(task_id)
        events = await store.events_after(task_id, 0)
        return {
            "status": task.status,
            "error": task.error,
            "workflow_id": task.workflow_id,
            "app_version": task.app_version,
            "events": [{"seq": e.seq, "type": e.type, "data": e.data} for e in events],
            "deliveries": [
                {"attempt": d.attempt, "status_code": d.status_code, "webhook_id": d.webhook_id}
                for d in await store.deliveries(task_id)
            ],
        }

    return app
'''


def _conftest() -> Any:
    """templates/conftest.py's helpers (conftest isn't importable by name)."""
    spec = importlib.util.spec_from_file_location(
        "templates_conftest_harness", TEMPLATES / "conftest.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def render_task_package(
    dest: Path,
    prd_changes: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
    tools: list[dict[str, Any]] | None = None,
) -> Path:
    """Render the task template into `dest` with the test-only files added."""
    c = _conftest()
    prd = copy.deepcopy(c.TASK_PRD)
    prd.update(prd_changes or {})
    package = c.render("task", prd, {"prompt.md": c.PROMPT}, dest, tools=tools, extra=extra)
    install_test_workflows(package)
    return package


def install_test_workflows(package: Path) -> None:
    (package / "app" / "_testing_workflows.py").write_text((HERE / "noop_workflows.py").read_text())
    (package / "_testing_app.py").write_text(TESTING_APP)


class AgentProcess:
    """One rendered agent package, run by uvicorn in a child process."""

    def __init__(self, package: Path, env: dict[str, str]) -> None:
        self.package = package
        self.env = env
        self.port = free_port()
        self.proc: subprocess.Popen[bytes] | None = None

    @classmethod
    def build(
        cls,
        dest: Path,
        *,
        model_url: str,
        database_url: str = "",
        prd_changes: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        env: dict[str, str] | None = None,
    ) -> "AgentProcess":
        package = render_task_package(dest, prd_changes, tools=tools)
        base = {
            "AGENT_API_KEY": AGENT_KEY,
            "MODEL_API_KEY": "test-model-key",
            "MODEL_BASE_URL": model_url,
            "DATABASE_URL": database_url,
        }
        if tools:
            base["ZEROLAG_TOOLS_URL"] = model_url
        return cls(package, {**base, **(env or {})})

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, timeout: float = 30) -> None:
        env = {**os.environ, **self.env, "PYTHONUNBUFFERED": "1"}
        env.pop("VIRTUAL_ENV", None)
        log = open(self.package / "agent.log", "ab")  # noqa: SIM115 (kept open by the child)
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "--factory",
                "_testing_app:create_app",
                "--app-dir",
                str(self.package),
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
            ],
            cwd=self.package,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        log.close()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"The agent exited at startup:\n{self.log()[-4000:]}")
            try:
                if httpx2.get(f"{self.url}/health", timeout=1).status_code == 200:
                    return
            except httpx2.TransportError:
                pass
            time.sleep(0.05)
        self.kill_9()
        raise RuntimeError(f"The agent didn't become healthy:\n{self.log()[-4000:]}")

    def request(self, method: str, path: str, **kwargs: Any) -> httpx2.Response:
        headers = {"Authorization": f"Bearer {AGENT_KEY}", **kwargs.pop("headers", {})}
        return httpx2.request(method, self.url + path, headers=headers, timeout=10, **kwargs)

    def kill_9(self) -> None:
        """Kill the process with no chance to clean up."""
        if self.proc and self.proc.poll() is None:
            os.kill(self.proc.pid, signal.SIGKILL)
            self.proc.wait(timeout=10)
        self.proc = None

    def stop(self, timeout: float = 30) -> None:
        """SIGTERM: the agent's graceful stop."""
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.kill_9()
        self.proc = None

    def edit_spec(self, edit: Callable[[dict[str, Any]], None]) -> None:
        path = self.package / "agent.yaml"
        spec = yaml.safe_load(path.read_text())
        edit(spec)
        path.write_text(yaml.safe_dump(spec, sort_keys=False))

    def restart(
        self, *, build: str | None = None, spec_edit: Callable[[dict[str, Any]], None] | None = None
    ) -> None:
        """Stop it if it runs (gracefully), edit `agent.yaml` (`build`, then `spec_edit`),
        and start it again on a new port."""
        self.stop()
        if build is not None:
            self.edit_spec(lambda s: s.update(build=build))
        if spec_edit is not None:
            self.edit_spec(spec_edit)
        self.port = free_port()
        self.start()

    def log(self) -> str:
        path = self.package / "agent.log"
        return path.read_text(errors="replace") if path.exists() else ""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.kill_9()


class FakeModelServer:
    """Serve a FakeModel (templates/conftest.py) on a local port, in a thread.
    `with FakeModelServer(fake) as url:` gives the base URL for `MODEL_BASE_URL`. `host`
    is where it listens (`0.0.0.0` to be reached from a container)."""

    def __init__(self, fake: Any, host: str = "127.0.0.1") -> None:
        self.fake = fake
        self.port = free_port()
        config = uvicorn.Config(
            self._app,
            host=host,
            port=self.port,
            lifespan="off",
            log_level="warning",
            interface="asgi3",
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    async def _app(self, scope: dict, receive: Callable, send: Callable) -> None:
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        query = scope.get("query_string", b"").decode()
        url = f"http://127.0.0.1:{self.port}{scope['path']}" + (f"?{query}" if query else "")
        request = httpx2.Request(
            scope["method"],
            url,
            headers=[(k.decode(), v.decode()) for k, v in scope["headers"]],
            content=body,
        )
        response = await self.fake.handler(request)
        content = response.content
        headers = [
            (k.encode(), v.encode())
            for k, v in response.headers.items()
            if k.lower() not in ("content-length", "transfer-encoding")
        ]
        headers.append((b"content-length", str(len(content)).encode()))
        await send(
            {"type": "http.response.start", "status": response.status_code, "headers": headers}
        )
        await send({"type": "http.response.body", "body": content})

    def __enter__(self) -> str:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("The fake model server didn't start.")
            time.sleep(0.01)
        return f"http://127.0.0.1:{self.port}"

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


__all__ = ["AgentProcess", "FakeModelServer", "free_port", "render_task_package"]
