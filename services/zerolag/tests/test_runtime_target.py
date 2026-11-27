import io
import tarfile
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from zerolag.app import create_app
from zerolag.config import Settings
from zerolag.runtime import images, target
from zerolag.runtime.target import (
    UNAVAILABLE_MESSAGE,
    FakeTarget,
    LocalDocker,
    RuntimeUnavailable,
    Unavailable,
)

FILES = {
    "Dockerfile": "FROM python:3.12-slim\n",
    "app/main.py": "print('hi')\n",
    "tests/cases.yaml": "- example: 0\n",
    "prompt.md": "Be kind — always.\n",
}
LABELS = {"zerolag.owner": "usr_1", "zerolag.project": "prj_1"}


def agent_app() -> FastAPI:
    app = FastAPI()

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


# --- build context --------------------------------------------------------------------------


def test_context_holds_every_file() -> None:
    data = images.context(FILES)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = tar.getnames()
        assert sorted(names) == sorted(FILES)
        for path, content in FILES.items():
            member = tar.extractfile(path)
            assert member is not None
            assert member.read().decode() == content


@pytest.mark.parametrize("bad", ["/etc/passwd", "../escape", "a/../../b", ""])
def test_context_rejects_paths_outside_the_package(bad: str) -> None:
    with pytest.raises(ValueError):
        images.context({bad: "x", "Dockerfile": "FROM scratch\n"})


def test_context_needs_a_dockerfile() -> None:
    with pytest.raises(ValueError):
        images.context({"app/main.py": "x"})


def test_image_tag() -> None:
    assert images.image_tag("refund-helper", "bld_1") == "zerolag-agent/refund-helper:bld_1"


def test_container_name() -> None:
    assert target.container_name("preview", "refund-helper") == "zl-preview-refund-helper"
    with pytest.raises(ValueError):
        target.container_name("other", "x")


# --- fake target ----------------------------------------------------------------------------


async def test_fake_target_lifecycle() -> None:
    fake = FakeTarget(app=agent_app())
    image = await fake.build("zerolag-agent/a:bld_1", FILES)
    assert fake.images["zerolag-agent/a:bld_1"] == FILES and image
    assert await fake.status("zl-preview-a") == "missing"

    cid = await fake.run("zl-preview-a", "zerolag-agent/a:bld_1", {"K": "v"}, LABELS, "preview")
    assert cid
    assert await fake.status("zl-preview-a") == "running"
    assert fake.containers["zl-preview-a"].env == {"K": "v"}
    assert fake.containers["zl-preview-a"].labels["zerolag.managed"] == "true"
    assert fake.containers["zl-preview-a"].labels["zerolag.role"] == "preview"
    url = await fake.url("zl-preview-a")
    assert url == "http://zl-preview-a:8000"

    async with fake.client() as client:
        r = await client.get(f"{url}/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}

    await fake.stop("zl-preview-a")
    assert await fake.status("zl-preview-a") == "exited"
    async with fake.client() as client:
        with pytest.raises(httpx.ConnectError):
            await client.get(f"{url}/health")

    await fake.remove("zl-preview-a")
    assert await fake.status("zl-preview-a") == "missing"
    await fake.stop("zl-preview-a")  # missing is a no-op
    await fake.remove("zl-preview-a")


async def test_fake_target_app_factory_sees_env() -> None:
    seen: list[dict[str, str]] = []

    def factory(env: dict[str, str]) -> FastAPI:
        seen.append(env)
        return agent_app()

    fake = FakeTarget(app_factory=factory)
    await fake.run("zl-deployed-a", "img", {"AGENT_API_KEY": "k"}, LABELS, "deployed")
    assert seen == [{"AGENT_API_KEY": "k"}]


async def test_fake_remove_orphans_keeps_and_scopes_by_role() -> None:
    fake = FakeTarget(app=agent_app())
    for name, role in [
        ("zl-preview-a", "preview"),
        ("zl-preview-b", "preview"),
        ("zl-deployed-a", "deployed"),
    ]:
        await fake.run(name, "img", {}, LABELS, role)
    await fake.remove_orphans("preview", keep={"zl-preview-b"})
    assert set(fake.containers) == {"zl-preview-b", "zl-deployed-a"}


# --- local docker with a stubbed client -----------------------------------------------------


class StubContainer:
    def __init__(self, name: str, labels: dict[str, str], status: str = "running") -> None:
        self.name = name
        self.id = f"id-{name}"
        self.labels = labels
        self.status = status
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def stop(self, **kw: Any) -> None:
        self.calls.append(("stop", kw))
        self.status = "exited"

    def remove(self, **kw: Any) -> None:
        self.calls.append(("remove", kw))


class StubContainers:
    def __init__(self) -> None:
        self.items: list[StubContainer] = []
        self.run_kwargs: dict[str, Any] = {}
        self.list_filters: list[dict[str, Any]] = []

    def run(self, image: str, **kw: Any) -> StubContainer:
        self.run_kwargs = {"image": image, **kw}
        c = StubContainer(kw["name"], kw["labels"])
        self.items.append(c)
        return c

    def list(self, all: bool = False, filters: dict[str, Any] | None = None) -> list[StubContainer]:
        # Deliberately ignores the filters: LocalDocker must re-check labels itself.
        assert all is True
        self.list_filters.append(filters or {})
        return list(self.items)


class StubImage:
    id = "sha256:abc"


class StubImages:
    def __init__(self) -> None:
        self.build_kwargs: dict[str, Any] = {}

    def build(self, **kw: Any) -> tuple[StubImage, list[dict[str, str]]]:
        self.build_kwargs = kw
        kw["fileobj"].read()
        return StubImage(), [{"stream": "ok"}]


class StubClient:
    def __init__(self) -> None:
        self.containers = StubContainers()
        self.images = StubImages()


def local(client: StubClient) -> LocalDocker:
    return LocalDocker(network="zerolag_default", client_factory=lambda: client)


async def test_local_build_uses_in_memory_context_and_labels() -> None:
    client = StubClient()
    image_id = await local(client).build("zerolag-agent/a:bld_1", FILES)
    assert image_id == "sha256:abc"
    kw = client.images.build_kwargs
    assert kw["custom_context"] is True
    assert kw["tag"] == "zerolag-agent/a:bld_1"
    assert kw["labels"]["zerolag.managed"] == "true"
    assert kw["rm"] is True and kw["forcerm"] is True


@pytest.mark.parametrize(("role", "restart"), [("preview", "no"), ("deployed", "unless-stopped")])
async def test_local_run_applies_labels_and_limits(role: str, restart: str) -> None:
    client = StubClient()
    name = f"zl-{role}-a"
    cid = await local(client).run(name, "zerolag-agent/a:bld_1", {"K": "v"}, LABELS, role)
    assert cid == f"id-{name}"
    kw = client.containers.run_kwargs
    assert kw["image"] == "zerolag-agent/a:bld_1"
    assert kw["name"] == name
    assert kw["detach"] is True
    assert kw["environment"] == {"K": "v"}
    assert kw["labels"] == {
        "zerolag.managed": "true",
        "zerolag.owner": "usr_1",
        "zerolag.project": "prj_1",
        "zerolag.role": role,
    }
    assert kw["network"] == "zerolag_default"
    assert kw["mem_limit"] == "512m"
    assert kw["nano_cpus"] == 1_000_000_000
    assert kw["pids_limit"] == 256
    assert kw["restart_policy"] == {"Name": restart}
    assert "ports" not in kw and "publish_all_ports" not in kw
    assert kw.get("network_mode") is None


async def test_local_run_rejects_bad_role_and_label_override() -> None:
    client = StubClient()
    with pytest.raises(ValueError):
        await local(client).run("zl-x-a", "img", {}, LABELS, "x")
    with pytest.raises(ValueError):
        await local(client).run(
            "zl-preview-a", "img", {}, {**LABELS, "zerolag.managed": "false"}, "preview"
        )


async def test_local_run_replaces_a_managed_container_of_the_same_name() -> None:
    client = StubClient()
    old = StubContainer("zl-deployed-a", {"zerolag.managed": "true", "zerolag.role": "deployed"})
    client.containers.items.append(old)
    await local(client).run("zl-deployed-a", "img", {}, LABELS, "deployed")
    assert ("remove", {"force": True}) in old.calls


async def test_local_never_touches_unlabelled_containers() -> None:
    client = StubClient()
    foreign = StubContainer("zl-preview-a", {"com.docker.compose.project": "other"})
    client.containers.items.append(foreign)
    docker = local(client)
    assert await docker.status("zl-preview-a") == "missing"
    await docker.stop("zl-preview-a")
    await docker.remove("zl-preview-a")
    await docker.remove_orphans("preview", keep=set())
    assert foreign.calls == []
    for filters in client.containers.list_filters:
        assert "zerolag.managed=true" in filters["label"]


async def test_local_status_stop_remove() -> None:
    client = StubClient()
    c = StubContainer("zl-preview-a", {"zerolag.managed": "true", "zerolag.role": "preview"})
    other = StubContainer("zl-preview-ab", {"zerolag.managed": "true", "zerolag.role": "preview"})
    client.containers.items += [other, c]
    docker = local(client)
    assert await docker.status("zl-preview-a") == "running"
    await docker.stop("zl-preview-a")
    assert await docker.status("zl-preview-a") == "exited"
    await docker.remove("zl-preview-a")
    assert ("remove", {"force": True}) in c.calls
    assert other.calls == []  # name filters are substring matches; LocalDocker matches exactly
    assert await docker.url("zl-preview-a") == "http://zl-preview-a:8000"


async def test_local_remove_orphans_only_that_role_and_not_kept() -> None:
    client = StubClient()
    m = {"zerolag.managed": "true"}
    keep = StubContainer("zl-preview-keep", {**m, "zerolag.role": "preview"})
    orphan = StubContainer("zl-preview-old", {**m, "zerolag.role": "preview"})
    deployed = StubContainer("zl-deployed-a", {**m, "zerolag.role": "deployed"})
    foreign = StubContainer("zl-preview-foreign", {"zerolag.role": "preview"})
    client.containers.items += [keep, orphan, deployed, foreign]
    await local(client).remove_orphans("preview", keep={"zl-preview-keep"})
    assert orphan.calls == [("remove", {"force": True})]
    assert keep.calls == [] and deployed.calls == [] and foreign.calls == []
    filters = client.containers.list_filters[-1]
    assert filters == {"label": ["zerolag.managed=true", "zerolag.role=preview"]}


async def test_local_without_a_daemon_is_unavailable() -> None:
    def broken() -> StubClient:
        raise target.docker.errors.DockerException("no socket")

    docker = LocalDocker(network="n", client_factory=broken)
    with pytest.raises(RuntimeUnavailable, match="Docker isn't available"):
        await docker.status("zl-preview-a")


# --- unavailable + app wiring ---------------------------------------------------------------


async def test_unavailable_raises_everywhere() -> None:
    u = Unavailable()
    for call in (
        u.build("t", FILES),
        u.run("n", "i", {}, LABELS, "preview"),
        u.stop("n"),
        u.remove("n"),
        u.status("n"),
        u.url("n"),
        u.remove_orphans("preview", set()),
    ):
        with pytest.raises(RuntimeUnavailable) as err:
            await call
        assert str(err.value) == UNAVAILABLE_MESSAGE
    assert UNAVAILABLE_MESSAGE == (
        "Zerolag can't start agents here — Docker isn't available to the API."
    )


def test_create_app_takes_an_injected_target(settings: Settings) -> None:
    fake = FakeTarget()
    app = create_app(settings, provider_keys={}, target=fake)
    assert app.state.target is fake


def test_create_app_without_docker_is_unavailable(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(target, "docker_available", lambda: False)
    app = create_app(settings, provider_keys={})
    assert isinstance(app.state.target, Unavailable)


def test_create_app_with_docker_is_local_and_lazy(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(target, "docker_available", lambda: True)

    def boom() -> None:
        raise AssertionError("connected at startup")

    monkeypatch.setattr(target.docker, "from_env", boom)
    app = create_app(settings, provider_keys={})
    assert isinstance(app.state.target, LocalDocker)
    assert app.state.target.network == settings.docker_network


def test_docker_available_checks_socket_or_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(target, "DOCKER_SOCKET", tmp_path / "missing.sock")
    assert target.docker_available() is False
    monkeypatch.setenv("DOCKER_HOST", "tcp://docker:2375")
    assert target.docker_available() is True
    monkeypatch.delenv("DOCKER_HOST")
    sock = tmp_path / "docker.sock"
    sock.touch()
    monkeypatch.setattr(target, "DOCKER_SOCKET", sock)
    assert target.docker_available() is True


def test_runtime_settings_defaults() -> None:
    s = Settings(_env_file=None)
    assert s.docker_network == "zerolag_default"
    assert s.agent_gateway_url == "http://api:8000/gateway"
    assert s.public_base_url == "http://localhost:8000"
    assert s.agent_public_url("refund-helper") == "http://localhost:8000/agents/refund-helper"


def test_runtime_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZEROLAG_DOCKER_NETWORK", "net")
    monkeypatch.setenv("ZEROLAG_AGENT_GATEWAY_URL", "http://gw/gateway")
    monkeypatch.setenv("ZEROLAG_PUBLIC_BASE_URL", "https://zl.example/")
    s = Settings(_env_file=None)
    assert (s.docker_network, s.agent_gateway_url) == ("net", "http://gw/gateway")
    assert s.agent_public_url("a") == "https://zl.example/agents/a"
