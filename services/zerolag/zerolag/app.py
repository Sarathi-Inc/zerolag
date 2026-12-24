import asyncio
import logging
import os
import signal
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from zerolag.accounts.admin_routes import router as admin_router
from zerolag.accounts.invites import seed_invites
from zerolag.accounts.routes import router as auth_router
from zerolag.agents import migrate as agent_moves
from zerolag.agents import router as native_router
from zerolag.agents.migrate_routes import router as agent_moves_router
from zerolag.agents.streaming import StreamingASGITransport
from zerolag.agents.target import NativeAwareTarget
from zerolag.agents.task import admission as task_admission
from zerolag.agents.task import durable as task_durable
from zerolag.agents.task import service as task_service
from zerolag.assistant import runtime as jobs
from zerolag.assistant.routes import router as assistant_router
from zerolag.autonomy import pools
from zerolag.autonomy import watcher as _watcher  # noqa: F401  (registers the watch tick)
from zerolag.autonomy.routes import account_router as notices_router
from zerolag.autonomy.routes import router as autonomy_router
from zerolag.browser import runs as browser_runs
from zerolag.browser.routes import router as browser_router
from zerolag.builder import turns as builder_turns
from zerolag.builder.capabilities import router as capabilities_router
from zerolag.builder.routes import router as projects_router
from zerolag.config import Settings
from zerolag.connections.approval_routes import router as approvals_router
from zerolag.connections.approval_routes import sweep_forever
from zerolag.connections.routes import router as connections_router
from zerolag.db import make_engine, make_sessionmaker
from zerolag.employees.routes import router as employees_router
from zerolag.feedback import sync as _feedback_sync  # noqa: F401  (registers the sync tick)
from zerolag.feedback.routes import router as feedback_router
from zerolag.feedback.routes import shared_router as shared_feedback_router
from zerolag.generate.build import recover_interrupted, stop_builds
from zerolag.generate.routes import router as builds_router
from zerolag.handoffs.routes import router as handoffs_router
from zerolag.handoffs.routes import trace_router as handoff_trace_router
from zerolag.home.routes import router as home_router
from zerolag.improve import run as improve_run
from zerolag.improve.routes import router as improve_router
from zerolag.knowledge.agent_routes import router as knowledge_agent_router
from zerolag.knowledge.jobs import models as knowledge_models
from zerolag.knowledge.jobs import recover_jobs, stop_jobs
from zerolag.knowledge.ontology_routes import router as knowledge_ontology_router
from zerolag.knowledge.routes import router as knowledge_router
from zerolag.knowledge.wiki_routes import router as knowledge_wiki_router
from zerolag.memory import tick as _memory_tick  # noqa: F401  (registers the retention tick)
from zerolag.memory.routes import router as memory_router
from zerolag.models_catalog.catalog import Catalog
from zerolag.models_catalog.routes import router as models_router
from zerolag.models_catalog.routing import load_provider_base_urls, load_provider_keys
from zerolag.orgs.routes import router as orgs_router
from zerolag.orgs.share_routes import router as share_router
from zerolag.outside import a2a as outside_a2a
from zerolag.outside import account_mcp
from zerolag.outside import mcp as outside_mcp
from zerolag.outside import routes as outside_routes
from zerolag.outside.owner_routes import router as outside_owner_router
from zerolag.outside.request_routes import router as token_requests_router
from zerolag.outside.token_routes import router as personal_tokens_router
from zerolag.proxy.routes import GATEWAY_PREFIX, LEGACY_PREFIX
from zerolag.proxy.routes import router as proxy_router
from zerolag.proxy.token_routes import router as token_router
from zerolag.public_api import catch_all_router as v1_catch_all
from zerolag.public_api import on_invalid as v1_on_invalid
from zerolag.public_api import router as v1_router
from zerolag.public_api.reference import router as docs_reference_router
from zerolag.runtime import activity, deploy, inprocess, preview
from zerolag.runtime import proxy as agent_proxy
from zerolag.runtime.agents import AGENT_TIMEOUT_S
from zerolag.runtime.target import DeployTarget, default_target
from zerolag.sharing.routes import router as sharing_router
from zerolag.skills import library as skills_library
from zerolag.skills.routes import agent_router as skills_agent_router
from zerolag.skills.routes import router as skills_router
from zerolag.teams.build import recover_team_builds
from zerolag.teams.routes import router as teams_router
from zerolag.tool_skills import router as tool_skills_router
from zerolag.tools import extract_pool
from zerolag.tools.routes import router as tools_router
from zerolag.tools.routes import tool_http
from zerolag.usage.routes import router as usage_router
from zerolag.versions import rebuild_check
from zerolag.versions.routes import router as versions_router

STARTER_SKILLS_DIR = Path(__file__).resolve().parents[3] / "skills"

log = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    try:
        await recover_interrupted(app)
    except Exception:
        log.exception("could not mark interrupted builds as failed")
    try:
        await builder_turns.recover(app)  # a token's turn cut off by a restart ends failed
    except Exception:
        log.exception("could not mark interrupted builder turns as failed")
    try:
        await recover_team_builds(app)  # after the builds: a team build resumes on retry
    except Exception:
        log.exception("could not mark interrupted team builds as failed")
    try:
        await rebuild_check.recover(app)  # an interrupted rebuild check waits to run again
    except Exception:
        log.exception("could not recover interrupted rebuild checks")
    try:
        Path(app.state.settings.knowledge_dir).mkdir(parents=True, exist_ok=True)
    except OSError:
        log.exception("could not create the knowledge storage directory")
    try:
        await recover_jobs(app)  # running ingest jobs queue again; the runner drains the queue
    except Exception:
        log.exception("could not recover knowledge ingest jobs")
    try:
        await browser_runs.recover(app)  # interrupted browser jobs end; sessions close
    except Exception:
        log.exception("could not recover browser jobs")
    try:
        async with app.state.sessionmaker() as session:
            await skills_library.sync_starters(session, STARTER_SKILLS_DIR)
            await session.commit()
    except Exception:
        log.exception("could not sync the starter skills")
    try:
        async with app.state.sessionmaker() as session:
            await seed_invites(session, app.state.settings)
            await session.commit()
    except Exception:
        log.exception("could not seed invites")
    # Try sessions' and build checks' rows (their tasks too) go before DBOS launches, so
    # neither DBOS nor `recover` carries on with a task of theirs; orphaned preview
    # containers go; the idle reaper starts.
    await preview.startup(app)
    await _start_jobs(app)  # the Assistant's durable jobs: unfinished ones resume
    task_durable.resume_steps()
    task_service.set_draining(app, False)
    app.state.stop_signal_at = None
    # task agents' tasks, on the same DBOS: recovery, then admission every 2 s
    admitting = await _start_task_agents(app)
    # draining starts at SIGTERM, before uvicorn waits for open streams
    restore_signals = drain_on_signals(app) if admitting is not None else _no_restore
    await deploy.startup(app)  # deployed agents keep running; vanished ones are marked failed
    await agent_moves.startup(app)  # a move run cut short by the restart: `interrupted`
    sweeper = asyncio.create_task(sweep_forever(app))  # approvals expire; stuck runs fail
    warm = (
        asyncio.create_task(_warm_knowledge_models(app))
        if app.state.settings.knowledge_warm_models
        else None
    )
    try:
        async with (
            app.state.outside_mcp.session_manager.run(),  # employees' MCP surface
            app.state.account_mcp.session_manager.run(),  # personal tokens' `/mcp`
        ):
            yield
    finally:
        if admitting is not None:  # the API is stopping: refuse new tasks, let running steps end
            try:  # the signal handler did this at SIGTERM; this is the fallback
                task_service.set_draining(app, True)
            except Exception:
                log.exception("could not start draining the task agents")
            try:  # measured from SIGTERM: uvicorn's wait came out of the same grace period
                await task_durable.drain(drain_budget(app))
            except Exception:
                log.exception("could not drain the task agents")
        restore_signals()
        sweeper.cancel()
        if warm is not None:
            warm.cancel()
        if admitting is not None:
            admitting.cancel()
        try:
            await jobs.shutdown()  # unfinished jobs stay pending and resume on the next start
        except Exception:
            log.exception("could not stop the Assistant's jobs")
        task_durable.resume_steps()  # nothing runs now; a later start in this process is clear
        try:
            await browser_runs.shutdown(app)
        except Exception:
            log.exception("could not stop browser jobs")
        try:
            try:
                await preview.shutdown(app)
            finally:
                await deploy.shutdown(app)
        finally:
            try:
                await improve_run.stop_all()  # before builds: a run awaits its candidate build
                await pools.stop_all()  # each records the restart and frees its run slot
                await rebuild_check.stop_all()  # each goes back to pending
                await builder_turns.stop_all()  # each ends failed at the next start
                await stop_builds()
                await stop_jobs(app)
            finally:
                try:
                    await extract_pool.shutdown()  # read_page's extraction workers
                finally:
                    await _close_owned(app)


async def _warm_knowledge_models(app: FastAPI) -> None:
    """Loads the knowledge search models in the background at start (downloading them on a
    fresh cache), so the first search after a restart isn't slowed past the tool timeout."""
    try:
        embedder, reranker = await knowledge_models(app)
        await asyncio.to_thread(embedder.embed_query, "warm up")
        load = getattr(reranker, "_load", None)
        if load is not None:
            await asyncio.to_thread(load)
        log.info("knowledge models ready")
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("could not load the knowledge models in advance")


async def _start_jobs(app: FastAPI) -> None:
    """DBOS for the Assistant's jobs (its own system database). Not with
    ZEROLAG_RUNTIME=inprocess: DBOS is one per process and in-process task agents hold it.
    Not without ZEROLAG_SECRET_KEY: jobs keep the person's data encrypted."""
    target = getattr(app.state.target, "inner", app.state.target)  # through NativeAwareTarget
    if isinstance(target, inprocess.InProcessTarget):
        log.warning("ZEROLAG_RUNTIME=inprocess: the Assistant is off in this process")
        return
    if not jobs.enabled(app):
        log.warning("ZEROLAG_SECRET_KEY is unset: the Assistant is off")
        return
    try:
        await jobs.launch(app, ticks=True)  # with AI employees' routines, every minute
    except Exception:
        log.exception("could not start the Assistant's job runtime")


def _no_restore() -> None:
    return None


# The stop's timeline, from SIGTERM: uvicorn waits up to 20 s for open requests
# (--timeout-graceful-shutdown), then running task steps get up to `task_drain_s` (15 s) but
# never past DRAIN_DEADLINE_S after SIGTERM, then DBOS and the closers stop. The container's
# stop_grace_period (45 s) leaves them at least 15 s after that deadline.
DRAIN_DEADLINE_S = 30.0


def drain_budget(app: FastAPI, now: float | None = None) -> float:
    """How long the stop gives running task steps: `task_drain_s`, cut so the drain ends by
    DRAIN_DEADLINE_S after SIGTERM (when the signal handler saw one; else the whole
    `task_drain_s`)."""
    drain = app.state.settings.task_drain_s
    at = getattr(app.state, "stop_signal_at", None)
    if at is None:
        return drain
    now = time.monotonic() if now is None else now
    return max(0.0, min(drain, at + DRAIN_DEADLINE_S - now))


def drain_on_signals(app: FastAPI) -> Callable[[], None]:
    """At SIGTERM and SIGINT, before uvicorn's own wait for open connections: new tasks get a
    503, open event streams end (clients reconnect with their last id) and no new step starts;
    then the previous handler (uvicorn's) runs, and the stop's clock starts (`drain_budget`).
    The lifespan's stop then drains the running steps. Returns what puts the old handlers back. Off the main thread (tests) it does
    nothing: signals can't be set there."""
    previous: dict[int, Any] = {}

    def handler(signum: int, frame: Any) -> None:
        if getattr(app.state, "stop_signal_at", None) is None:  # the stop's clock starts here
            app.state.stop_signal_at = time.monotonic()
        task_service.set_draining(app, True)
        task_durable.pause_steps()
        old = previous.get(signum)
        if callable(old):
            old(signum, frame)
        elif old == signal.SIG_DFL:  # nobody handled it before: the default is to stop
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            previous[sig] = signal.signal(sig, handler)
        except ValueError:  # not the main thread
            previous.clear()
            return _no_restore

    def restore() -> None:
        for sig, old in previous.items():
            try:
                if signal.getsignal(sig) is handler and old is not None:
                    signal.signal(sig, old)
            except ValueError:
                pass

    app.state.signal_drain = handler
    return restore


async def _start_task_agents(app: FastAPI) -> asyncio.Task | None:
    """Task agents run on the jobs' DBOS: the startup recovery pass, then admission every
    2 s (queued tasks start as slots free). Nothing while DBOS isn't running here."""
    if not jobs.running(app):
        return None
    try:
        report = await task_durable.recover(app)
        log.info("task agents recovered: %s", report)
    except Exception:
        log.exception("could not recover task agents' tasks")
    return asyncio.create_task(task_admission.run_admission(app))


async def _close_owned(app: FastAPI) -> None:
    """Close what create_app made itself (never a client or target a caller passed in)."""
    for close in app.state.owned:
        try:
            await close()
        except Exception:
            log.exception("could not close a client on shutdown")


def _agent_client(target: DeployTarget | None) -> httpx.AsyncClient:
    """Zerolag's own calls to agent containers: no cookies kept, no env proxy."""
    kw: dict[str, Any] = {
        "timeout": AGENT_TIMEOUT_S,
        "cookies": agent_proxy.no_cookies(),
        "trust_env": False,
    }
    client = getattr(target, "client", None)
    return client(**kw) if client is not None else httpx.AsyncClient(**kw)


def create_app(
    settings: Settings | None = None,
    *,
    upstream: httpx.AsyncClient | None = None,
    provider_keys: Mapping[str, str] | None = None,
    base_urls: Mapping[str, str] | None = None,
    target: DeployTarget | None = None,
    agent_http: httpx.AsyncClient | None = None,
) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(title="Zerolag", lifespan=_lifespan)
    engine = make_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.catalog = Catalog.load(settings.models_config)
    env_file = settings.model_config["env_file"]
    if provider_keys is None:
        keys = load_provider_keys(app.state.catalog, env_file=env_file, environ=os.environ)
    else:
        keys = dict(provider_keys)
    # Explicit keys (tests) never read .env for base-URL overrides either.
    if base_urls is None and provider_keys is None:
        app.state.base_urls = load_provider_base_urls(
            app.state.catalog, env_file=env_file, environ=os.environ
        )
    else:
        app.state.base_urls = dict(base_urls or {})
    if anthropic_key := settings.anthropic_api_key.get_secret_value():
        keys["anthropic"] = anthropic_key
    app.state.provider_keys = keys
    app.state.upstream = upstream or httpx.AsyncClient()
    app.state.owned = []  # async closers for what this function made, run on shutdown
    # Where agent containers run; LocalDocker connects on first use, not here.
    # ZEROLAG_RUNTIME=inprocess (e2e/dev only) serves agents inside this process instead.
    if target is None and (target := inprocess.from_env(os.environ)) is not None:
        app.state.owned.append(target.aclose)
    target = target if target is not None else default_target(settings.docker_network)
    # Native agents (chat and io inside Zerolag) answer through the wrapper; containers
    # go to `target` as before.
    app.state.target = NativeAwareTarget(target, app)
    # Zerolag's own calls to agent containers (tests pass FakeTarget's transport).
    if agent_http is None:
        agent_http = _agent_client(app.state.target)
        app.state.owned.insert(0, agent_http.aclose)
    app.state.agent_http = agent_http
    # The native router: every chat and io agent served inside this process, in-process only.
    native_router.init_state(app)
    app.state.native_http = httpx.AsyncClient(
        transport=StreamingASGITransport(native_router.build_router(app)),
        base_url=native_router.NATIVE_BASE,
        cookies=agent_proxy.no_cookies(),
        trust_env=False,
        timeout=AGENT_TIMEOUT_S,
    )
    app.state.owned.insert(0, lambda: native_router.close(app))  # first: before the gateway
    app.state.agent_images = set()  # image tags built by this process
    preview.init_state(app)
    deploy.init_state(app)
    outside_routes.init_state(app)
    app.state.outside_mcp, _ = outside_mcp.build(app)
    app.state.account_mcp, _ = account_mcp.build(app)
    browser_runs.init_state(app, settings)  # hidden without Browserbase keys
    app.state.assistant_model_caller = jobs.gateway_model_caller  # tests script the model
    # The tool gateway's client factory for internal calls (never honours env proxies) and
    # DNS resolver for public fetches (None: the system resolver). Tests replace both.
    app.state.tools_http = tool_http
    app.state.tools_resolver = None
    app.state.skills_http = None  # None: public_fetch's pinned client; tests stub it

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(agent_moves_router)
    app.include_router(token_router)
    app.include_router(proxy_router, prefix=GATEWAY_PREFIX)
    app.include_router(proxy_router, prefix=LEGACY_PREFIX, include_in_schema=False)
    app.include_router(usage_router)
    app.include_router(home_router)
    app.include_router(models_router)
    app.include_router(capabilities_router)
    app.include_router(docs_reference_router)  # public: the /v1 and /mcp reference
    app.include_router(projects_router)
    app.include_router(sharing_router)
    app.include_router(builds_router)
    app.include_router(teams_router)
    app.include_router(preview.router)
    app.include_router(deploy.router)
    app.include_router(versions_router)
    app.include_router(feedback_router)
    app.include_router(shared_feedback_router)
    app.include_router(improve_router)
    app.include_router(autonomy_router)
    app.include_router(notices_router)
    app.include_router(activity.router)
    app.include_router(connections_router)
    app.include_router(approvals_router)
    app.include_router(browser_router)
    app.include_router(assistant_router)
    app.include_router(employees_router)
    app.include_router(outside_owner_router)
    app.include_router(handoffs_router)
    app.include_router(handoff_trace_router)
    app.include_router(personal_tokens_router)
    app.include_router(token_requests_router)
    app.include_router(memory_router)
    app.include_router(orgs_router)
    app.include_router(share_router)
    app.include_router(skills_router)
    app.include_router(skills_agent_router)
    app.include_router(knowledge_ontology_router)  # before /api/knowledge/{…} patterns
    app.include_router(knowledge_router)
    app.include_router(knowledge_wiki_router)  # a collection's editors and shares
    app.include_router(knowledge_agent_router)  # outside /api: a zlm_ agent token, like /tools
    app.include_router(tools_router)  # outside /api: a zlm_ model token, like the gateway
    app.include_router(v1_router)  # public, versioned: a personal token (zlp_) applies
    app.include_router(tool_skills_router)  # public, outside /api: skills for your AI tool
    app.include_router(agent_proxy.router)  # public, outside /api: the agent's own key applies
    app.router.routes.append(outside_mcp.route(app.state.outside_mcp))  # before REST's catch-all
    app.router.routes.append(account_mcp.route(app.state.account_mcp))  # the exact path `/mcp`
    app.router.routes.extend(outside_a2a.build(app))  # the same
    app.include_router(outside_routes.router)  # public, outside /api: an employee key applies
    app.include_router(v1_catch_all)  # last: any other /v1 path or method is a 404 sentence
    app.add_exception_handler(RequestValidationError, v1_on_invalid)  # other paths: FastAPI's

    return app
