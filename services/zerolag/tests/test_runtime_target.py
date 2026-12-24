import io
import tarfile
from typing import Any
from uuid import uuid4

import docker.errors
import httpx
import pytest
import requests
from fastapi import FastAPI

from zerolag.accounts.models import User
from zerolag.app import create_app
from zerolag.builder.models import Project
from zerolag.config import Settings
from zerolag.generate.models import Build, BuildFile
from zerolag.runtime import images, target
from zerolag.runtime.target import (
    UNAVAILABLE_MESSAGE,
    BuildFailed,
    FakeTarget,
    ImageMissing,
    LocalDocker,
    NameConflict,
    RunFailed,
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


@pytest.mark.parametrize(
    "bad", ["/etc/passwd", "../escape", "a/../../b", "", ".", "a//b", "a/./b", "a/", "./a"]
)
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

        self.gone = False  # True: vanished after listing, so docker says NotFound

    def stop(self, **kw: Any) -> None:
        self.calls.append(("stop", kw))
        if self.gone:
            raise docker.errors.NotFound("gone")
        self.status = "exited"

    def remove(self, **kw: Any) -> None:
        self.calls.append(("remove", kw))
        if self.gone:
            raise docker.errors.NotFound("gone")


class StubContainers:
    def __init__(self) -> None:
        self.items: list[StubContainer] = []
        self.run_kwargs: dict[str, Any] = {}
        self.list_filters: list[dict[str, Any]] = []
        self.run_error: Exception | None = None

    def run(self, image: str, **kw: Any) -> StubContainer:
        self.run_kwargs = {"image": image, **kw}
        if self.run_error is not None:
            raise self.run_error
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
        self.error: Exception | None = None

    def build(self, **kw: Any) -> tuple[StubImage, list[dict[str, str]]]:
        self.build_kwargs = kw
        if self.error is not None:
            raise self.error
        kw["fileobj"].read()
        return StubImage(), [{"stream": "ok"}]


class StubNetwork:
    def __init__(self, name: str, labels: dict[str, str] | None = None) -> None:
        self.name = name
        self.attrs = {"Labels": {"zerolag.managed": "true"} if labels is None else labels}


class StubNetworks:
    def __init__(self, existing: list[str] | None = None) -> None:
        self.existing = [StubNetwork(n) for n in existing or []]
        self.created: list[tuple[str, dict[str, Any]]] = []

    def list(self, names: list[str]) -> list[StubNetwork]:
        # Like the daemon: the name filter matches substrings.
        return [n for n in self.existing if any(want in n.name for want in names)]

    def create(self, name: str, **kw: Any) -> None:
        self.created.append((name, kw))
        self.existing.append(StubNetwork(name, kw.get("labels")))


class StubVolume:
    def __init__(self, name: str, labels: dict[str, str] | None) -> None:
        self.name = name
        self.attrs = {"Name": name, "Labels": labels}
        self.removed = False

    def remove(self, **kw: Any) -> None:  # never called: Level 1 never removes volumes
        self.removed = True


class StubVolumes:
    def __init__(self) -> None:
        self.items: dict[str, StubVolume] = {}
        self.created: list[tuple[str, dict[str, Any]]] = []

    def get(self, name: str) -> StubVolume:
        if name not in self.items:
            raise docker.errors.NotFound(f"volume {name} not found")
        return self.items[name]

    def list(self, filters: dict[str, Any] | None = None) -> list[StubVolume]:
        # Like the daemon: every `label` filter ("k=v") must match.
        want = dict(w.split("=", 1) for w in (filters or {}).get("label", []))
        return [
            v
            for v in self.items.values()
            if all(((v.attrs or {}).get("Labels") or {}).get(k) == x for k, x in want.items())
        ]

    def create(self, name: str, **kw: Any) -> StubVolume:
        self.created.append((name, kw))
        # Like the daemon: creating a name that exists returns the existing volume.
        return self.items.setdefault(name, StubVolume(name, kw.get("labels")))


class StubClient:
    def __init__(self, networks: list[str] | None = None) -> None:
        self.containers = StubContainers()
        self.images = StubImages()
        self.networks = StubNetworks(["zerolag_agents"] if networks is None else networks)
        self.volumes = StubVolumes()


def local(client: StubClient) -> LocalDocker:
    return LocalDocker(network="zerolag_agents", client_factory=lambda: client)


async def test_local_build_uses_in_memory_context_and_labels() -> None:
    client = StubClient()
    image_id = await local(client).build("zerolag-agent/a:bld_1", FILES)
    assert image_id == "sha256:abc"
    kw = client.images.build_kwargs
    assert kw["custom_context"] is True
    assert kw["tag"] == "zerolag-agent/a:bld_1"
    assert kw["labels"]["zerolag.managed"] == "true"
    assert kw["rm"] is True and kw["forcerm"] is True
    assert kw["timeout"] == target.BUILD_TIMEOUT_S == 300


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
    assert kw["network"] == "zerolag_agents"
    assert kw["cap_drop"] == ["ALL"]
    assert kw["security_opt"] == ["no-new-privileges"]
    assert kw["mem_limit"] == "512m"
    assert kw["nano_cpus"] == 1_000_000_000
    assert kw["pids_limit"] == 256
    assert kw["restart_policy"] == {"Name": restart}
    assert "ports" not in kw and "publish_all_ports" not in kw
    assert kw.get("network_mode") is None


DATA = {"zl-data-a": "/agent/data"}
VOLUME_LABELS = {
    "zerolag.managed": "true",
    "zerolag.owner": "usr_1",
    "zerolag.project": "prj_1",
    "zerolag.role": "deployed",
}


async def test_local_run_without_volumes_mounts_nothing() -> None:
    client = StubClient()
    await local(client).run("zl-preview-a", "img", {}, LABELS, "preview")
    assert not client.containers.run_kwargs.get("volumes")
    assert client.volumes.created == []


async def test_local_deployed_run_creates_and_mounts_the_data_volume() -> None:
    client = StubClient()
    await local(client).run("zl-deployed-a", "img", {}, LABELS, "deployed", volumes=DATA)
    assert client.volumes.created == [("zl-data-a", {"labels": VOLUME_LABELS})]
    assert client.containers.run_kwargs["volumes"] == {
        "zl-data-a": {"bind": "/agent/data", "mode": "rw"}
    }


async def test_local_reuses_its_own_volume_on_redeploy() -> None:
    client = StubClient()
    docker_target = local(client)
    await docker_target.run("zl-deployed-a", "img", {}, LABELS, "deployed", volumes=DATA)
    await docker_target.run("zl-deployed-a", "img2", {}, LABELS, "deployed", volumes=DATA)
    assert [name for name, _ in client.volumes.created] == ["zl-data-a"]  # made once
    assert client.containers.run_kwargs["volumes"] == {
        "zl-data-a": {"bind": "/agent/data", "mode": "rw"}
    }
    assert not client.volumes.items["zl-data-a"].removed


@pytest.mark.parametrize("labels", [None, {}, {"com.docker.compose.project": "other"}])
async def test_local_refuses_a_volume_it_did_not_make(labels: dict[str, str] | None) -> None:
    client = StubClient()
    client.volumes.items["zl-data-a"] = StubVolume("zl-data-a", labels)
    with pytest.raises(RunFailed, match="A volume that Zerolag didn't create already uses"):
        await local(client).run("zl-deployed-a", "img", {}, LABELS, "deployed", volumes=DATA)
    assert client.containers.run_kwargs == {}
    assert client.volumes.created == []


async def test_local_refuses_another_agents_volume() -> None:
    client = StubClient()
    other = {**VOLUME_LABELS, "zerolag.project": "prj_other"}
    client.volumes.items["zl-data-a"] = StubVolume("zl-data-a", other)
    with pytest.raises(RunFailed, match="another agent"):
        await local(client).run("zl-deployed-a", "img", {}, LABELS, "deployed", volumes=DATA)
    assert client.containers.run_kwargs == {}


async def test_local_reuses_the_volume_of_an_agent_handed_over() -> None:
    """The agent is its project: a volume made under its previous owner (an organisation
    admin handed the agent to a colleague) keeps serving it, run history included."""
    client = StubClient()
    before = {**VOLUME_LABELS, "zerolag.owner": "usr_previous"}
    client.volumes.items["zl-data-a"] = StubVolume("zl-data-a", before)
    await local(client).run("zl-deployed-a", "img", {}, LABELS, "deployed", volumes=DATA)
    assert client.containers.run_kwargs["volumes"] == {
        "zl-data-a": {"bind": "/agent/data", "mode": "rw"}
    }


@pytest.mark.parametrize(
    ("role", "volumes"),
    [
        ("preview", DATA),  # previews keep no history across sessions
        ("deployed", {"other-vol": "/agent/data"}),
        ("deployed", {"zl-data-a": "relative/path"}),
    ],
)
async def test_run_refuses_volumes_it_does_not_manage(role: str, volumes: dict) -> None:
    client = StubClient()
    with pytest.raises(ValueError):
        await local(client).run(f"zl-{role}-a", "img", {}, LABELS, role, volumes=volumes)
    with pytest.raises(ValueError):
        await FakeTarget().run(f"zl-{role}-a", "img", {}, LABELS, role, volumes=volumes)
    assert client.volumes.created == [] and client.containers.run_kwargs == {}


PREVIEW_DATA = {"zl-pdata-a": "/agent/data"}


async def test_a_preview_may_keep_its_own_preview_volume() -> None:
    client = StubClient()
    await local(client).run("zl-preview-a", "img", {}, LABELS, "preview", volumes=PREVIEW_DATA)
    assert client.volumes.created[0][0] == "zl-pdata-a"
    fake = FakeTarget(app=agent_app())
    await fake.run("zl-preview-a", "img", {}, LABELS, "preview", volumes=PREVIEW_DATA)
    assert fake.containers["zl-preview-a"].volumes == PREVIEW_DATA
    assert set(fake.volumes) == {"zl-pdata-a"}
    await fake.remove("zl-preview-a")
    assert "zl-pdata-a" in fake.volumes  # kept, so a restart finds the data again
    with pytest.raises(ValueError):  # a preview never gets a deployed agent's volume
        await fake.run("zl-preview-a", "img", {}, LABELS, "preview", volumes=DATA)


async def test_fake_target_records_volumes() -> None:
    fake = FakeTarget(app=agent_app())
    await fake.run("zl-deployed-a", "img", {}, LABELS, "deployed", volumes=DATA)
    await fake.run("zl-deployed-a", "img", {}, LABELS, "deployed", volumes=DATA)
    await fake.run("zl-preview-a", "img", {}, LABELS, "preview")
    assert fake.containers["zl-deployed-a"].volumes == DATA
    assert fake.containers["zl-preview-a"].volumes == {}
    assert fake.volumes == {"zl-data-a": VOLUME_LABELS}
    await fake.remove("zl-deployed-a")
    assert "zl-data-a" in fake.volumes  # kept: never removed in Level 1


def test_volume_name() -> None:
    assert target.volume_name("refund-helper") == "zl-data-refund-helper"
    assert target.AGENT_DATA == "/agent/data"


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


async def test_local_build_failure_carries_the_log_tail() -> None:
    client = StubClient()
    client.images.error = docker.errors.BuildError(
        "failed", [{"stream": "Step 1/5\n"}, {"error": "pip: no such package"}]
    )
    with pytest.raises(BuildFailed, match="no such package"):
        await local(client).build("t", FILES)


async def test_local_build_timeout_is_build_failed() -> None:
    client = StubClient()
    client.images.error = requests.exceptions.ReadTimeout("slow")
    with pytest.raises(BuildFailed, match="longer than 5 minutes"):
        await local(client).build("t", FILES)


async def test_local_run_name_conflict_with_a_foreign_container() -> None:
    client = StubClient()
    response = requests.Response()
    response.status_code = 409
    client.containers.run_error = docker.errors.APIError("Conflict", response=response)
    with pytest.raises(NameConflict) as err:
        await local(client).run("zl-preview-a", "img", {}, LABELS, "preview")
    assert isinstance(err.value, RuntimeError) and isinstance(err.value, RunFailed)
    assert str(err.value) == (
        "A container that Zerolag didn't create already uses the name zl-preview-a."
    )


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (docker.errors.ImageNotFound("No such image: img"), "The agent image img is missing"),
        (docker.errors.NotFound("network zerolag_agents not found"), "agents network is missing"),
    ],
)
async def test_local_run_missing_image_or_network(error: Exception, message: str) -> None:
    client = StubClient()
    client.containers.run_error = error
    with pytest.raises(RunFailed, match=message) as err:
        await local(client).run("zl-preview-a", "img", {}, LABELS, "preview")
    assert isinstance(err.value, ImageMissing) is isinstance(error, docker.errors.ImageNotFound)


async def test_local_vanished_containers_are_a_no_op() -> None:
    client = StubClient()
    m = {"zerolag.managed": "true", "zerolag.role": "preview"}
    c = StubContainer("zl-preview-a", m)
    orphan = StubContainer("zl-preview-b", m)
    c.gone = orphan.gone = True
    client.containers.items += [c, orphan]
    docker_target = local(client)
    await docker_target.stop("zl-preview-a")
    await docker_target.remove("zl-preview-a")
    await docker_target.remove_orphans("preview", keep=set())
    await docker_target.run("zl-preview-a", "img", {}, LABELS, "preview")  # replace path
    assert ("stop", {"timeout": 10}) in c.calls and ("remove", {"force": True}) in orphan.calls


async def test_local_lost_connection_is_unavailable() -> None:
    client = StubClient()

    def lost(*a: Any, **kw: Any) -> None:
        raise requests.exceptions.ConnectionError("daemon went away")

    client.containers.list = lost  # type: ignore[method-assign]
    with pytest.raises(RuntimeUnavailable, match="Docker isn't available"):
        await local(client).status("zl-preview-a")


async def test_local_never_creates_the_agent_network() -> None:
    """A network made on the fly would not have the API on it: compose makes it."""
    client = StubClient(networks=["zerolag_agents_old"])  # a substring match isn't it
    with pytest.raises(RunFailed) as err:
        await local(client).run("zl-preview-a", "img", {}, LABELS, "preview")
    assert str(err.value) == (
        "Zerolag's agents network is missing — start the stack with docker compose."
    )
    assert client.networks.created == [] and client.containers.items == []


async def test_local_refuses_an_agent_network_it_did_not_make() -> None:
    client = StubClient(networks=[])
    client.networks.existing.append(StubNetwork("zerolag_agents", labels={}))
    with pytest.raises(RunFailed, match="wasn't made by Zerolag"):
        await local(client).run("zl-preview-a", "img", {}, LABELS, "preview")
    assert client.containers.items == []


async def test_local_uses_an_existing_network() -> None:
    client = StubClient(networks=["zerolag_agents"])
    await local(client).run("zl-preview-a", "img", {}, LABELS, "preview")
    assert client.networks.created == []


@pytest.mark.parametrize("missing", ["zerolag.owner", "zerolag.project"])
async def test_run_requires_owner_and_project_labels(missing: str) -> None:
    labels = {k: v for k, v in LABELS.items() if k != missing}
    client = StubClient()
    with pytest.raises(ValueError, match=missing):
        await local(client).run("zl-preview-a", "img", {}, labels, "preview")
    with pytest.raises(ValueError, match=missing):
        await FakeTarget().run("zl-preview-a", "img", {}, labels, "preview")
    assert client.containers.run_kwargs == {}


async def test_package_files_reads_the_build_rows(app: FastAPI) -> None:
    async with app.state.sessionmaker() as s:
        user = User(email=f"{uuid4().hex}@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        project = Project(owner_id=user.id, title="x", prompt="x")
        s.add(project)
        await s.flush()
        build = Build(project_id=project.id, owner_id=user.id, prd_version=1)
        other = Build(project_id=project.id, owner_id=user.id, prd_version=1)
        s.add_all([build, other])
        await s.flush()
        s.add_all([BuildFile(build_id=build.id, path=p, content=c) for p, c in FILES.items()])
        s.add(BuildFile(build_id=other.id, path="other.txt", content="no"))
        await s.commit()
        assert await images.package_files(s, build.id) == FILES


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
    assert app.state.target.inner is fake


def test_create_app_without_docker_is_unavailable(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, real_default_target: Any
) -> None:
    monkeypatch.setattr(target, "docker_available", lambda: False)
    app = create_app(settings, provider_keys={})
    assert isinstance(app.state.target.inner, Unavailable)


def test_create_app_with_docker_is_local_and_lazy(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, real_default_target: Any
) -> None:
    monkeypatch.setattr(target, "docker_available", lambda: True)

    def boom() -> None:
        raise AssertionError("connected at startup")

    monkeypatch.setattr(target.docker, "from_env", boom)
    app = create_app(settings, provider_keys={})
    assert isinstance(app.state.target.inner, LocalDocker)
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
    assert s.docker_network == "zerolag_agents"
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


async def test_remove_volume_only_removes_preview_volumes_zerolag_made() -> None:
    fake = FakeTarget(app=agent_app())
    await fake.run("zl-preview-a", "img", {}, LABELS, "preview", volumes=PREVIEW_DATA)
    await fake.remove_volume("zl-pdata-a")
    await fake.remove_volume("zl-pdata-a")  # gone already: fine
    assert fake.volumes == {} and fake.volumes_removed == ["zl-pdata-a"]
    for name in ("zl-data-a", "other", "zl-pdata-"):
        with pytest.raises(ValueError):
            await fake.remove_volume(name)
    with pytest.raises(ValueError):
        await local(StubClient()).remove_volume("zl-data-a")  # a deployed agent's: never


async def test_preview_volumes_never_share_a_name_with_a_deployed_agents() -> None:
    # A deployed agent may have the slug `preview-x`: its volume is `zl-data-preview-x`,
    # which must never be the preview volume of an agent whose ref is `x`.
    assert target.preview_volume_name("x") == "zl-pdata-x"
    assert target.volume_name("preview-x") != target.preview_volume_name("x")
    fake = FakeTarget(app=agent_app())
    await fake.run("zl-deployed-preview-x", "img", {}, LABELS, "deployed",
                   volumes={"zl-data-preview-x": "/agent/data"})  # fmt: skip
    with pytest.raises(ValueError):
        await fake.remove_volume("zl-data-preview-x")
    await fake.remove_volume(target.preview_volume_name("x"))
    assert "zl-data-preview-x" in fake.volumes and fake.volumes_removed == []
    client = StubClient()
    client.volumes.items["zl-data-preview-x"] = StubVolume("zl-data-preview-x", VOLUME_LABELS)
    with pytest.raises(ValueError):
        await local(client).remove_volume("zl-data-preview-x")
    assert not client.volumes.items["zl-data-preview-x"].removed


@pytest.mark.parametrize(
    "labels",
    [
        VOLUME_LABELS,  # a deployed agent's, whatever its name
        {k: v for k, v in VOLUME_LABELS.items() if k != "zerolag.role"},  # no role label
        {**VOLUME_LABELS, "zerolag.role": "preview", "zerolag.managed": "false"},
    ],
)
async def test_remove_volume_refuses_a_volume_not_labelled_as_a_preview(labels: dict) -> None:
    client = StubClient()
    client.volumes.items["zl-pdata-a"] = StubVolume("zl-pdata-a", labels)
    await local(client).remove_volume("zl-pdata-a")
    assert not client.volumes.items["zl-pdata-a"].removed
    fake = FakeTarget(app=agent_app())
    fake.volumes["zl-pdata-a"] = dict(labels)
    await fake.remove_volume("zl-pdata-a")
    assert "zl-pdata-a" in fake.volumes and fake.volumes_removed == []


async def test_preview_volumes_are_labelled_with_their_role() -> None:
    client = StubClient()
    await local(client).run("zl-preview-a", "img", {}, LABELS, "preview", volumes=PREVIEW_DATA)
    assert client.volumes.created == [
        ("zl-pdata-a", {"labels": {**VOLUME_LABELS, "zerolag.role": "preview"}})
    ]
    await local(client).remove_volume("zl-pdata-a")
    assert client.volumes.items["zl-pdata-a"].removed


async def test_a_preview_never_mounts_a_volume_labelled_for_another_role() -> None:
    client = StubClient()
    client.volumes.items["zl-pdata-a"] = StubVolume("zl-pdata-a", VOLUME_LABELS)  # deployed
    with pytest.raises(RunFailed, match="another agent"):
        await local(client).run("zl-preview-a", "img", {}, LABELS, "preview", volumes=PREVIEW_DATA)


# --- stop timeouts: a deployed long-running agent gets 30 s to drain ------------------------

TASK_LABELS = {**LABELS, "zerolag.template": "task"}


def test_stop_timeout_is_thirty_seconds_for_deployed_task_agents() -> None:
    deployed = {"zerolag.role": "deployed"}
    assert target.STOP_TIMEOUT_S == 10 and target.TASK_STOP_TIMEOUT_S == 30
    assert target.stop_timeout({**deployed, "zerolag.template": "task"}) == 30
    assert target.stop_timeout(deployed) == 10
    assert target.stop_timeout({"zerolag.role": "preview", "zerolag.template": "task"}) == 10
    assert target.stop_timeout({}) == 10


async def test_local_task_container_stops_with_thirty_seconds() -> None:
    client = StubClient()
    docker_target = local(client)
    await docker_target.run("zl-deployed-a", "img", {}, TASK_LABELS, "deployed")
    assert client.containers.run_kwargs["labels"]["zerolag.template"] == "task"
    [c] = client.containers.items
    await docker_target.stop("zl-deployed-a")
    assert ("stop", {"timeout": 30}) in c.calls
    # Replaced (a redeploy) or removed (undeploy): stopped with its timeout first, never
    # killed outright.
    c.calls.clear()
    await docker_target.run("zl-deployed-a", "img2", {}, TASK_LABELS, "deployed")
    assert c.calls == [("stop", {"timeout": 30}), ("remove", {"force": True})]
    [_, c2] = client.containers.items
    client.containers.items.remove(c)  # the stub keeps what was removed
    await docker_target.remove("zl-deployed-a")
    assert c2.calls == [("stop", {"timeout": 30}), ("remove", {"force": True})]


async def test_local_other_containers_keep_ten_seconds() -> None:
    client = StubClient()
    docker_target = local(client)
    await docker_target.run("zl-deployed-a", "img", {}, LABELS, "deployed")
    # docker-py's `run` takes no stop timeout: it is given on every stop instead.
    assert "stop_timeout" not in client.containers.run_kwargs
    [c] = client.containers.items
    await docker_target.remove("zl-deployed-a")
    assert c.calls == [("remove", {"force": True})]  # as before: no graceful stop first


PREVIEW_LABELS = {**VOLUME_LABELS, "zerolag.role": "preview"}


async def test_remove_data_volume_removes_the_agents_own_volume() -> None:
    client = StubClient()
    client.volumes.items["zl-data-a"] = StubVolume("zl-data-a", VOLUME_LABELS)
    assert await local(client).remove_data_volume("zl-data-a", project_id="prj_1") is True
    assert client.volumes.items["zl-data-a"].removed
    fake = FakeTarget(app=agent_app())
    fake.volumes["zl-data-a"] = dict(VOLUME_LABELS)
    assert await fake.remove_data_volume("zl-data-a", project_id="prj_1") is True
    assert fake.volumes == {} and fake.volumes_removed == ["zl-data-a"]


async def test_remove_data_volume_refuses_another_projects_volume() -> None:
    client = StubClient()
    client.volumes.items["zl-data-a"] = StubVolume("zl-data-a", VOLUME_LABELS)
    with pytest.raises(target.VolumeNotTheAgents):
        await local(client).remove_data_volume("zl-data-a", project_id="prj_2")
    assert not client.volumes.items["zl-data-a"].removed
    fake = FakeTarget(app=agent_app())
    fake.volumes["zl-data-a"] = dict(VOLUME_LABELS)
    with pytest.raises(target.VolumeNotTheAgents):
        await fake.remove_data_volume("zl-data-a", project_id="prj_2")
    assert "zl-data-a" in fake.volumes and fake.volumes_removed == []
    for bad in ("zl-pdata-a", "other", "zl-data-"):
        with pytest.raises(ValueError):
            await fake.remove_data_volume(bad, project_id="prj_1")
        with pytest.raises(ValueError):
            await local(client).remove_data_volume(bad, project_id="prj_1")


@pytest.mark.parametrize("labels", [None, {}, {"zerolag.project": "prj_1"}])
async def test_remove_data_volume_leaves_an_unlabelled_volume(labels: dict | None) -> None:
    client = StubClient()
    client.volumes.items["zl-data-a"] = StubVolume("zl-data-a", labels)
    assert await local(client).remove_data_volume("zl-data-a", project_id="prj_1") is False
    assert not client.volumes.items["zl-data-a"].removed
    fake = FakeTarget(app=agent_app())
    fake.volumes["zl-data-a"] = dict(labels or {})
    assert await fake.remove_data_volume("zl-data-a", project_id="prj_1") is False
    assert "zl-data-a" in fake.volumes and fake.volumes_removed == []


async def test_remove_data_volume_missing_is_false() -> None:
    assert await local(StubClient()).remove_data_volume("zl-data-a", project_id="prj_1") is False
    fake = FakeTarget(app=agent_app())
    assert await fake.remove_data_volume("zl-data-a", project_id="prj_1") is False


async def test_preview_volumes_lists_only_managed_preview_volumes() -> None:
    client = StubClient()
    items = client.volumes.items
    items["zl-pdata-a"] = StubVolume("zl-pdata-a", PREVIEW_LABELS)
    items["zl-data-b"] = StubVolume("zl-data-b", VOLUME_LABELS)
    items["zl-pdata-c"] = StubVolume("zl-pdata-c", {**PREVIEW_LABELS, "zerolag.managed": "false"})
    items["zl-pdata-d"] = StubVolume("zl-pdata-d", None)
    items["other"] = StubVolume("other", PREVIEW_LABELS)  # not a preview volume's name
    assert await local(client).preview_volumes() == ["zl-pdata-a"]
    fake = FakeTarget(app=agent_app())
    for name, v in items.items():
        fake.volumes[name] = dict(v.attrs["Labels"] or {})
    assert await fake.preview_volumes() == ["zl-pdata-a"]


async def test_the_unavailable_target_cannot_remove_or_list_volumes() -> None:
    with pytest.raises(RuntimeUnavailable):
        await Unavailable().remove_data_volume("zl-data-a", project_id="prj_1")
    with pytest.raises(RuntimeUnavailable):
        await Unavailable().preview_volumes()


async def test_targets_say_whether_they_reach_docker() -> None:
    from zerolag.runtime.inprocess import InProcessTarget

    assert Unavailable().reaches_docker is False
    assert InProcessTarget().reaches_docker is False
    assert local(StubClient()).reaches_docker is True
    assert FakeTarget().reaches_docker is True
    assert FakeTarget(reaches_docker=False).reaches_docker is False
    p = InProcessTarget()
    assert await p.remove_data_volume("zl-data-a", project_id="prj_1") is False
    assert await p.preview_volumes() == []


async def test_the_native_aware_target_delegates_the_volume_calls() -> None:
    from zerolag.agents.target import NativeAwareTarget

    inner = FakeTarget(reaches_docker=False)
    inner.volumes["zl-data-a"] = dict(VOLUME_LABELS)
    inner.volumes["zl-pdata-a"] = dict(PREVIEW_LABELS)
    wrapped = NativeAwareTarget(inner, FastAPI())
    assert wrapped.reaches_docker is False
    assert await wrapped.preview_volumes() == ["zl-pdata-a"]
    assert await wrapped.remove_data_volume("zl-data-a", project_id="prj_1") is True
    assert inner.volumes_removed == ["zl-data-a"]


async def test_fake_remove_image_and_orphans_say_how_many_went() -> None:
    fake = FakeTarget()
    fake.images["zerolag-agent/a:bld_1"] = {}
    assert await fake.remove_image("zerolag-agent/a:bld_1") is True
    assert await fake.remove_image("zerolag-agent/a:bld_1") is False
    assert await fake.remove_orphans("deployed", keep=set()) == 0
