"""`ZEROLAG_RUNTIME=inprocess`: agent "containers" served inside the API process.

For e2e and local development only, where there is no Docker daemon: it is never the
default and is chosen only by that env var. A container is the rendered package of the
image it was "built" from, served by `InProcessAgent` with the env a real container gets,
so its model calls go to MODEL_BASE_URL (the gateway) like a real agent's. There is no
isolation at all: never use it to run agents people can't already run on this machine.
"""

import asyncio
import logging
import shutil
import tempfile
import weakref
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2

from zerolag.generate.runner import InProcessAgent
from zerolag.runtime.target import (
    AGENT_DATA,
    FakeContainer,
    FakeTarget,
    ImageMissing,
    Volumes,
    _check_preview_volume,
    _check_role,
    _labels,
    _removable,
)

log = logging.getLogger(__name__)

ENV_VAR = "ZEROLAG_RUNTIME"
MODE = "inprocess"
DOCKER = "docker"  # the default: agents run as containers on the local Docker daemon


@dataclass
class InProcessTarget(FakeTarget):
    """FakeTarget whose containers run the files their image was built from."""

    # Carries the agents' model calls; None lets each agent make its own HTTP client.
    model_http: httpx2.AsyncClient | None = None
    # Where volumes live: a directory per volume, made on first use and never removed (the
    # in-process stand-in for `zl-data-<slug>`). Defaults to a temp dir per target.
    volume_root: Path | None = None

    def volume_dir(self, volume: str) -> Path:
        if self.volume_root is None:
            self.volume_root = Path(tempfile.mkdtemp(prefix="zerolag-volumes-"))
        return self.volume_root / volume

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str,
        volumes: Volumes | None = None,
    ) -> str:  # fmt: skip
        all_labels = _labels(labels, role)
        mounts = self._ensure_volumes(volumes, role, all_labels)
        files = self.images.get(image)
        if files is None:
            raise ImageMissing(image)
        await self._close(name)
        # Only the data mount means anything here: the template keeps SQLite under it.
        data_dir = next((self.volume_dir(v) for v, p in mounts.items() if p == AGENT_DATA), None)
        agent = InProcessAgent(files, env, http_client=self.model_http, data_dir=data_dir)
        loop = asyncio.get_running_loop()
        _executors[agent] = (loop, loop._default_executor)  # type: ignore[attr-defined]
        cid = f"inproc{next(self._ids)}"
        self.containers[name] = FakeContainer(
            cid, image, dict(env), all_labels, role, agent, volumes=mounts
        )
        return cid

    async def stop(self, name: str) -> None:
        if (c := self.containers.get(name)) is not None:
            c.status = "exited"
            await _aclose(c.app)

    async def remove(self, name: str) -> None:
        await self._close(name)

    async def remove_orphans(self, role: str, keep: set[str]) -> None:
        _check_role(role)
        for name in [n for n, c in self.containers.items() if c.role == role and n not in keep]:
            await self._close(name)

    async def remove_volume(self, name: str) -> None:
        _check_preview_volume(name)
        if name in self.volumes and not _removable(self.volumes[name]):
            return  # never one made for anything but a preview
        self.volumes.pop(name, None)
        self.volumes_removed.append(name)
        # Safe only because `zl-pdata-` never overlaps a deployed agent's `zl-data-<slug>`.
        shutil.rmtree(self.volume_dir(name), ignore_errors=True)

    async def aclose(self) -> None:
        for name in list(self.containers):
            await self._close(name)

    async def _close(self, name: str) -> None:
        if (c := self.containers.pop(name, None)) is not None:
            await _aclose(c.app)


# Each agent's loop and that loop's default executor from before it started. A task agent's
# DBOS makes its own pool the loop's default executor and shuts it down when the agent stops:
# without putting the old one back, every later `to_thread` or DNS lookup in this process fails.
_executors: "weakref.WeakKeyDictionary[Any, tuple[Any, Any]]" = weakref.WeakKeyDictionary()


async def _aclose(app: Any) -> None:
    if isinstance(app, InProcessAgent):
        try:
            await app.aclose()
        except Exception:
            log.exception("could not shut down an in-process agent")
        finally:
            _restore_executor(app)


def _restore_executor(agent: Any) -> None:
    loop, before = _executors.pop(agent, (None, None))
    if loop is None or loop is not asyncio.get_running_loop():
        return
    if loop._default_executor is not before:  # type: ignore[attr-defined]
        loop.set_default_executor(before or ThreadPoolExecutor())


def from_env(environ: Mapping[str, str]) -> InProcessTarget | None:
    """The in-process target when `ZEROLAG_RUNTIME=inprocess`; None (the Docker target) when
    it is `docker` or unset. Any other value is refused rather than guessed at."""
    value = environ.get(ENV_VAR, "")
    if value in ("", DOCKER):
        return None
    if value != MODE:
        raise ValueError(f"{ENV_VAR} must be {DOCKER!r} or {MODE!r} (e2e/dev only), not {value!r}")
    log.warning("ZEROLAG_RUNTIME=inprocess: agents run inside the API process (e2e/dev only)")
    return InProcessTarget()
