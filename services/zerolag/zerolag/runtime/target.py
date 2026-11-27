"""Where agent containers run.

`LocalDocker` drives the local Docker daemon through docker-py. It only ever touches
containers labelled `zerolag.managed=true`: every lookup filters by that label and
re-checks it, so nothing else on the daemon is listed, stopped or removed.
`FakeTarget` keeps state in memory and serves an in-process ASGI app for tests.
"""

import asyncio
import io
import itertools
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

import docker
import docker.errors
import httpx
import requests.exceptions

from zerolag.runtime import images

Status = Literal["running", "exited", "missing"]
ROLES = ("preview", "deployed")
MANAGED = "zerolag.managed"
MANAGED_FILTER = f"{MANAGED}=true"
AGENT_PORT = 8000
DOCKER_SOCKET = Path("/var/run/docker.sock")

UNAVAILABLE_MESSAGE = "Zerolag can't start agents here — Docker isn't available to the API."

# Global Constraints: per-container limits. No host ports are ever published.
MEM_LIMIT = "512m"
NANO_CPUS = 1_000_000_000
PIDS_LIMIT = 256
RESTART = {"preview": "no", "deployed": "unless-stopped"}
STOP_TIMEOUT_S = 10


class RuntimeUnavailable(Exception):
    def __init__(self, message: str = UNAVAILABLE_MESSAGE) -> None:
        super().__init__(message)


class BuildFailed(Exception):
    """The agent image did not build; the message carries the end of the build log."""


def container_name(role: str, slug: str) -> str:
    _check_role(role)
    return f"zl-{role}-{slug}"


def _check_role(role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"unknown container role: {role!r}")


def _labels(labels: dict[str, str], role: str) -> dict[str, str]:
    _check_role(role)
    if labels.get(MANAGED, "true") != "true" or labels.get("zerolag.role", role) != role:
        raise ValueError("labels may not override zerolag.managed or zerolag.role")
    return {**labels, MANAGED: "true", "zerolag.role": role}


class DeployTarget(Protocol):
    async def build(self, tag: str, files: dict[str, str]) -> str: ...

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str
    ) -> str: ...

    async def stop(self, name: str) -> None: ...

    async def remove(self, name: str) -> None: ...

    async def status(self, name: str) -> Status: ...

    async def url(self, name: str) -> str: ...

    async def remove_orphans(self, role: str, keep: set[str]) -> None: ...


def docker_available() -> bool:
    """Whether a Docker daemon is configured for the API (it is not contacted here)."""
    return bool(os.environ.get("DOCKER_HOST")) or DOCKER_SOCKET.exists()


class Unavailable:
    """The target when the API has no Docker daemon: every call says so plainly."""

    async def build(self, tag: str, files: dict[str, str]) -> str:
        raise RuntimeUnavailable

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str
    ) -> str:
        raise RuntimeUnavailable

    async def stop(self, name: str) -> None:
        raise RuntimeUnavailable

    async def remove(self, name: str) -> None:
        raise RuntimeUnavailable

    async def status(self, name: str) -> Status:
        raise RuntimeUnavailable

    async def url(self, name: str) -> str:
        raise RuntimeUnavailable

    async def remove_orphans(self, role: str, keep: set[str]) -> None:
        raise RuntimeUnavailable


class LocalDocker:
    """docker-py on the local daemon. The client is made on first use, never at startup."""

    def __init__(self, network: str, *, client_factory: Callable[[], Any] | None = None) -> None:
        self.network = network
        self._factory = client_factory or docker.from_env
        self._client: Any = None

    def _docker(self) -> Any:
        if self._client is None:
            try:
                self._client = self._factory()
            except (docker.errors.DockerException, requests.exceptions.ConnectionError) as e:
                raise RuntimeUnavailable from e
        return self._client

    async def _call(self, fn: Callable[..., Any], *args: Any) -> Any:
        def guarded() -> Any:
            try:
                return fn(self._docker(), *args)
            except requests.exceptions.ConnectionError as e:
                raise RuntimeUnavailable from e

        return await asyncio.to_thread(guarded)

    # --- sync helpers, run in a worker thread -------------------------------------------------

    @staticmethod
    def _managed(client: Any, label_filters: list[str], name: str | None = None) -> list[Any]:
        filters: dict[str, Any] = {"label": [MANAGED_FILTER, *label_filters]}
        if name is not None:
            filters["name"] = name
        found = client.containers.list(all=True, filters=filters)
        # Re-check: never trust the daemon-side filter alone (name filters are substrings).
        return [
            c
            for c in found
            if (c.labels or {}).get(MANAGED) == "true"
            and (name is None or c.name == name)
            and all(
                (c.labels or {}).get(k) == v for k, v in (f.split("=", 1) for f in label_filters)
            )
        ]

    def _get(self, client: Any, name: str) -> Any | None:
        found = self._managed(client, [], name)
        return found[0] if found else None

    def _build(self, client: Any, tag: str, files: dict[str, str]) -> str:
        try:
            image, _logs = client.images.build(
                fileobj=io.BytesIO(images.context(files)),
                custom_context=True,
                tag=tag,
                labels={MANAGED: "true"},
                rm=True,
                forcerm=True,
            )
        except docker.errors.BuildError as e:
            tail = "".join(
                str(line.get("stream") or line.get("error") or "") for line in e.build_log
            )
            raise BuildFailed(tail[-2000:].strip() or str(e)) from e
        return image.id

    def _run(
        self, client: Any, name: str, image: str, env: dict[str, str], labels: dict[str, str],
        role: str,
    ) -> str:  # fmt: skip
        all_labels = _labels(labels, role)
        if (old := self._get(client, name)) is not None:
            old.remove(force=True)
        container = client.containers.run(
            image,
            name=name,
            detach=True,
            environment=env,
            labels=all_labels,
            network=self.network,
            mem_limit=MEM_LIMIT,
            nano_cpus=NANO_CPUS,
            pids_limit=PIDS_LIMIT,
            restart_policy={"Name": RESTART[role]},
            security_opt=["no-new-privileges"],
        )
        return container.id

    def _stop(self, client: Any, name: str) -> None:
        if (c := self._get(client, name)) is not None:
            c.stop(timeout=STOP_TIMEOUT_S)

    def _remove(self, client: Any, name: str) -> None:
        if (c := self._get(client, name)) is not None:
            c.remove(force=True)

    def _status(self, client: Any, name: str) -> Status:
        c = self._get(client, name)
        if c is None:
            return "missing"
        return "running" if c.status == "running" else "exited"

    def _remove_orphans(self, client: Any, role: str, keep: set[str]) -> None:
        _check_role(role)
        for c in self._managed(client, [f"zerolag.role={role}"]):
            if c.name not in keep:
                c.remove(force=True)

    # --- DeployTarget -------------------------------------------------------------------------

    async def build(self, tag: str, files: dict[str, str]) -> str:
        return await self._call(self._build, tag, files)

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str
    ) -> str:
        _labels(labels, role)  # validate before touching the daemon
        return await self._call(self._run, name, image, env, labels, role)

    async def stop(self, name: str) -> None:
        await self._call(self._stop, name)

    async def remove(self, name: str) -> None:
        await self._call(self._remove, name)

    async def status(self, name: str) -> Status:
        return await self._call(self._status, name)

    async def url(self, name: str) -> str:
        return f"http://{name}:{AGENT_PORT}"

    async def remove_orphans(self, role: str, keep: set[str]) -> None:
        await self._call(self._remove_orphans, role, keep)


def default_target(network: str) -> "DeployTarget":
    return LocalDocker(network) if docker_available() else Unavailable()


# --- in-memory target for tests -----------------------------------------------------------


@dataclass
class FakeContainer:
    id: str
    image: str
    env: dict[str, str]
    labels: dict[str, str]
    role: str
    app: Any
    status: Status = "running"


@dataclass
class FakeTarget:
    """Containers live in a dict. A running one is served by the ASGI app the test gives
    (`app`, or `app_factory(env)` per container); reach it through `client()`/`transport`."""

    app: Any = None
    app_factory: Callable[[dict[str, str]], Any] | None = None
    images: dict[str, dict[str, str]] = field(default_factory=dict)
    containers: dict[str, FakeContainer] = field(default_factory=dict)
    _ids: Any = field(default_factory=lambda: itertools.count(1))

    async def build(self, tag: str, files: dict[str, str]) -> str:
        images.context(files)  # same validation as a real build
        self.images[tag] = dict(files)
        return f"sha256:fake{next(self._ids)}"

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str
    ) -> str:
        all_labels = _labels(labels, role)
        app = self.app_factory(dict(env)) if self.app_factory else self.app
        cid = f"fake{next(self._ids)}"
        self.containers[name] = FakeContainer(cid, image, dict(env), all_labels, role, app)
        return cid

    async def stop(self, name: str) -> None:
        if (c := self.containers.get(name)) is not None:
            c.status = "exited"

    async def remove(self, name: str) -> None:
        self.containers.pop(name, None)

    async def status(self, name: str) -> Status:
        c = self.containers.get(name)
        return c.status if c else "missing"

    async def url(self, name: str) -> str:
        return f"http://{name}:{AGENT_PORT}"

    async def remove_orphans(self, role: str, keep: set[str]) -> None:
        _check_role(role)
        for name in [n for n, c in self.containers.items() if c.role == role and n not in keep]:
            del self.containers[name]

    @property
    def transport(self) -> httpx.AsyncBaseTransport:
        return _FakeTransport(self)

    def client(self, **kw: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport, **kw)


class _FakeTransport(httpx.AsyncBaseTransport):
    """Routes `http://<container>:8000/...` to that container's app while it runs."""

    def __init__(self, fake: FakeTarget) -> None:
        self.fake = fake

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        c = self.fake.containers.get(request.url.host)
        if c is None or c.status != "running" or c.app is None:
            raise httpx.ConnectError(f"{request.url.host} is not running", request=request)
        return await httpx.ASGITransport(app=c.app).handle_async_request(request)
