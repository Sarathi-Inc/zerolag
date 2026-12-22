"""ZEROLAG_RUNTIME=inprocess: the e2e/dev runtime that serves rendered agents in this process."""

import httpx
import httpx2
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from test_generate_runner import Upstream, package
from test_runtime_preview import _login, _ready_project

from zerolag.app import create_app
from zerolag.builder.client import BASE_URL
from zerolag.runtime import inprocess
from zerolag.runtime.inprocess import InProcessTarget
from zerolag.runtime.target import RunFailed, Unavailable

LABELS = {"zerolag.owner": "usr_1", "zerolag.project": "prj_1"}
ENV = {"AGENT_API_KEY": "k", "MODEL_API_KEY": "zlm_x"}


def test_the_mode_is_opt_in_only():
    assert inprocess.from_env({}) is None
    assert inprocess.from_env({"ZEROLAG_RUNTIME": "docker"}) is None
    assert isinstance(inprocess.from_env({"ZEROLAG_RUNTIME": "inprocess"}), InProcessTarget)
    assert inprocess.from_env({"ZEROLAG_RUNTIME": ""}) is None


@pytest.mark.parametrize("value", ["in-process", "Inprocess", "dockr", "kubernetes"])
def test_an_unknown_runtime_is_refused(value):
    with pytest.raises(ValueError, match="ZEROLAG_RUNTIME"):
        inprocess.from_env({"ZEROLAG_RUNTIME": value})


async def test_the_app_closes_what_it_made_on_shutdown(settings, monkeypatch):
    monkeypatch.setenv("ZEROLAG_RUNTIME", "inprocess")
    app = create_app(settings, provider_keys={})
    http = app.state.agent_http
    assert http._trust_env is False  # no HTTP(S)_PROXY detour for calls to agents
    http.cookies.extract_cookies(
        httpx.Response(
            200,
            headers={"Set-Cookie": "a=b; Path=/"},
            request=httpx.Request("GET", "http://zl-preview-x:8000/"),
        )
    )
    assert not http.cookies  # one agent's cookie never rides along to the next call
    files, _ = package()
    await app.state.target.build("zerolag-agent/prj_1:bld_1", files)
    async with app.router.lifespan_context(app):
        await app.state.target.run(
            "zl-deployed-x", "zerolag-agent/prj_1:bld_1", ENV, LABELS, "deployed"
        )
    assert http.is_closed
    assert app.state.target.containers == {}  # the in-process agents were shut down
    await app.state.engine.dispose()

    monkeypatch.setenv("ZEROLAG_RUNTIME", "docker")
    plain = create_app(settings, provider_keys={})
    assert isinstance(plain.state.target.inner, Unavailable)  # docker without a daemon here
    assert plain.state.agent_http._trust_env is False
    await plain.state.agent_http.aclose()
    await plain.state.engine.dispose()


async def test_create_app_selects_it_from_the_env(settings, monkeypatch):
    monkeypatch.delenv("ZEROLAG_RUNTIME", raising=False)
    plain = create_app(settings, provider_keys={})
    assert isinstance(plain.state.target.inner, Unavailable)  # never the default

    monkeypatch.setenv("ZEROLAG_RUNTIME", "inprocess")
    app = create_app(settings, provider_keys={})
    assert isinstance(app.state.target.inner, InProcessTarget)
    # Zerolag's calls to agents reach the in-process containers.
    files, _ = package()
    await app.state.target.build("zerolag-agent/prj_1:bld_1", files)
    await app.state.target.run("zl-preview-x", "zerolag-agent/prj_1:bld_1", ENV, LABELS, "preview")
    r = await app.state.agent_http.get(await app.state.target.url("zl-preview-x") + "/health")
    assert r.status_code == 200
    await app.state.target.remove("zl-preview-x")
    await app.state.agent_http.aclose()
    await app.state.engine.dispose()

    # An explicit target (tests) still wins.
    other = Unavailable()
    assert create_app(settings, provider_keys={}, target=other).state.target.inner is other


async def test_run_serves_the_built_files_and_remove_closes_it():
    t = InProcessTarget()
    files, _ = package()
    await t.build("img:1", files)
    await t.run("zl-preview-a", "img:1", ENV, LABELS, "preview")
    async with t.client() as c:
        assert (await c.get("http://zl-preview-a:8000/health")).status_code == 200
        r = await c.post("http://zl-preview-a:8000/v1/conversations")
        assert r.status_code == 401  # the agent's own bearer auth applies
        agent = t.containers["zl-preview-a"].app
        await t.remove("zl-preview-a")
        assert agent._app is None  # its lifespan ended
        with pytest.raises(httpx.ConnectError):
            await c.get("http://zl-preview-a:8000/health")

    with pytest.raises(RunFailed, match="missing"):
        await t.run("zl-preview-b", "img:nope", ENV, LABELS, "preview")


async def test_replacing_or_sweeping_a_container_closes_the_old_agent():
    t = InProcessTarget()
    files, _ = package()
    await t.build("img:1", files)
    await t.run("zl-preview-a", "img:1", ENV, LABELS, "preview")
    async with t.client() as c:
        await c.get("http://zl-preview-a:8000/health")
        first = t.containers["zl-preview-a"].app
        await t.run("zl-preview-a", "img:1", ENV, LABELS, "preview")
        assert first._app is None
        await c.get("http://zl-preview-a:8000/health")
        second = t.containers["zl-preview-a"].app
        await t.remove_orphans("preview", keep=set())
        assert second._app is None and t.containers == {}
    await t.aclose()


async def test_a_preview_chat_end_to_end(settings, upstream_mock, monkeypatch):
    """The Test tab's path in inprocess mode: start, chat through the gateway, end."""
    Upstream(upstream_mock)
    monkeypatch.setenv("ZEROLAG_RUNTIME", "inprocess")
    key = SecretStr(Fernet.generate_key().decode())  # chat agents need Zerolag's secret key
    settings = settings.model_copy(update={"zerolag_secret_key": key})
    app = create_app(settings, upstream=upstream_mock.client, provider_keys={})
    gateway = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE_URL)
    app.state.target.model_http = gateway  # in e2e the agent reaches the gateway over HTTP
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    try:
        r = await c.post(f"/api/projects/{pid}/preview", json={})
        assert r.status_code == 200, r.text
        conv = (await c.post(f"/api/projects/{pid}/preview/conversations", json={})).json()
        r = await c.post(
            f"/api/projects/{pid}/preview/conversations/{conv['conversation_id']}/messages",
            json={"message": "I want my money back"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["output"] == "Sure, what's your order number?"
        assert (await c.delete(f"/api/projects/{pid}/preview")).status_code == 200
        assert app.state.target.containers == {}
    finally:
        await c.aclose()
        await app.state.target.aclose()
        await gateway.aclose()
        await app.state.agent_http.aclose()
        await app.state.engine.dispose()


async def test_a_deployed_volume_keeps_run_history_across_replacements(upstream_mock, app):
    """The in-process stand-in for `zl-data-<slug>`: a directory per volume that outlives
    its container, so a redeploy still sees the runs. Previews get none."""
    Upstream(upstream_mock)
    gateway = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE_URL)
    t = InProcessTarget(model_http=gateway)
    files, _ = package()
    await t.build("img:1", files)
    # An unknown model token: the gateway refuses it, and the failed run is still recorded.
    env = {**ENV, "MODEL_BASE_URL": app.state.settings.agent_gateway_url}
    auth = {"Authorization": "Bearer k"}
    volumes = {"zl-data-a": "/agent/data"}
    try:
        async with t.client() as c:
            for name, vols in (("zl-deployed-a", volumes), ("zl-preview-a", None)):
                await t.run(name, "img:1", env, LABELS, name.split("-")[1], volumes=vols)
                url = f"http://{name}:8000/v1/runs"
                r = await c.post(url, json={"input": "I want my money back"}, headers=auth)
                assert r.status_code != 401, r.text
                await t.run(name, "img:1", env, LABELS, name.split("-")[1], volumes=vols)
                runs = (await c.get(url, headers=auth)).json()["runs"]
                assert len(runs) == (1 if vols else 0), name
            assert t.containers["zl-deployed-a"].volumes == volumes
            assert set(t.volumes) == {"zl-data-a"}
    finally:
        await t.aclose()
        await gateway.aclose()
    assert t.volume_dir("zl-data-a").exists()  # closing agents never removes a volume


async def test_a_preview_volume_keeps_its_data_across_runs():
    t = InProcessTarget()
    files, _ = package()
    await t.build("img:1", files)
    vol = {"zl-pdata-a": "/agent/data"}
    await t.run("zl-preview-a", "img:1", ENV, LABELS, "preview", volumes=vol)
    async with t.client() as c:
        await c.get("http://zl-preview-a:8000/health")
    where = t.volume_dir("zl-pdata-a")
    assert (where / "runs.db").exists()
    await t.remove("zl-preview-a")
    assert (where / "runs.db").exists()  # kept: the next run finds it again
    await t.run("zl-preview-a", "img:1", ENV, LABELS, "preview", volumes=vol)
    assert t.containers["zl-preview-a"].app.data_dir == where
    await t.aclose()


async def test_remove_volume_keeps_a_volume_not_made_for_a_preview(tmp_path):
    t = InProcessTarget(volume_root=tmp_path)
    t.volumes["zl-pdata-a"] = {**LABELS, "zerolag.managed": "true", "zerolag.role": "deployed"}
    t.volume_dir("zl-pdata-a").mkdir()
    await t.remove_volume("zl-pdata-a")
    assert t.volume_dir("zl-pdata-a").exists() and t.volumes_removed == []
    with pytest.raises(ValueError):
        await t.remove_volume("zl-data-preview-a")  # a deployed agent's (slug `preview-a`)


async def test_only_one_task_agent_runs_dbos_at_a_time(caplog):
    """DBOS is one per process: starting a second task agent stops the first (its container
    shows `exited`) instead of failing with "DBOS is already running in this process."."""
    import asyncio

    from test_generate_task_runner import cases, task_package

    t = InProcessTarget()
    files, _ = task_package(cases())
    await t.build("img:task", files)
    try:
        async with t.client() as c:
            await t.run("zl-deployed-a", "img:task", ENV, LABELS, "deployed")
            assert (await c.get("http://zl-deployed-a:8000/health")).status_code == 200
            first = t.containers["zl-deployed-a"].app
            assert first._app is not None
            await t.run("zl-preview-b", "img:task", ENV, LABELS, "preview")
            assert first._app is None  # closed, so its DBOS is gone
            assert await t.status("zl-deployed-a") == "exited"
            assert "stopping task agent zl-deployed-a" in caplog.text
            assert (await c.get("http://zl-preview-b:8000/health")).status_code == 200
            with pytest.raises(httpx.ConnectError):
                await c.get("http://zl-deployed-a:8000/health")
    finally:
        await t.aclose()
    assert inprocess._dbos_owner is None
    assert await asyncio.to_thread(lambda: "still works") == "still works"


async def test_the_loop_executor_is_restored_before_a_task_agent_stops():
    """DBOS shuts its pool (the loop's default executor while it runs) down at the start of
    its shutdown: other work in the process must already be back on the old executor."""
    import asyncio

    from test_generate_task_runner import cases, task_package

    t = InProcessTarget()
    files, _ = task_package(cases())
    await t.build("img:task", files)
    seen: list[str] = []
    try:
        async with t.client() as c:
            await t.run("zl-preview-a", "img:task", ENV, LABELS, "preview")
            assert (await c.get("http://zl-preview-a:8000/health")).status_code == 200
            agent = t.containers["zl-preview-a"].app
            close = agent.aclose

            async def aclose_then_use_a_thread():
                await close()  # DBOS is down now, and its pool with it
                seen.append(await asyncio.to_thread(lambda: "a thread"))

            agent.aclose = aclose_then_use_a_thread
            await t.remove("zl-preview-a")
    finally:
        await t.aclose()
    assert seen == ["a thread"]
    assert await asyncio.to_thread(lambda: "still works") == "still works"
