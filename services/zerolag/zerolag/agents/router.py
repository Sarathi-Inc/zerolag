"""The native router: one ASGI app, never mounted publicly, that serves every chat, io and
task agent running inside Zerolag. It is reached in-process only (`app.state.native_http`), by
the public proxy and by Zerolag's own readers, at `http://native.zerolag.internal/<name>`,
where `<name>` is the agent's scope name (`native/<project_id>/<env>/<session>`) followed by
the agent's own path (`…/deployed/` + `/v1/runs`: a deployed scope's session is empty).

- Resolution: a `deployed` scope is the project's `AgentRuntime` while it is `running` (or
  `deploying` over a native deployment that still serves) at
  that name (key: its hash; model token: sealed); a `preview` scope is the project's live
  Try session at that name (key and token in memory); a `check` scope is only what a build
  check registered in `app.state.native_checks` (name -> its own ASGI app), served as is.
  Anything else is a 404; a sealed value that won't open (the secret key changed) a 409.
- Apps: one `create_agent_app` per (scope, build, secrets), cached in `app.state.native_apps`,
  so a redeploy never changes the app a request is already on. Each app's lifespan runs in a
  task of its own for as long as the app is cached; an app that is replaced or pushed out
  of the cache is closed once its last request ends, and every app at shutdown.
- Ceilings: a chat or io agent's `POST` runs, conversation messages and MCP calls (the
  requests that may run the model) count against `agent_runs_per_owner_max` per owner (whoever pays: the agent's
  owner, or the person running a Try session) and `agent_runs_max` in all; past either, a
  429. An A2A message's run counts from start to end in the agent's A2A executor (the SDK
  may run it after the HTTP answer); past a ceiling it fails with the same sentence as a
  JSON-RPC error. Check scopes are exempt, and so are task agents (REST, MCP and A2A
  alike): their tasks count in the task admission's own ceilings.
- The router is reached through `streaming.StreamingASGITransport`, so an answer (a task's
  event stream) reaches the caller as the agent sends it; a caller that goes cancels it.
- The agents' model and tool calls go to this process's own gateway through in-process
  clients (`app.state.native_model_http`, `native_tools_http`).
"""

import asyncio
import hmac
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx2
from fastapi import FastAPI
from sqlalchemy import select
from starlette.types import ASGIApp, Receive, Scope, Send

from zerolag.agents import config as agent_config
from zerolag.agents.a2a import TOO_MANY_MESSAGE
from zerolag.agents.app import create_agent_app
from zerolag.agents.scope import AgentScope, parse
from zerolag.builder.client import BASE_URL
from zerolag.proxy.tokens import hash_token
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.proxy import NOT_DEPLOYED_MESSAGE, NOT_RUNNING_MESSAGE

log = logging.getLogger(__name__)

NATIVE_HOST = "native.zerolag.internal"
NATIVE_BASE = f"http://{NATIVE_HOST}"
TOOLS_BASE = BASE_URL.rsplit("/", 1)[0]  # the tool gateway is at the root: /tools/{name}
UNREADABLE_MESSAGE = "Redeploy this agent to use it."
APPS_MAX = 256  # agent apps kept open at once; the least recently used idle ones close
_PREFIX = "/native/"
# A2A isn't counted per request: its runs may outlive the request; the A2A executor takes
# a slot for each run's whole life (`create_agent_app(run_slot=…)`).
_COUNTED = re.compile(r"^/(?:v1/runs|v1/conversations/[^/]+/messages|mcp)/?$")


class Unreadable(Exception):
    """A sealed key or token that won't open: the agent must be redeployed."""


@dataclass(frozen=True)
class Resolved:
    scope: AgentScope
    payer_id: str  # whose ceiling a run counts against
    build_id: str
    key_hash: str = field(repr=False)
    model_token: str = field(repr=False)
    public_url: str | None = None

    def cache_key(self) -> tuple[str, str, str]:
        # A key rotation or a new token on the same build is a new app, too.
        secrets = hash_token(f"{self.key_hash}\n{hash_token(self.model_token)}")
        return (self.scope.name(), self.build_id, secrets)


def init_state(app: FastAPI) -> None:
    app.state.native_apps = {}  # Resolved.cache_key() -> _Entry
    app.state.native_apps_lock = asyncio.Lock()
    app.state.native_checks = {}  # check scope name -> its ASGI app (build checks)
    app.state.native_runs = _Ceilings()
    # The agents' model and tool calls: into this app's own gateway, in-process.
    app.state.native_model_http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=BASE_URL
    )
    app.state.native_tools_http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=TOOLS_BASE
    )


def url(name: str) -> str:
    """Where the router serves the agent named `name` (its paths follow)."""
    return f"{NATIVE_BASE}/{name}"


# --- resolution -----------------------------------------------------------------------------


def open_sealed(app: FastAPI, sealed: str | None) -> str:
    from zerolag.assistant.runtime import unseal  # lazy: the assistant imports much
    from zerolag.connections.crypto import ConnectionsError

    if not sealed:
        raise Unreadable
    try:
        value = unseal(sealed, app.state.settings)
    except (ConnectionsError, ValueError):
        raise Unreadable from None
    if not isinstance(value, str) or not value:
        raise Unreadable
    return value


async def deployed_row(app: FastAPI, scope: AgentScope) -> AgentRuntime | None:
    """The project's runtime record while it runs at this scope's name. A redeploy in flight
    (`deploying`) still serves the deployment it replaces, on its build and token, until the
    switch commits, as a container kept serving: only when the record already points at this
    scope with a sealed token. A first deploy, or one after an undeploy (which clears both),
    has nothing to serve yet."""
    if scope.env != "deployed" or scope.session:
        return None
    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == scope.project_id))
        await s.commit()  # no connection held while the agent runs
    if rt is None:
        return None
    serving = rt.deployed_status == "running" or (
        rt.deployed_status == "deploying" and bool(rt.agent_token_sealed)
    )
    if (
        not serving
        or rt.deployed_container != scope.name()
        or not rt.deployed_build_id
        or not rt.agent_key_hash
    ):
        return None
    return rt


def preview_session(app: FastAPI, scope: AgentScope) -> tuple[Any, str] | None:
    """The live Try session at this scope's name and its key. Sessions are keyed (project,
    person); the scope's name (after the session's token) picks the one person's."""
    if scope.env != "preview":
        return None
    name = scope.name()
    for k, session in app.state.previews.items():
        if k[0] == scope.project_id and session.container == name:
            key = app.state.preview_keys.get(k)
            if not key or datetime.now(UTC) >= session.expires_at or not session.model_token:
                return None
            return session, key
    return None


async def resolve(app: FastAPI, scope: AgentScope) -> Resolved | None:
    """The deployed agent or Try session at `scope` (None: there is none). Raises
    `Unreadable` when its sealed model token won't open. Check scopes never resolve here."""
    if scope.env == "deployed":
        rt = await deployed_row(app, scope)
        if rt is None:
            return None
        token = open_sealed(app, rt.agent_token_sealed)
        public = app.state.settings.agent_public_url(rt.slug) if rt.slug else None
        assert rt.deployed_build_id and rt.agent_key_hash
        return Resolved(scope, rt.owner_id, rt.deployed_build_id, rt.agent_key_hash, token, public)
    found = preview_session(app, scope)
    if found is None:
        return None
    session, key = found
    payer = session.person_id or session.owner_id  # the person whose token it is
    return Resolved(scope, payer, session.build_id, hash_token(key), session.model_token)


def _key_check(key_hash: str) -> Callable[[str], bool]:
    def check(given: str) -> bool:
        return hmac.compare_digest(hash_token(given), key_hash)

    return check


# --- the agent apps -------------------------------------------------------------------------


@dataclass(eq=False)
class _Entry:
    app: FastAPI
    stop: asyncio.Event
    task: asyncio.Task
    in_flight: int = 0
    stale: bool = False  # replaced or pushed out: closes once idle


async def _open_app(agent: FastAPI) -> _Entry:
    """Run `agent`'s lifespan (its MCP session manager) in a task of its own, kept open until
    `_close`: an anyio task group must be left by the task that entered it."""
    started = asyncio.Event()
    stop = asyncio.Event()
    failed: list[BaseException] = []

    async def hold() -> None:
        try:
            async with agent.router.lifespan_context(agent):
                started.set()
                await stop.wait()
        except BaseException as e:
            failed.append(e)
            started.set()
            if not isinstance(e, Exception):
                raise

    task = asyncio.create_task(hold(), name="native-agent-lifespan")
    try:
        await started.wait()
    except BaseException:
        stop.set()  # the caller went away: the lifespan ends as soon as it has started
        raise
    if failed:
        raise failed[0]
    return _Entry(agent, stop, task)


async def _close(entry: _Entry) -> None:
    """End the app's lifespan. Whoever awaits this may be cancelled: that is passed on (the
    lifespan still ends, `stop` is set)."""
    entry.stop.set()
    try:
        await asyncio.shield(entry.task)  # a cancelled closer never cuts the lifespan's exit
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
        log.warning("a native agent app's lifespan was cancelled")
    except Exception:
        log.exception("a native agent app didn't close cleanly")


async def _retire(entry: _Entry) -> None:
    entry.stale = True
    if entry.in_flight == 0:
        await _close(entry)


async def _app_for(app: FastAPI, r: Resolved) -> _Entry:
    cache: dict[tuple[str, str, str], _Entry] = app.state.native_apps
    key = r.cache_key()
    entry = cache.get(key)
    if entry is None:
        async with app.state.native_apps_lock:
            entry = cache.get(key)
            if entry is None:
                entry = await _make(app, r)
                cache[key] = entry  # first: a cancelled caller never leaves it unowned
                for old_key in [k for k in cache if k[0] == key[0] and k != key]:
                    await _retire(cache.pop(old_key))  # an older build or secret of this agent
                for old_key in [k for k, e in cache.items() if e.in_flight == 0 and k != key]:
                    if len(cache) <= APPS_MAX:
                        break
                    await _retire(cache.pop(old_key))
    else:
        cache[key] = cache.pop(key)  # most recently used last
    entry.in_flight += 1
    return entry


async def _make(app: FastAPI, r: Resolved) -> _Entry:
    try:
        config = await agent_config.for_build(app, r.build_id)
    except ValueError:
        raise Unreadable from None
    agent = create_agent_app(
        config,
        r.scope,
        sessionmaker=app.state.sessionmaker,
        model_http=app.state.native_model_http,
        tools_http=app.state.native_tools_http,
        model_token=r.model_token,
        agent_key_check=_key_check(r.key_hash),
        build_id=r.build_id,
        public_url=r.public_url,
        run_slot=_run_slot(app, r.payer_id),
        host=app,
    )
    return await _open_app(agent)


def _run_slot(app: FastAPI, payer_id: str) -> Callable[[], Callable[[], None] | None]:
    """A slot of the ceilings for one of the agent's A2A runs (the settings read each time)."""

    def take() -> Callable[[], None] | None:
        settings = app.state.settings
        return app.state.native_runs.take(
            payer_id, settings.agent_runs_per_owner_max, settings.agent_runs_max
        )

    return take


async def forget(app: FastAPI, name: str) -> None:
    """Close the agent apps cached for the scope `name` (a Try session that ended): each
    closes once its last request ends."""
    cache: dict[tuple[str, str, str], _Entry] | None = getattr(app.state, "native_apps", None)
    if not cache:
        return
    async with app.state.native_apps_lock:
        for key in [k for k in cache if k[0] == name]:
            await _retire(cache.pop(key))


async def _done(entry: _Entry) -> None:
    entry.in_flight -= 1
    if entry.stale and entry.in_flight == 0:
        await _close(entry)


async def shutdown(app: FastAPI) -> None:
    """Close every cached agent app (the API is stopping)."""
    cache = getattr(app.state, "native_apps", None)
    if not cache:
        return
    entries = list(cache.values())
    cache.clear()
    for entry in entries:
        entry.stale = True
        await _close(entry)


async def close(app: FastAPI) -> None:
    """Shutdown: the agent apps, then the router's clients."""
    try:
        await shutdown(app)
    finally:
        for name in ("native_http", "native_model_http", "native_tools_http"):
            client = getattr(app.state, name, None)
            if client is not None:
                try:
                    await client.aclose()
                except Exception:
                    log.exception("could not close %s", name)


# --- the ceilings ---------------------------------------------------------------------------


@dataclass
class _Ceilings:
    total: int = 0
    owners: dict[str, int] = field(default_factory=dict)

    def take(self, owner_id: str, per_owner: int, most: int) -> Callable[[], None] | None:
        if self.total >= most or self.owners.get(owner_id, 0) >= per_owner:
            return None
        self.total += 1
        self.owners[owner_id] = self.owners.get(owner_id, 0) + 1
        released = False

        def release() -> None:
            nonlocal released
            if released:
                return
            released = True
            self.total -= 1
            left = self.owners.get(owner_id, 1) - 1
            if left > 0:
                self.owners[owner_id] = left
            else:
                self.owners.pop(owner_id, None)

        return release


def _counted(method: str, path: str) -> bool:
    return method == "POST" and _COUNTED.fullmatch(path) is not None


def _holds_key(scope: Scope, key_hash: str) -> bool:
    """Whether the request carries this agent's key the way the agent reads it (the first
    Authorization header, `Bearer <key>`): only such a request counts against a ceiling, so
    a wrong or missing key still gets the agent's own 401."""
    for name, value in scope["headers"]:
        if name == b"authorization":
            if not value.startswith(b"Bearer ") or len(value) == len(b"Bearer "):
                return False
            try:
                key = value[len(b"Bearer ") :].decode("ascii")
            except UnicodeDecodeError:
                return False
            return _key_check(key_hash)(key)
    return False


# --- the router -----------------------------------------------------------------------------


def split(path: str) -> tuple[AgentScope, str] | None:
    """`/native/<project>/<env>/<session>/<rest>` -> (its scope, `/<rest>`)."""
    if not path.startswith(_PREFIX):
        return None
    parts = path[1:].split("/", 4)
    if len(parts) < 4:
        return None
    scope = parse("/".join(parts[:4]))
    if scope is None or (scope.env == "deployed" and scope.session):
        return None
    if scope.env != "deployed" and not scope.session:
        return None
    return scope, "/" + (parts[4] if len(parts) == 5 else "")


async def _answer(send: Send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def build_router(app: FastAPI) -> ASGIApp:
    async def router(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":  # nothing to start: agent apps open on first use
            while (message := await receive())["type"] != "lifespan.shutdown":
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
            await send({"type": "lifespan.shutdown.complete"})
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        found = split(scope["path"])
        if found is None:
            await _answer(send, 404, NOT_DEPLOYED_MESSAGE)
            return
        agent_scope, agent_path = found
        prefix = ("/" + agent_scope.name()).encode()
        raw = scope.get("raw_path") or b""
        inner = {
            **scope,
            "path": agent_path,
            "raw_path": raw[len(prefix) :] if raw.startswith(prefix) else agent_path.encode(),
        }
        if agent_scope.env == "check":
            check = app.state.native_checks.get(agent_scope.name())
            if check is None:
                await _answer(send, 404, NOT_DEPLOYED_MESSAGE)
                return
            await check(inner, receive, send)
            return
        started = False

        async def tracked(message: Any) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await _serve(app, agent_scope, agent_path, inner, receive, tracked)
        except Exception:
            # The cause goes to the server log only; the caller gets the plain sentence a
            # container that can't answer gets (or, once the agent has answered, its answer).
            log.exception("the native agent at %s couldn't answer", agent_scope.name())
            if not started:
                await _answer(send, 503, NOT_RUNNING_MESSAGE)

    return router


async def _is_task_agent(app: FastAPI, r: Resolved) -> bool:
    """A task agent's requests never count against the run ceilings: its tasks count in
    their own admission (`agents.task.admission`), however they arrive (REST, MCP, A2A)."""
    try:
        config = await agent_config.for_build(app, r.build_id)
    except ValueError:
        return False  # unreadable: `_app_for` answers 409
    except Exception as e:  # noqa: BLE001  (any other failure: `_app_for` answers it)
        log.warning("could not read a build to tell its template: %s", type(e).__name__)
        return False
    return config.template == "task"


async def _serve(
    app: FastAPI,
    agent_scope: AgentScope,
    agent_path: str,
    inner: Scope,
    receive: Receive,
    send: Send,
) -> None:
    try:
        resolved = await resolve(app, agent_scope)
    except Unreadable:
        await _answer(send, 409, UNREADABLE_MESSAGE)
        return
    if resolved is None:
        await _answer(send, 404, NOT_DEPLOYED_MESSAGE)
        return
    release: Callable[[], None] | None = None
    if (
        _counted(inner["method"], agent_path)
        and _holds_key(inner, resolved.key_hash)
        and not await _is_task_agent(app, resolved)
    ):
        settings = app.state.settings
        release = app.state.native_runs.take(
            resolved.payer_id, settings.agent_runs_per_owner_max, settings.agent_runs_max
        )
        if release is None:
            await _answer(send, 429, TOO_MANY_MESSAGE)
            return
    try:
        try:
            entry = await _app_for(app, resolved)
        except Unreadable:
            await _answer(send, 409, UNREADABLE_MESSAGE)
            return
        try:
            await entry.app(inner, receive, send)
        finally:
            await _done(entry)
    finally:
        if release is not None:
            release()
