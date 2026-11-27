"""`ZEROLAG_RUNTIME=inprocess`: agent "containers" served inside the API process.

For e2e and local development only, where there is no Docker daemon: it is never the
default and is chosen only by that env var. A container is the rendered package of the
image it was "built" from, served by `InProcessAgent` with the env a real container gets,
so its model calls go to MODEL_BASE_URL (the gateway) like a real agent's. There is no
isolation at all: never use it to run agents people can't already run on this machine.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx2

from zerolag.generate.runner import InProcessAgent
from zerolag.runtime.target import FakeContainer, FakeTarget, RunFailed, _check_role, _labels

log = logging.getLogger(__name__)

ENV_VAR = "ZEROLAG_RUNTIME"
MODE = "inprocess"
DOCKER = "docker"  # the default: agents run as containers on the local Docker daemon


@dataclass
class InProcessTarget(FakeTarget):
    """FakeTarget whose containers run the files their image was built from."""

    # Carries the agents' model calls; None lets each agent make its own HTTP client.
    model_http: httpx2.AsyncClient | None = None

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str
    ) -> str:
        all_labels = _labels(labels, role)
        files = self.images.get(image)
        if files is None:
            raise RunFailed(f"The agent image {image} is missing. Build the agent again.")
        await self._close(name)
        agent = InProcessAgent(files, env, http_client=self.model_http)
        cid = f"inproc{next(self._ids)}"
        self.containers[name] = FakeContainer(cid, image, dict(env), all_labels, role, agent)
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

    async def aclose(self) -> None:
        for name in list(self.containers):
            await self._close(name)

    async def _close(self, name: str) -> None:
        if (c := self.containers.pop(name, None)) is not None:
            await _aclose(c.app)


async def _aclose(app: Any) -> None:
    if isinstance(app, InProcessAgent):
        try:
            await app.aclose()
        except Exception:
            log.exception("could not shut down an in-process agent")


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
