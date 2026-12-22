"""Run a rendered agent package in-process and check it against its test cases.

A chat or io package runs inside Zerolag: its version is read into an `AgentConfig` and
served by Zerolag's own agent app (`agents.app.create_agent_app`) in a `check` scope of its
project, a session of its own, registered in the native router for the run
(`app.state.native_checks`); the scope's rows are removed when the run ends. Any other
package is template code only (the model writes no code): it is written to a temp dir and
imported under a unique module name, so builds never share cached modules. Either way its
model calls go through Zerolag's own metered gateway, in-process, with a short-lived
`preview` token, so case runs are recorded and capped under the owner like any other call.
"""

import asyncio
import contextlib
import dataclasses
import hmac
import importlib
import importlib.util
import inspect
import logging
import secrets
import shutil
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx2
import yaml
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from zerolag.accounts.models import User
from zerolag.agents import config as agent_config
from zerolag.agents import store as agent_store
from zerolag.agents.app import create_agent_app
from zerolag.agents.scope import AgentScope
from zerolag.builder.client import BASE_URL
from zerolag.builder.models import Project
from zerolag.employees.plan import never_employee
from zerolag.employees.who import shared_level
from zerolag.generate.cases import MAX_OUTPUT_CHARS, Case, Judge, evaluate, owner_criteria
from zerolag.proxy.limits import helper_refusal_in, limit_message, spend_refusal
from zerolag.proxy.metering import Usage, cost_usd
from zerolag.proxy.tokens import ModelToken, issue_token
from zerolag.runtime.models import AgentRuntime
from zerolag.tools.search import UNAVAILABLE as SEARCH_DOWN

log = logging.getLogger(__name__)

TOKEN_NAME = "Preview run"
AGENT_BASE_URL = "http://agent.preview"
# The tool gateway as a case run's agent sees it (ZEROLAG_TOOLS_URL): this Zerolag app,
# in-process, over the same client as its model calls (the tools route is at /tools/...).
TOOLS_URL = BASE_URL.rsplit("/", 1)[0]
# One attempt of a case (all its turns). A timed-out attempt is a plain failure. Above the
# template's 120 s run deadline, so a tool agent that hits it still answers in time.
ATTEMPT_TIMEOUT_S = 150
TIMEOUT_MESSAGE = "The agent didn't answer in time."
# Reading a finished run's record (for its usage): short, and a slow read only loses the usage.
RECORD_TIMEOUT_S = 10
NO_PROJECT_MESSAGE = "The agent didn't start: its project is missing."
SEARCH_UNAVAILABLE_MESSAGE = "Web search wasn't available, so the tests couldn't run — try again."
_MAX_RESULT_URLS = 50  # per tool call (the template sends at most 20)
# The templates' model adapter words a gateway refusal as
# "The model call failed (<status>): <message>" (templates/*/skeleton/app/model.py).
# A 429 in that text plus the owner being at the cap is how a cap refusal is recognised;
# tests/test_generate_runner.py pins the wording.
CAP_STATUS_MARKER = "(429)"


class CapReached(Exception):
    """The owner's daily spend cap refused a case run. The message is safe to show."""


class StartFailed(Exception):
    """The agent didn't start or didn't answer /health (check 5). The message is plain."""


class SearchUnavailable(Exception):
    """A case's web_search found no search provider up (SearXNG down, no Tavily key): the
    cases can't say anything about the agent, so the build stops with this message."""

    def __init__(self, message: str = SEARCH_UNAVAILABLE_MESSAGE) -> None:
        super().__init__(message)


def tool_trace(result: dict[str, Any]) -> list[dict[str, Any]]:
    """The tools a run called, from its record's `tool_calls`, as the checks read them:
    [{name, ok, called, error, result_urls}]. `urls` are the sources the tool returned (search
    result URLs, a read page's final URL, a fetched URL). Malformed entries are dropped."""
    calls = result.get("tool_calls")
    if not isinstance(calls, list):
        return []
    out: list[dict[str, Any]] = []
    for c in calls:
        if not isinstance(c, dict) or not isinstance(c.get("name"), str):
            continue
        urls = c.get("urls")
        error = c.get("error")
        out.append(
            {
                "name": c["name"],
                "ok": c.get("ok") is True,
                "called": c.get("called") is not False,  # old agents don't say: it ran
                "error": error if isinstance(error, str) else None,
                "result_urls": [u for u in urls if isinstance(u, str)][:_MAX_RESULT_URLS]
                if isinstance(urls, list)
                else [],
            }
        )
    return out


@dataclass
class CaseResult:
    index: int
    input: str | list[dict[str, str]]
    passed: bool
    flaky: bool = False
    failures: list[str] = field(default_factory=list)
    # a document check skipped because the agent has no ready documents yet (not a failure)
    needs_documents: bool = False
    # Measured (Level 8) for the attempt reported: its 1-5 quality score (only when a scorer
    # ran), its model cost and its time; None when unknown.
    score: int | None = None
    cost_usd: float | None = None
    seconds: float | None = None
    # The reply reported (cut to MAX_OUTPUT_CHARS), for a second quality score in an
    # improvement; never part of `to_dict` (a build keeps no replies).
    output: str = field(default="", repr=False)

    def to_dict(self) -> dict[str, Any]:
        shown = asdict(self)
        del shown["output"]
        return shown


_KNOWLEDGE_PATH = "/tools/knowledge_search"
_MAX_DOCUMENTS = 50  # passages kept per request to the agent


class KnowledgeTap:
    """Records the passages knowledge_search returns to the agent ({document, page, unit}),
    from the tool gateway's responses on the agent's own client, so `cites_document` checks a
    reply against what this run actually found. `reset()` before each request to the agent."""

    def __init__(self) -> None:
        self.documents: list[dict[str, Any]] = []

    def reset(self) -> None:
        self.documents = []

    async def on_response(self, response: httpx2.Response) -> None:
        request = response.request
        if request.method != "POST" or not request.url.path.endswith(_KNOWLEDGE_PATH):
            return
        if response.status_code != 200:
            return
        try:
            await response.aread()
            passages = response.json()["result"]["passages"]
        except (ValueError, KeyError, TypeError):
            return
        if not isinstance(passages, list):
            return
        for p in passages:
            if not isinstance(p, dict) or not isinstance(p.get("document"), str):
                continue
            page = p.get("page")
            unit = p.get("unit")
            found = {
                "document": p["document"],
                "page": page if isinstance(page, int) and not isinstance(page, bool) else None,
                "unit": unit if isinstance(unit, str) else None,
            }
            if found not in self.documents and len(self.documents) < _MAX_DOCUMENTS:
                self.documents.append(found)

    def attach(self, trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """`trace` with this request's found documents on its knowledge_search calls."""
        return [
            {**c, "result_documents": list(self.documents)}
            if c["name"] == "knowledge_search" and c["ok"]
            else c
            for c in trace
        ]


async def _runtime_id(s: Any, project: Project) -> str:
    """The project's AgentRuntime id (the row is created if the project has none yet)."""
    row = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
    if row is None:
        row = AgentRuntime(project_id=project.id, owner_id=project.owner_id)
        try:
            async with s.begin_nested():
                s.add(row)
        except IntegrityError:  # a concurrent start created it first
            row = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
            assert row is not None
    return row.id


async def issue_preview_token(
    app: FastAPI,
    owner_id: str,
    project_id: str | None,
    tools: Sequence[str],
    *,
    max_tool_calls: int | None = None,
    long_running: bool = False,
    expires_at: datetime | None = None,
    actor_user_id: str | None = None,
    personal_token_id: str | None = None,
) -> tuple[str, str]:
    """A case run's `preview` token, committed at once: (plaintext, token id). It counts
    toward the build's project when `project_id` is the owner's; `actor_user_id` is the
    collaborator who started the run; `personal_token_id` the personal token that did. When
    `owner_id` is a co-editor of the project (they pay for the run), the token carries the
    project id: the agent's knowledge resolves through their edit share."""
    async with app.state.sessionmaker() as s:
        agent_id = None
        if project_id is not None:  # so the build's test spend counts toward its project
            project = await s.get(Project, project_id)
            if project is not None and project.owner_id == owner_id:
                agent_id = await _runtime_id(s, project)
            elif project is not None and await shared_level(s, owner_id, project) == "edit":
                agent_id = project.id
        plaintext, row = await issue_token(
            s,
            owner_id,
            "preview",
            TOKEN_NAME,
            agent_id=agent_id,
            tools=list(tools),
            max_tool_calls=max_tool_calls,
            long_running=long_running,
            expires_at=expires_at,
            actor_user_id=actor_user_id,
            personal_token_id=personal_token_id,
        )
        await s.commit()
        return plaintext, row.id


OnCase = Callable[[CaseResult], Awaitable[None] | None]
OnStarted = Callable[[], Awaitable[None] | None]
# (rubric, case input, output) -> a failure sentence, or None when the reply passes
JudgeFn = Callable[[str, "str | list[dict[str, str]]", str], Awaitable[str | None]]
# (case input, output, judge rubric or None) -> the reply's 1-5 quality score, None if unknown
ScoreFn = Callable[[Any, str, "str | None"], Awaitable["int | None"]]
# One attempt's model use, summed over its turns: {model, input_tokens, output_tokens,
# latency_ms}; None when unknown (a timed-out attempt).
AttemptUsage = dict[str, Any]


async def run_cases(
    app: FastAPI,
    owner_id: str,
    files: dict[str, str],
    cases: list[Case],
    on_case: OnCase,
    on_started: OnStarted | None = None,
    project_id: str | None = None,
    tools: Sequence[str] = (),
    judge: JudgeFn | None = None,
    token_lifetime: timedelta | None = None,
    scorer: ScoreFn | None = None,
    actor_user_id: str | None = None,
    personal_token_id: str | None = None,
) -> list[CaseResult]:
    """Start the agent from `files`, check /health (then call `on_started`), run every case
    (a failure is rerun once; passing then marks it flaky) and call `on_case` after each.
    The run's token may call exactly `tools` (the build's plan), through the in-process
    tool gateway. Raises `StartFailed` when the agent doesn't start, `CapReached` when the
    daily cap refuses a model call and `SearchUnavailable` when web search is down. The run's
    token lives `token_lifetime` (default: the preview token's 15 minutes). Each result carries
    its cost and time, and its quality score when a `scorer` is given (one call per case).
    A chat or io package runs inside Zerolag, in a check scope of `project_id` (which must be
    a project's: the scope's rows belong to it)."""
    if agent_config.is_native_template(_template(files)):
        return await _run_native(
            app,
            owner_id,
            files,
            cases,
            on_case,
            on_started,
            project_id,
            tools,
            judge,
            token_lifetime,
            scorer,
            actor_user_id,
            personal_token_id,
        )
    tmp = Path(tempfile.mkdtemp(prefix="zerolag-preview-"))
    module_name = f"zl_agent_{uuid.uuid4().hex}"
    token_id: str | None = None
    try:
        package = _write(tmp / "package", files)
        template = _template(files)
        plaintext, token_id = await issue_preview_token(
            app,
            owner_id,
            project_id,
            tools,
            expires_at=None if token_lifetime is None else datetime.now(UTC) + token_lifetime,
            actor_user_id=actor_user_id,
            personal_token_id=personal_token_id,
        )
        tap = KnowledgeTap()
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=BASE_URL,
            event_hooks={"response": [tap.on_response]},
        ) as gateway:
            agent_key = secrets.token_urlsafe(32)
            agent = _build(module_name, package, tmp, plaintext, agent_key, gateway)
            try:
                lifespan = agent.router.lifespan_context(agent)
                await lifespan.__aenter__()
            except Exception as e:
                raise StartFailed(f"The agent didn't start: {e}") from e
            try:
                return await _serve(
                    app,
                    owner_id,
                    agent,
                    agent_key,
                    template,
                    cases,
                    on_case,
                    on_started,
                    tap,
                    judge,
                    scorer,
                )
            finally:
                try:
                    await lifespan.__aexit__(None, None, None)
                except Exception:
                    # Never let shutdown replace the real outcome (CapReached, StartFailed).
                    log.warning("the preview agent didn't shut down cleanly", exc_info=True)
    finally:
        try:
            _forget(module_name)
            shutil.rmtree(tmp, ignore_errors=True)
        finally:
            if token_id is not None:
                await _revoke_shielded(app, token_id)


async def _run_native(
    app: FastAPI,
    owner_id: str,
    files: dict[str, str],
    cases: list[Case],
    on_case: OnCase,
    on_started: OnStarted | None,
    project_id: str | None,
    tools: Sequence[str],
    judge: JudgeFn | None,
    token_lifetime: timedelta | None,
    scorer: ScoreFn | None,
    actor_user_id: str | None,
    personal_token_id: str | None,
) -> list[CaseResult]:
    """`run_cases` for a chat or io package: its own agent app inside Zerolag, in a fresh
    check scope, served for the run's cases exactly as an imported package is."""
    try:
        config = agent_config.from_files(files)
    except ValueError as e:
        raise StartFailed(f"The agent didn't start: {e}") from e
    if project_id is None or not await _project_exists(app, project_id):
        raise StartFailed(NO_PROJECT_MESSAGE)
    scope = AgentScope(project_id, "check", uuid.uuid4().hex)
    name = scope.name()
    token_id: str | None = None
    try:
        plaintext, token_id = await issue_preview_token(
            app,
            owner_id,
            project_id,
            tools,
            expires_at=None if token_lifetime is None else datetime.now(UTC) + token_lifetime,
            actor_user_id=actor_user_id,
            personal_token_id=personal_token_id,
        )
        tap = KnowledgeTap()
        hooks = {"response": [tap.on_response]}
        transport = httpx2.ASGITransport(app=app)
        async with (
            httpx2.AsyncClient(transport=transport, base_url=BASE_URL) as model_http,
            httpx2.AsyncClient(
                transport=transport, base_url=TOOLS_URL, event_hooks=hooks
            ) as tools_http,
        ):
            agent_key = secrets.token_urlsafe(32)
            try:
                agent = create_agent_app(
                    config,
                    scope,
                    sessionmaker=app.state.sessionmaker,
                    model_http=model_http,
                    tools_http=tools_http,
                    model_token=plaintext,
                    agent_key_check=_key_check(agent_key),
                    build_id=None,
                )
                lifespan = agent.router.lifespan_context(agent)
                await lifespan.__aenter__()
            except Exception as e:
                raise StartFailed(f"The agent didn't start: {e}") from e
            app.state.native_checks[name] = agent
            try:
                return await _serve(
                    app,
                    owner_id,
                    agent,
                    agent_key,
                    config.template,
                    cases,
                    on_case,
                    on_started,
                    tap,
                    judge,
                    scorer,
                )
            finally:
                app.state.native_checks.pop(name, None)
                try:
                    await lifespan.__aexit__(None, None, None)
                except Exception:
                    # Never let shutdown replace the real outcome (CapReached, StartFailed).
                    log.warning("the check agent didn't shut down cleanly", exc_info=True)
    finally:
        try:
            await _shielded(
                agent_store.delete_scope(app.state.sessionmaker, scope),
                "could not remove a build check's rows",
            )
        finally:
            if token_id is not None:
                await _revoke_shielded(app, token_id)


def _key_check(agent_key: str) -> Callable[[str], bool]:
    """Whether a caller's bearer key is the check agent's own."""

    def check(given: str) -> bool:
        return hmac.compare_digest(given.encode(), agent_key.encode())

    return check


async def _project_exists(app: FastAPI, project_id: str) -> bool:
    async with app.state.sessionmaker() as s:
        return await s.get(Project, project_id) is not None


async def _serve(
    app: FastAPI,
    owner_id: str,
    agent: Any,
    agent_key: str,
    template: str,
    cases: list[Case],
    on_case: OnCase,
    on_started: OnStarted | None,
    tap: KnowledgeTap | None = None,
    judge: JudgeFn | None = None,
    scorer: ScoreFn | None = None,
) -> list[CaseResult]:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=agent),
        base_url=AGENT_BASE_URL,
        headers={"Authorization": f"Bearer {agent_key}"},
    ) as client:
        await _health(client)
        if on_started is not None:
            started = on_started()
            if inspect.isawaitable(started):
                await started
        results: list[CaseResult] = []
        for index, case in enumerate(cases):
            result = await _run_case(
                app, owner_id, client, template, index, case, tap, judge, scorer
            )
            results.append(result)
            done = on_case(result)
            if inspect.isawaitable(done):
                await done
        return results


_REVOKING: set["asyncio.Future[None]"] = set()


async def _revoke_shielded(app: FastAPI, token_id: str) -> None:
    """Shielded so a cancelled build still revokes its token; a failure is logged, never
    raised, so it can't replace the original outcome. On cancellation the revoke keeps
    running in its own task while the CancelledError propagates."""
    await _shielded(_revoke(app, token_id), "could not revoke preview token")


async def _shielded(work: Coroutine[Any, Any, None], failure: str) -> None:
    """Run `work` so a cancelled caller can't cut it short (it keeps running in its own
    task while the CancelledError propagates); a failure is logged as `failure`, never
    raised."""
    task = asyncio.ensure_future(work)
    _REVOKING.add(task)  # a strong reference while it runs on after a cancellation
    task.add_done_callback(_REVOKING.discard)
    task.add_done_callback(lambda t: _log_failure(t, failure))
    with contextlib.suppress(Exception):  # logged by the callback
        await asyncio.shield(task)


def _log_failure(task: "asyncio.Future[None]", failure: str) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.error(failure, exc_info=task.exception())


def _forget(module_name: str) -> None:
    """Drop an imported package's modules, so the next import of a build is fresh."""
    for name in [m for m in sys.modules if m == module_name or m.startswith(module_name + ".")]:
        del sys.modules[name]


class InProcessAgent:
    """A rendered package served in this process as an ASGI app, configured from the same
    environment a container gets (AGENT_API_KEY, MODEL_API_KEY, MODEL, MODEL_BASE_URL,
    PUBLIC_URL). Run history goes to SQLite in a temp dir, or in `data_dir` when given (it
    outlives the agent: the stand-in for a data volume). `http_client` carries its model
    calls (tests route them into Zerolag's gateway in-process).

    The package is imported and its lifespan entered on the first request (an ASGI
    transport doesn't run lifespans); `aclose()` ends it and removes the temp dir."""

    def __init__(
        self,
        files: dict[str, str],
        env: dict[str, str],
        *,
        http_client: httpx2.AsyncClient | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self.files = dict(files)
        self.data_dir = data_dir
        self.env = dict(env)
        self.http_client = http_client
        self._app: Any = None
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()
        self._tmp: Path | None = None
        self._module = f"zl_agent_{uuid.uuid4().hex}"

    async def _start(self) -> Any:
        async with self._lock:
            if self._app is None:
                self._tmp = Path(tempfile.mkdtemp(prefix="zerolag-agent-"))
                package = _write(self._tmp / "package", self.files)
                main = _import_main(self._module, package)
                data = self.data_dir or self._tmp
                data.mkdir(parents=True, exist_ok=True)
                if self.data_dir is not None:
                    # the package's own `data/` (a task agent's DBOS checkpoints) is the
                    # volume too, as `/agent/data` is in a container
                    _mount_data(package / "data", self.data_dir)
                settings = main.Settings(
                    agent_api_key=self.env.get("AGENT_API_KEY", ""),
                    model_api_key=self.env.get("MODEL_API_KEY", ""),
                    model=self.env.get("MODEL", ""),
                    model_base_url=self.env.get("MODEL_BASE_URL") or None,
                    database_url=f"sqlite+aiosqlite:///{data / 'runs.db'}",
                    public_url=self.env.get("PUBLIC_URL") or None,
                    root=package,
                    **_tools_url(main.Settings, self.env.get("ZEROLAG_TOOLS_URL") or None),
                )
                app = main.create_app(settings, http_client=self.http_client)
                started: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                self._stop = asyncio.Event()
                # The lifespan holds task groups: enter and exit it in one task of its own.
                self._task = asyncio.create_task(self._serve(app, started))
                await started
                self._app = app
        return self._app

    async def _serve(self, app: Any, started: "asyncio.Future[None]") -> None:
        try:
            async with app.router.lifespan_context(app):
                started.set_result(None)
                await self._stop.wait()
        except BaseException as e:
            if not started.done():
                started.set_exception(e)
                return
            raise

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":  # started lazily instead
            return
        app = await self._start()
        await app(scope, receive, send)

    async def aclose(self) -> None:
        async with self._lock:
            try:
                if self._task is not None:
                    self._stop.set()
                    await self._task
            finally:
                self._app = self._task = None
                _forget(self._module)
                if self._tmp is not None:
                    shutil.rmtree(self._tmp, ignore_errors=True)
                    self._tmp = None


def _mount_data(path: Path, volume: Path) -> None:
    """Make the package's `data/` the volume. Rendered packages ship no `data/` today; if
    one ever does, its files are copied onto the volume where it has none of that name yet
    (as Docker seeds a new volume from the image) and the directory is replaced."""
    if path.is_dir() and not path.is_symlink():
        for src in sorted(path.rglob("*")):
            dst = volume / src.relative_to(path)
            if src.is_dir():
                dst.mkdir(parents=True, exist_ok=True)
            elif not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()
    path.symlink_to(volume, target_is_directory=True)


def _tools_url(settings_cls: Any, url: str | None) -> dict[str, Any]:
    """The ZEROLAG_TOOLS_URL setting, for a template whose Settings has it (a package
    rendered before tool agents has none, and needs none)."""
    names = (
        {f.name for f in dataclasses.fields(settings_cls)}
        if dataclasses.is_dataclass(settings_cls)
        else set()
    )
    return {"zerolag_tools_url": url} if "zerolag_tools_url" in names else {}


def _write(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True)
    for path, content in files.items():
        out = (root / path).resolve()
        if not out.is_relative_to(root.resolve()):
            raise StartFailed(f"The package has a file outside it: {path}")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content)
    return root


def _template(files: dict[str, str]) -> str:
    try:
        spec = yaml.safe_load(files["agent.yaml"])
        template = str(spec["template"]).partition("@")[0]
    except Exception as e:
        raise StartFailed("The package's agent.yaml doesn't name its template.") from e
    return never_employee(template)


def _import_main(module_name: str, package: Path) -> ModuleType:
    init = package / "app" / "__init__.py"
    spec = importlib.util.spec_from_file_location(
        module_name, init, submodule_search_locations=[str(init.parent)]
    )
    if spec is None or spec.loader is None:
        raise StartFailed("The package has no app to start.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return importlib.import_module(f"{module_name}.main")


def _build(
    module_name: str,
    package: Path,
    tmp: Path,
    model_token: str,
    agent_key: str,
    gateway: httpx2.AsyncClient,
) -> Any:
    try:
        main = _import_main(module_name, package)
        settings = main.Settings(
            agent_api_key=agent_key,
            model_api_key=model_token,
            model_base_url=BASE_URL,
            database_url=f"sqlite+aiosqlite:///{tmp / 'runs.db'}",
            root=package,
            **_tools_url(main.Settings, TOOLS_URL),
        )
        return main.create_app(settings, http_client=gateway)
    except StartFailed:
        raise
    except Exception as e:
        raise StartFailed(f"The agent didn't start: {e}") from e


async def _health(client: httpx2.AsyncClient) -> None:
    try:
        r = await client.get("/health")
    except Exception as e:
        raise StartFailed(f"The agent didn't answer /health: {e}") from e
    if r.status_code != 200:
        raise StartFailed(f"The agent's /health answered {r.status_code}.")


async def _run_case(
    app: FastAPI,
    owner_id: str,
    client: httpx2.AsyncClient,
    template: str,
    index: int,
    case: Case,
    tap: KnowledgeTap | None = None,
    judge: JudgeFn | None = None,
    scorer: ScoreFn | None = None,
) -> CaseResult:
    shown = case.input if isinstance(case.input, str) else [m.model_dump() for m in case.input]
    failures, output, usage = await _timed_attempt(
        app, owner_id, client, template, case, tap, judge
    )
    if not failures:
        result = CaseResult(index, shown, passed=True)
    else:
        retry, retry_output, retry_usage = await _timed_attempt(
            app, owner_id, client, template, case, tap, judge
        )
        if not retry:  # the passing retry is the attempt reported
            result = CaseResult(index, shown, passed=True, flaky=True)
            output, usage = retry_output, retry_usage
        else:
            result = CaseResult(index, shown, passed=False, failures=failures)
    result.output = output[:MAX_OUTPUT_CHARS]
    if usage is not None and usage["model"]:  # else no run was recorded: unknown
        result.cost_usd = _cost(app, usage)
        result.seconds = usage["latency_ms"] / 1000
    if scorer is not None and output:
        criteria = owner_criteria(case.checks)  # the owner's own checks, in plain words
        result.score = await scorer(shown, output[:MAX_OUTPUT_CHARS], criteria)
    return result


def _cost(app: FastAPI, usage: AttemptUsage) -> float | None:
    """The attempt's model cost in USD at catalog prices; None for an unknown model."""
    model = app.state.catalog.get(usage["model"])
    if model is None:
        return None
    spent = cost_usd(model, Usage(usage["input_tokens"], usage["output_tokens"]))
    return float(spent)


async def _record(client: httpx2.AsyncClient, result: dict[str, Any]) -> dict[str, Any]:
    """The full record of the run a request made (its model, tokens and latency are not in the
    request's own response); {} when it can't be read."""
    run_id = result.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        return {}
    try:
        async with asyncio.timeout(RECORD_TIMEOUT_S):
            r = await client.get(f"/v1/runs/{run_id}")
        record = r.json() if r.status_code == 200 else {}
    except (TimeoutError, httpx2.HTTPError, ValueError):  # usage unknown; the case stands
        return {}
    return record if isinstance(record, dict) else {}


def _add_usage(usage: AttemptUsage, result: dict[str, Any]) -> None:
    """Add one run record's model use to the attempt's."""
    if isinstance(result.get("model"), str) and result["model"]:
        usage["model"] = result["model"]
    for key in ("input_tokens", "output_tokens", "latency_ms"):
        value = result.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            usage[key] += value


async def _timed_attempt(
    app: FastAPI,
    owner_id: str,
    client: httpx2.AsyncClient,
    template: str,
    case: Case,
    tap: KnowledgeTap | None = None,
    judge: JudgeFn | None = None,
) -> tuple[list[str], str, AttemptUsage | None]:
    """A timed-out attempt is a failure like any other: each request to the agent (each user
    turn of a conversation) has ATTEMPT_TIMEOUT_S to itself. The gateway runs an in-flight model
    call to completion in its own task, so its usage is still recorded."""
    try:
        return await _attempt(app, owner_id, client, template, case, tap, judge)
    except TimeoutError:
        return [TIMEOUT_MESSAGE], "", None


async def _attempt(
    app: FastAPI,
    owner_id: str,
    client: httpx2.AsyncClient,
    template: str,
    case: Case,
    tap: KnowledgeTap | None = None,
    judge: JudgeFn | None = None,
) -> tuple[list[str], str, AttemptUsage]:
    """One try of a case: (plain-sentence failures, empty when it passes; the reply; its model
    use summed over its turns). Tool checks see the calls of the last turn only (a reply cites
    what this turn found)."""
    tap = tap or KnowledgeTap()
    called: list[dict[str, Any]] = []  # every turn's tool calls
    usage: AttemptUsage = {"model": "", "input_tokens": 0, "output_tokens": 0, "latency_ms": 0}
    if isinstance(case.input, str):
        turns = [case.input]
    else:
        turns = [m.content for m in case.input if m.role == "user"]
    if not turns:
        return ["The test case has no user message to send."], "", usage
    if never_employee(template) == "chat" and len(turns) > 1:
        async with asyncio.timeout(ATTEMPT_TIMEOUT_S):
            r = await client.post("/v1/conversations")
        if r.status_code != 201:
            return [f"The agent couldn't start a conversation ({r.status_code})."], "", usage
        conversation_id = r.json()["conversation_id"]
        result: dict[str, Any] = {}
        for turn in turns:
            tap.reset()
            result, failure = await _post(
                client, f"/v1/conversations/{conversation_id}/messages", {"message": turn}
            )
            if failure:
                return [failure], "", usage
            _add_usage(usage, await _record(client, result))
            called += tool_trace(result)
            if result["status"] != "succeeded":
                break
    else:
        text = turns[0] if len(turns) == 1 else "\n\n".join(turns)
        tap.reset()
        result, failure = await _post(client, "/v1/runs", {"input": text})
        if failure:
            return [failure], "", usage
        _add_usage(usage, await _record(client, result))
        called += tool_trace(result)
    if _search_down(called):
        raise SearchUnavailable()
    if result["status"] != "succeeded":
        error = result.get("error") or "The agent's run failed."
        if CAP_STATUS_MARKER in error and (helper := helper_refusal_in(error)):
            raise CapReached(helper)  # a collaborator's run used up the helper allowance
        if CAP_STATUS_MARKER in error and (message := await _cap_message(app, owner_id)):
            raise CapReached(message)
        return [error], result.get("output") or "", usage
    # CPU-bound (regex, JSON Schema): off the event loop.
    last = tap.attach(tool_trace(result))
    output = result.get("output") or ""
    failures = await asyncio.to_thread(evaluate, case, output, last)
    if judge is not None and len(output) <= MAX_OUTPUT_CHARS:
        shown = case.input if isinstance(case.input, str) else [m.model_dump() for m in case.input]
        for check in case.checks:
            if isinstance(check, Judge) and (f := await judge(check.rubric, shown, output)):
                failures.append(f)
    return failures, output, usage


def _search_down(called: list[dict[str, Any]]) -> bool:
    """A web_search hit the outage error and no later web_search worked (else it recovered)."""
    down = False
    for c in called:
        if c["name"] != "web_search":
            continue
        if c["error"] == SEARCH_DOWN:
            down = True
        elif c["ok"]:
            down = False
    return down


async def _post(
    client: httpx2.AsyncClient, path: str, body: dict[str, str]
) -> tuple[dict[str, Any], str | None]:
    async with asyncio.timeout(ATTEMPT_TIMEOUT_S):  # per request: a turn has all of it
        r = await client.post(path, json=body)
    if r.status_code != 200:
        detail = ""
        try:
            d = r.json().get("detail")
            detail = f": {d}" if isinstance(d, str) else ""
        except ValueError:
            pass
        return {}, f"The agent refused the message ({r.status_code}){detail}"
    return r.json(), None


async def _cap_message(app: FastAPI, owner_id: str, token_id: str | None = None) -> str | None:
    """The spending refusal (with the admin contact) when a limit is what refused the call;
    None for a provider rate limit passed through (that is a plain case failure). With the
    run's `token_id`, a used-up helper allowance (a collaborator's run) is that sentence."""
    async with app.state.sessionmaker() as s:
        user = await s.get(User, owner_id)
        now = datetime.now(UTC)
        token = await s.get(ModelToken, token_id) if token_id is not None else None
        if token is not None and user is not None:
            refusal = await spend_refusal(s, token, user, app.state.settings, now)
            if refusal is not None and refusal.code == "helper_limit":
                return refusal.sentence
        return await limit_message(s, user, app.state.settings, now)


async def _revoke(app: FastAPI, token_id: str) -> None:
    async with app.state.sessionmaker() as s:
        token = await s.get(ModelToken, token_id)
        if token is not None and token.revoked_at is None:
            token.revoked_at = datetime.now(UTC)
        await s.commit()
