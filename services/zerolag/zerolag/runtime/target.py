"""Where agent containers run.

`LocalDocker` drives the local Docker daemon through docker-py. It only ever touches
containers labelled `zerolag.managed=true`: every lookup filters by that label and
re-checks it, so nothing else on the daemon is listed, stopped or removed.
`FakeTarget` keeps state in memory and serves an in-process ASGI app for tests.
"""

import asyncio
import io
import itertools
import logging
import os
import re
import secrets
import socket
import tarfile
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

import docker
import docker.errors
import httpx
import requests.exceptions

from zerolag.employees.plan import never_employee
from zerolag.runtime import images

log = logging.getLogger(__name__)

Status = Literal["running", "exited", "missing"]
ROLES = ("preview", "deployed")
MANAGED = "zerolag.managed"
MANAGED_FILTER = f"{MANAGED}=true"
AGENT_PORT = 8000
DOCKER_SOCKET = Path("/var/run/docker.sock")

UNAVAILABLE_MESSAGE = "Zerolag can't start agents here — Docker isn't available to the API."
NETWORK_MISSING_MESSAGE = (
    "Zerolag's agents network is missing — start the stack with docker compose."
)
NETWORK_UNMANAGED_MESSAGE = (
    "The agents network {network} wasn't made by Zerolag — remove it and start the stack "
    "with docker compose."
)

# Global Constraints: per-container limits. No host ports are ever published.
MEM_LIMIT = "512m"
NANO_CPUS = 1_000_000_000
PIDS_LIMIT = 256
RESTART = {"preview": "no", "deployed": "unless-stopped"}
STOP_TIMEOUT_S = 10
# A deployed long-running (`task`) agent drains its tasks on SIGTERM: it gets 30 s, and it is
# always stopped (never killed outright) before it is replaced or removed.
TASK_STOP_TIMEOUT_S = 30
TEMPLATE = "zerolag.template"  # label: the agent's template, when it changes how it runs
BUILD_TIMEOUT_S = 300
# Agents bind 8000 as a non-root user and need no Linux capabilities. The root filesystem
# stays writable: the agent keeps its run history in SQLite under /agent/data.
CAP_DROP = ["ALL"]
SECURITY_OPT = ["no-new-privileges"]
REQUIRED_LABELS = ("zerolag.owner", "zerolag.project")
PROJECT_LABEL = "zerolag.project"
# A deployed agent's run history lives on a named volume of its own, kept across redeploys
# and undeploys (Level 1 never removes one). A chat or io preview gets none: its history is
# ephemeral. A `task` preview gets one (`zl-pdata-<slug or project>`), so its tasks survive
# the "simulate a restart" button. The two prefixes never overlap (a deployed slug may start
# with `preview-`), and every volume is labelled with its role: only a `preview` one is ever
# removed.
AGENT_DATA = "/agent/data"
VOLUME_PREFIX = "zl-data-"
PREVIEW_VOLUME_PREFIX = "zl-pdata-"
ROLE = "zerolag.role"
VOLUME_UNMANAGED_MESSAGE = "A volume that Zerolag didn't create already uses the name {name}."
VOLUME_OTHER_AGENT_MESSAGE = (
    "The volume {name} holds another agent's run history, so Zerolag won't attach it."
)

Volumes = Mapping[str, str]  # volume name -> absolute path in the container

# `read_file` reads at most this much of one file (a container agent's run history).
READ_FILE_MAX_BYTES = 512 * 1024 * 1024
FILE_TOO_LARGE_MESSAGE = "That file in the agent's container is too large to read."
# `read_volume_file` mounts the volume in a container it creates (never starts) and removes:
# `zl-move_<volume>_<hex>`, a name no agent's container can have (slugs have no `_`).
MOVE_PREFIX = "zl-move_"


class RuntimeUnavailable(Exception):
    def __init__(self, message: str = UNAVAILABLE_MESSAGE) -> None:
        super().__init__(message)


class BuildFailed(Exception):
    """The agent image did not build; the message carries the end of the build log."""


class RunFailed(RuntimeError):
    """The agent container could not be started; the message says why in plain words."""


class ImageMissing(RunFailed):
    """The image to run is gone (removed outside Zerolag): build it again."""

    def __init__(self, image: str) -> None:
        super().__init__(f"The agent image {image} is missing. Build the agent again.")


class VolumeFileMissing(RunFailed):
    """The volume exists, but the file isn't on it."""

    def __init__(self, volume: str, path: str) -> None:
        super().__init__(f"{path} isn't on the volume {volume}.")


class VolumeNotTheAgents(RunFailed):
    """The volume is Zerolag's but labelled as another owner's or project's agent."""

    def __init__(self, volume: str) -> None:
        super().__init__(f"The volume {volume} belongs to another agent.")


class NameConflict(RunFailed):
    def __init__(self, name: str) -> None:
        super().__init__(f"A container that Zerolag didn't create already uses the name {name}.")


def _volume_of(labels: Mapping[str, str], project_id: str) -> bool:
    """Whether a volume's labels say it is agent `project_id`'s. The agent is its project
    (ids are unique): a volume keeps the owner label it was made with (Docker can't relabel
    one), so an agent handed over to a colleague (`orgs.handover`) still finds its history."""
    return labels.get(PROJECT_LABEL) == project_id


def container_name(role: str, slug: str) -> str:
    _check_role(role)
    return f"zl-{role}-{slug}"


def volume_name(slug: str) -> str:
    return f"{VOLUME_PREFIX}{slug}"


def preview_volume_name(ref: str) -> str:
    """A task preview's data volume (never a name a deployed agent's volume can have)."""
    return f"{PREVIEW_VOLUME_PREFIX}{ref}"


def _check_role(role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"unknown container role: {role!r}")


def stop_timeout(labels: Mapping[str, str] | None) -> int:
    """Seconds a container gets between SIGTERM and SIGKILL, by its role and template."""
    labels = labels or {}
    template = never_employee(labels.get(TEMPLATE, ""))
    if labels.get("zerolag.role") == "deployed" and template == "task":
        return TASK_STOP_TIMEOUT_S
    return STOP_TIMEOUT_S


def _labels(labels: dict[str, str], role: str) -> dict[str, str]:
    _check_role(role)
    missing = [k for k in REQUIRED_LABELS if not labels.get(k)]
    if missing:
        raise ValueError(f"labels must include {', '.join(missing)}")
    if labels.get(MANAGED, "true") != "true" or labels.get("zerolag.role", role) != role:
        raise ValueError("labels may not override zerolag.managed or zerolag.role")
    return {**labels, MANAGED: "true", "zerolag.role": role}


def _volumes(volumes: Volumes | None, role: str) -> dict[str, str]:
    """Only Zerolag's volumes, at absolute paths: a deployed agent's `zl-data-*`, a
    preview's `zl-pdata-*` (never a deployed agent's data)."""
    _check_role(role)
    prefix = PREVIEW_VOLUME_PREFIX if role == "preview" else VOLUME_PREFIX
    out = dict(volumes or {})
    for name, path in out.items():
        if not name.startswith(prefix) or len(name) == len(prefix):
            raise ValueError(f"a {role} volume's name starts with {prefix!r}: {name!r}")
        if not path.startswith("/"):
            raise ValueError(f"volumes mount at absolute paths: {path!r}")
    return out


def _check_deployed_volume(name: str) -> None:
    if not name.startswith(VOLUME_PREFIX) or len(name) == len(VOLUME_PREFIX):
        raise ValueError(f"only {VOLUME_PREFIX!r} volumes are read: {name!r}")


def _check_preview_volume(name: str) -> None:
    if not name.startswith(PREVIEW_VOLUME_PREFIX) or len(name) == len(PREVIEW_VOLUME_PREFIX):
        raise ValueError(f"only {PREVIEW_VOLUME_PREFIX!r} volumes are removed: {name!r}")


def _is_deployed_volume(have: Mapping[str, str] | None) -> bool:
    """Whether labels say Zerolag made the volume for a deployed agent (and whose)."""
    have = have or {}
    return (
        have.get(MANAGED) == "true"
        and have.get(ROLE, "deployed") == "deployed"
        and all(have.get(k) for k in REQUIRED_LABELS)
    )


def _is_preview_volume(name: str, labels: Mapping[str, str] | None) -> bool:
    labels = labels or {}
    return (
        name.startswith(PREVIEW_VOLUME_PREFIX)
        and labels.get(MANAGED) == "true"
        and labels.get(ROLE) == "preview"
    )


def _volume_labels(labels: dict[str, str]) -> dict[str, str]:
    """The labels a volume is made with: managed, the agent's, and the container's role."""
    return {MANAGED: "true", **{k: labels[k] for k in REQUIRED_LABELS}, ROLE: labels[ROLE]}


def _volume_mismatch(have: dict[str, str], want: dict[str, str]) -> bool:
    """Another agent's volume, or one of another role. A volume made before roles were
    labelled (a deployed agent's) has none: it may still be used as a deployed one. The agent
    is its project: a volume keeps the owner label it was made with (Docker can't relabel
    one), and an agent handed over to a colleague (`orgs.handover`) keeps its run history."""
    if have.get(PROJECT_LABEL) != want[PROJECT_LABEL]:
        return True
    return have.get(ROLE, "deployed") != want[ROLE]


# The only images ever removed: Zerolag's agent images (`images.image_tag`).
_AGENT_IMAGE = re.compile(
    r"zerolag-agent/[a-z0-9]+(?:[._-][a-z0-9]+)*:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
)


def _check_agent_image(tag: str) -> None:
    if not _AGENT_IMAGE.fullmatch(tag):
        raise ValueError(f"not a Zerolag agent image: {tag!r}")


def _removable(labels: dict[str, str] | None) -> bool:
    """Only a volume Zerolag made for a preview is ever removed."""
    labels = labels or {}
    return labels.get(MANAGED) == "true" and labels.get(ROLE) == "preview"


class DeployTarget(Protocol):
    async def build(self, tag: str, files: dict[str, str]) -> str: ...

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str,
        volumes: Volumes | None = None,
    ) -> str:  # fmt: skip
        """Start `name` (replacing a managed container of that name). `volumes` (deployed,
        or a task preview's `zl-pdata-*`) are created, labelled, on first use and reused
        after; only a preview's is ever removed (`remove_volume`)."""
        ...

    async def stop(self, name: str) -> None: ...

    async def remove(self, name: str) -> None: ...

    async def status(self, name: str) -> Status: ...

    async def url(self, name: str) -> str: ...

    async def remove_orphans(self, role: str, keep: set[str]) -> int:
        """Remove Zerolag's containers of `role` not named in `keep`; how many."""
        ...

    async def remove_volume(self, name: str) -> None:
        """Delete a task preview's `zl-pdata-*` volume (a fresh session starts with none; a
        restart keeps it). Missing is fine; only one labelled as Zerolag's preview volume is
        ever removed."""
        ...

    async def remove_data_volume(self, volume: str, *, project_id: str) -> bool:
        """Delete a deployed agent's data volume (`zl-data-*`), only when Zerolag made it for
        a deployed agent and its project label is `project_id`. False when there is no such
        volume or it carries no Zerolag labels (never removed; only its name is logged);
        `VolumeNotTheAgents` when it is labelled for another project."""
        ...

    async def preview_volumes(self) -> list[str]:
        """Names of the Try (preview) volumes Zerolag made, `zl-pdata-*` labelled preview."""
        ...

    async def env(self, name: str) -> dict[str, str] | None:
        """The environment a managed container was started with (None when it is gone).
        A redeploy reads the agent's keys back from it, since Zerolag keeps only hashes."""
        ...

    async def read_file(self, name: str, path: str) -> bytes | None:
        """One file from a managed container, running or stopped (its volumes included).
        None when the container or the file doesn't exist; `RunFailed` past 512 MB."""
        ...

    async def read_volume_file(
        self, volume: str, path: str, image: str, *, owner_id: str, project_id: str
    ) -> bytes | None:
        """One file from a deployed agent's data volume (`zl-data-*`, Zerolag's and labelled
        `deployed`), read through a container made from `image` (any local image: it never
        runs) that is created with the volume mounted read-only, never started, and removed.
        None when there is no such volume; `VolumeNotTheAgents` when its labels name another
        project than `project_id` (the owner label is not checked: a handed-over agent's
        volume keeps its giver's); `ImageMissing` without the image,
        `VolumeFileMissing` without the file, `RunFailed` past 512 MB. Never pulls."""
        ...

    async def own_image(self) -> str | None:
        """The image the API itself runs from (its container's, read, never touched), a local
        image a volume can be read through when the agent's own are gone; None when the API
        isn't in a container here."""
        ...

    async def remove_image(self, tag: str) -> bool:
        """Delete one of Zerolag's agent images (`zerolag-agent/<ref>:<build id>`, labelled
        as Zerolag's); whether one was removed. Missing is fine (False); any other tag raises
        ValueError and nothing is touched. An image a container still uses raises the
        daemon's error."""
        ...


def docker_available() -> bool:
    """Whether a Docker daemon is configured for the API (it is not contacted here)."""
    return bool(os.environ.get("DOCKER_HOST")) or DOCKER_SOCKET.exists()


class Unavailable:
    """The target when the API has no Docker daemon: every call says so plainly."""

    reaches_docker = False

    async def build(self, tag: str, files: dict[str, str]) -> str:
        raise RuntimeUnavailable

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str,
        volumes: Volumes | None = None,
    ) -> str:  # fmt: skip
        raise RuntimeUnavailable

    async def stop(self, name: str) -> None:
        raise RuntimeUnavailable

    async def remove(self, name: str) -> None:
        raise RuntimeUnavailable

    async def status(self, name: str) -> Status:
        raise RuntimeUnavailable

    async def url(self, name: str) -> str:
        raise RuntimeUnavailable

    async def remove_orphans(self, role: str, keep: set[str]) -> int:
        raise RuntimeUnavailable

    async def remove_volume(self, name: str) -> None:
        raise RuntimeUnavailable

    async def remove_data_volume(self, volume: str, *, project_id: str) -> bool:
        raise RuntimeUnavailable

    async def preview_volumes(self) -> list[str]:
        raise RuntimeUnavailable

    async def env(self, name: str) -> dict[str, str] | None:
        raise RuntimeUnavailable

    async def read_file(self, name: str, path: str) -> bytes | None:
        raise RuntimeUnavailable

    async def read_volume_file(
        self, volume: str, path: str, image: str, *, owner_id: str, project_id: str
    ) -> bytes | None:
        raise RuntimeUnavailable

    async def own_image(self) -> str | None:
        return None

    async def remove_image(self, tag: str) -> bool:
        _check_agent_image(tag)  # no daemon: no image to remove
        return False


class LocalDocker:
    """docker-py on the local daemon. The client is made on first use, never at startup."""

    reaches_docker = True

    def __init__(self, network: str, *, client_factory: Callable[[], Any] | None = None) -> None:
        self.network = network
        self._factory = client_factory or docker.from_env
        self._client: Any = None
        self._network_ready = False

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

    def _ensure_network(self, client: Any) -> None:
        """Agents get a network of their own (never the one Postgres is on), made by docker
        compose with the managed label; the API joins it too, so agents reach the gateway.
        It is never created here: a network made on the fly would not have the API on it."""
        if self._network_ready:
            return
        # The daemon's name filter matches substrings: keep the exact name only.
        found = [n for n in client.networks.list(names=[self.network]) if n.name == self.network]
        if not found:
            raise RunFailed(NETWORK_MISSING_MESSAGE)
        if not any((n.attrs.get("Labels") or {}).get(MANAGED) == "true" for n in found):
            raise RunFailed(NETWORK_UNMANAGED_MESSAGE.format(network=self.network))
        self._network_ready = True

    def _build(self, client: Any, tag: str, files: dict[str, str]) -> str:
        try:
            image, _logs = client.images.build(
                fileobj=io.BytesIO(images.context(files)),
                custom_context=True,
                tag=tag,
                labels={MANAGED: "true"},
                rm=True,
                forcerm=True,
                timeout=BUILD_TIMEOUT_S,
            )
        except requests.exceptions.ReadTimeout as e:
            raise BuildFailed(
                f"The agent image took longer than {BUILD_TIMEOUT_S // 60} minutes to build."
            ) from e
        except docker.errors.BuildError as e:
            tail = "".join(
                str(line.get("stream") or line.get("error") or "") for line in e.build_log
            )
            raise BuildFailed(tail[-2000:].strip() or str(e)) from e
        return image.id

    @staticmethod
    def _ensure_volume(client: Any, name: str, labels: dict[str, str]) -> None:
        """Create the volume with the managed labels if missing; reuse it only when it is
        Zerolag's and this agent's. Volumes are never removed here."""
        try:
            volume = client.volumes.get(name)
        except docker.errors.NotFound:
            # Created concurrently by someone else? Docker returns the existing one: the
            # label check below still applies.
            volume = client.volumes.create(name=name, labels=labels)
        have = (volume.attrs or {}).get("Labels") or {}
        if have.get(MANAGED) != "true":
            raise RunFailed(VOLUME_UNMANAGED_MESSAGE.format(name=name))
        if _volume_mismatch(have, labels):
            raise RunFailed(VOLUME_OTHER_AGENT_MESSAGE.format(name=name))

    def _run(
        self, client: Any, name: str, image: str, env: dict[str, str], labels: dict[str, str],
        role: str, volumes: Volumes | None = None,
    ) -> str:  # fmt: skip
        all_labels = _labels(labels, role)
        mounts = _volumes(volumes, role)
        self._ensure_network(client)
        for volume in mounts:
            self._ensure_volume(client, volume, _volume_labels(all_labels))
        if (old := self._get(client, name)) is not None:
            _discard(old)
        extra: dict[str, Any] = {}
        if mounts:
            extra["volumes"] = {v: {"bind": path, "mode": "rw"} for v, path in mounts.items()}
        try:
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
                cap_drop=CAP_DROP,
                security_opt=SECURITY_OPT,
                **extra,
            )
        except docker.errors.ImageNotFound as e:
            raise ImageMissing(image) from e
        except docker.errors.NotFound as e:
            if "network" in str(e).lower():
                self._network_ready = False
                raise RunFailed(NETWORK_MISSING_MESSAGE) from e
            raise ImageMissing(image) from e
        except docker.errors.APIError as e:
            if e.status_code == 409:
                raise NameConflict(name) from e
            raise
        return container.id

    def _stop(self, client: Any, name: str) -> None:
        if (c := self._get(client, name)) is not None:
            _ignore_missing(c.stop, timeout=stop_timeout(c.labels))

    def _remove(self, client: Any, name: str) -> None:
        if (c := self._get(client, name)) is not None:
            _discard(c)

    def _status(self, client: Any, name: str) -> Status:
        c = self._get(client, name)
        if c is None:
            return "missing"
        return "running" if c.status == "running" else "exited"

    def _env(self, client: Any, name: str) -> dict[str, str] | None:
        c = self._get(client, name)
        if c is None:
            return None
        pairs = ((c.attrs.get("Config") or {}).get("Env")) or []
        return dict(p.split("=", 1) for p in pairs if "=" in p)

    def _read_file(self, client: Any, name: str, path: str) -> bytes | None:
        c = self._get(client, name)
        if c is None:
            return None
        return _archived_file(c, path)

    def _read_volume_file(
        self, client: Any, volume: str, path: str, image: str, owner_id: str, project_id: str
    ) -> bytes | None:
        _check_deployed_volume(volume)
        try:
            found = client.volumes.get(volume)
        except docker.errors.NotFound:
            return None
        have = (found.attrs or {}).get("Labels") or {}
        if (
            have.get(MANAGED) != "true"
            or have.get(ROLE, "deployed") != "deployed"
            or any(not have.get(k) for k in REQUIRED_LABELS)
        ):
            return None  # never a volume Zerolag didn't make for a deployed agent
        if not _volume_of(have, project_id):
            raise VolumeNotTheAgents(volume)  # never another agent's history
        labels = {MANAGED: "true", **{k: have[k] for k in REQUIRED_LABELS}, ROLE: "deployed"}
        name = f"{MOVE_PREFIX}{volume}_{secrets.token_hex(4)}"
        try:
            c = client.containers.create(
                image,
                name=name,
                labels=labels,
                network_disabled=True,
                volumes={volume: {"bind": AGENT_DATA, "mode": "ro"}},
            )
        except docker.errors.ImageNotFound as e:
            raise ImageMissing(image) from e
        try:
            data = _archived_file(c, path)
        finally:
            _ignore_missing(c.remove, force=True)
        if data is None:
            raise VolumeFileMissing(volume, path)
        return data

    @staticmethod
    def _remove_volume(client: Any, name: str) -> None:
        _check_preview_volume(name)
        try:
            volume = client.volumes.get(name)
        except docker.errors.NotFound:
            return
        if not _removable((volume.attrs or {}).get("Labels")):
            return  # never one Zerolag didn't make for a preview
        _ignore_missing(volume.remove, force=True)

    @staticmethod
    def _remove_data_volume(client: Any, volume: str, project_id: str) -> bool:
        _check_deployed_volume(volume)
        try:
            found = client.volumes.get(volume)
        except docker.errors.NotFound:
            return False
        have = (found.attrs or {}).get("Labels") or {}
        if not _is_deployed_volume(have):
            log.warning("leaving the volume %s: not labelled as a deployed agent's", volume)
            return False
        if not _volume_of(have, project_id):
            raise VolumeNotTheAgents(volume)
        _ignore_missing(found.remove, force=True)
        return True

    @staticmethod
    def _preview_volumes(client: Any) -> list[str]:
        found = client.volumes.list(filters={"label": [f"{MANAGED}=true", f"{ROLE}=preview"]})
        return sorted(
            v.name for v in found if _is_preview_volume(v.name, (v.attrs or {}).get("Labels"))
        )

    @staticmethod
    def _remove_image(client: Any, tag: str) -> bool:
        try:
            image = client.images.get(tag)
        except docker.errors.ImageNotFound:
            return False
        if (image.labels or {}).get(MANAGED) != "true":
            return False  # never an image Zerolag didn't build
        try:
            client.images.remove(image=tag)
        except docker.errors.ImageNotFound:
            return False
        return True

    def _remove_orphans(self, client: Any, role: str, keep: set[str]) -> int:
        _check_role(role)
        gone = 0
        for c in self._managed(client, [f"zerolag.role={role}"]):
            if c.name not in keep:
                _ignore_missing(c.remove, force=True)
                gone += 1
        return gone

    # --- DeployTarget -------------------------------------------------------------------------

    async def build(self, tag: str, files: dict[str, str]) -> str:
        return await self._call(self._build, tag, files)

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str,
        volumes: Volumes | None = None,
    ) -> str:  # fmt: skip
        _labels(labels, role)  # validate before touching the daemon
        _volumes(volumes, role)
        return await self._call(self._run, name, image, env, labels, role, volumes)

    async def stop(self, name: str) -> None:
        await self._call(self._stop, name)

    async def remove(self, name: str) -> None:
        await self._call(self._remove, name)

    async def status(self, name: str) -> Status:
        return await self._call(self._status, name)

    async def url(self, name: str) -> str:
        return f"http://{name}:{AGENT_PORT}"

    async def remove_orphans(self, role: str, keep: set[str]) -> int:
        return int(await self._call(self._remove_orphans, role, keep))

    async def remove_volume(self, name: str) -> None:
        await self._call(self._remove_volume, name)

    async def remove_data_volume(self, volume: str, *, project_id: str) -> bool:
        _check_deployed_volume(volume)  # before touching the daemon
        return await self._call(self._remove_data_volume, volume, project_id)

    async def preview_volumes(self) -> list[str]:
        return await self._call(self._preview_volumes)

    async def env(self, name: str) -> dict[str, str] | None:
        return await self._call(self._env, name)

    async def read_file(self, name: str, path: str) -> bytes | None:
        return await self._call(self._read_file, name, path)

    async def read_volume_file(
        self, volume: str, path: str, image: str, *, owner_id: str, project_id: str
    ) -> bytes | None:
        _check_deployed_volume(volume)  # before touching the daemon
        return await self._call(self._read_volume_file, volume, path, image, owner_id, project_id)

    async def own_image(self) -> str | None:
        return await self._call(self._own_image)

    @staticmethod
    def _own_image(client: Any) -> str | None:
        # Inside a container the hostname is its id (Docker's default); only read.
        # `containers.get` also matches a name: a container merely named like this host
        # (maybe another project's) is not ours, so its id must start with the hostname.
        host = socket.gethostname()
        if not host:
            return None
        try:
            c = client.containers.get(host)
            if not str(getattr(c, "id", "") or "").startswith(host):
                return None
            return str(c.image.id) or None
        except (docker.errors.NotFound, docker.errors.APIError):
            return None

    async def remove_image(self, tag: str) -> bool:
        _check_agent_image(tag)  # before touching the daemon
        return bool(await self._call(self._remove_image, tag))


def _archived_file(c: Any, path: str) -> bytes | None:
    """One file out of a container (running or not), through `get_archive`; None if it isn't
    there. The daemon answers with a tar of the one file: spooled to disk past 8 MB, capped."""
    try:
        stream, _stat = c.get_archive(path)
    except docker.errors.NotFound:
        return None
    with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as buf:
        total = 0
        for chunk in stream:
            total += len(chunk)
            if total > READ_FILE_MAX_BYTES + 1024 * 1024:  # the tar headers' slack
                raise RunFailed(FILE_TOO_LARGE_MESSAGE)
            buf.write(chunk)
        buf.seek(0)
        with tarfile.open(fileobj=buf, mode="r:") as tar:
            member = next((m for m in tar if m.isfile()), None)
            if member is None:
                return None
            if member.size > READ_FILE_MAX_BYTES:
                raise RunFailed(FILE_TOO_LARGE_MESSAGE)
            f = tar.extractfile(member)
            return f.read() if f is not None else None


def _ignore_missing(fn: Callable[..., Any], **kw: Any) -> None:
    """A container that vanished between listing and acting on it is already gone."""
    try:
        fn(**kw)
    except docker.errors.NotFound:
        pass


def _discard(container: Any) -> None:
    """Remove a container. One with a longer stop timeout (a deployed task agent) is stopped
    with it first, so it can drain its tasks instead of being killed."""
    timeout = stop_timeout(container.labels)
    if timeout != STOP_TIMEOUT_S:
        _ignore_missing(container.stop, timeout=timeout)
    _ignore_missing(container.remove, force=True)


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
    volumes: dict[str, str] = field(default_factory=dict)


@dataclass
class FakeTarget:
    """Containers live in a dict. A running one is served by the ASGI app the test gives
    (`app`, or `app_factory(env)` per container); reach it through `client()`/`transport`."""

    app: Any = None
    app_factory: Callable[[dict[str, str]], Any] | None = None
    images: dict[str, dict[str, str]] = field(default_factory=dict)
    containers: dict[str, FakeContainer] = field(default_factory=dict)
    volumes: dict[str, dict[str, str]] = field(default_factory=dict)  # name -> labels; kept
    volumes_removed: list[str] = field(default_factory=list)
    # container name -> {absolute path: content}: what `read_file` finds in it
    files: dict[str, dict[str, bytes]] = field(default_factory=dict)
    # volume name -> {absolute path in the container: content}: what `read_volume_file` finds
    volume_files: dict[str, dict[str, bytes]] = field(default_factory=dict)
    api_image: str | None = None  # what `own_image` answers (an image in `images`, or not)
    reaches_docker: bool = True  # whether a Docker daemon is behind this target
    _ids: Any = field(default_factory=lambda: itertools.count(1))

    async def build(self, tag: str, files: dict[str, str]) -> str:
        images.context(files)  # same validation as a real build
        self.images[tag] = dict(files)
        return f"sha256:fake{next(self._ids)}"

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str,
        volumes: Volumes | None = None,
    ) -> str:  # fmt: skip
        all_labels = _labels(labels, role)
        mounts = self._ensure_volumes(volumes, role, all_labels)
        app = self.app_factory(dict(env)) if self.app_factory else self.app
        cid = f"fake{next(self._ids)}"
        self.containers[name] = FakeContainer(
            cid, image, dict(env), all_labels, role, app, volumes=mounts
        )
        return cid

    def _ensure_volumes(
        self, volumes: Volumes | None, role: str, all_labels: dict[str, str]
    ) -> dict[str, str]:
        """Validate and record `volumes` like LocalDocker (made once, never removed)."""
        mounts = _volumes(volumes, role)
        want = _volume_labels(all_labels)
        for volume in mounts:
            have = self.volumes.setdefault(volume, want)
            if _volume_mismatch(have, want):
                raise RunFailed(VOLUME_OTHER_AGENT_MESSAGE.format(name=volume))
        return mounts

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

    async def remove_orphans(self, role: str, keep: set[str]) -> int:
        _check_role(role)
        gone = [n for n, c in self.containers.items() if c.role == role and n not in keep]
        for name in gone:
            del self.containers[name]
        return len(gone)

    async def remove_volume(self, name: str) -> None:
        _check_preview_volume(name)
        if name in self.volumes and _removable(self.volumes[name]):
            del self.volumes[name]
            self.volumes_removed.append(name)

    async def remove_data_volume(self, volume: str, *, project_id: str) -> bool:
        _check_deployed_volume(volume)
        have = self.volumes.get(volume)
        if have is None or not _is_deployed_volume(have):
            return False
        if not _volume_of(have, project_id):
            raise VolumeNotTheAgents(volume)
        del self.volumes[volume]
        self.volumes_removed.append(volume)
        return True

    async def preview_volumes(self) -> list[str]:
        return sorted(n for n, labels in self.volumes.items() if _is_preview_volume(n, labels))

    async def env(self, name: str) -> dict[str, str] | None:
        c = self.containers.get(name)
        return dict(c.env) if c else None

    async def read_file(self, name: str, path: str) -> bytes | None:
        if name not in self.containers:
            return None
        return self.files.get(name, {}).get(path)

    async def read_volume_file(
        self, volume: str, path: str, image: str, *, owner_id: str, project_id: str
    ) -> bytes | None:
        _check_deployed_volume(volume)
        labels = self.volumes.get(volume)
        if labels is None or labels.get(ROLE, "deployed") != "deployed":
            return None
        if not _volume_of(labels, project_id):
            raise VolumeNotTheAgents(volume)
        if image not in self.images:
            raise ImageMissing(image)
        data = self.volume_files.get(volume, {}).get(path)
        if data is None:
            raise VolumeFileMissing(volume, path)
        return data

    async def own_image(self) -> str | None:
        return self.api_image

    async def remove_image(self, tag: str) -> bool:
        _check_agent_image(tag)
        return self.images.pop(tag, None) is not None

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
