"""The deploy target as Zerolag's readers see it: native agents (scope names, `native/…`)
are answered here from the router's records; every other name goes to the real target
(`inner`), unchanged.

For a native name: `status` is `running` while the router finds its deployed record, Try
session or registered check, else `missing`; `url` is the router's address for it; `env`
holds the agent's key and model token (`AGENT_API_KEY`, `MODEL_API_KEY`) and, for a deployed
task agent, its webhook secret (`WEBHOOK_SECRET`), read from the sealed values or the Try
session, as a container's environment would, so activity and a redeploy's key and secret
reuse read them unchanged (a sealed value that won't open is left out); stopping and
removing are no-ops and `read_file` finds nothing: there is no container.
"""

from typing import Any

from fastapi import FastAPI

from zerolag.agents import router
from zerolag.agents.scope import is_native, parse
from zerolag.runtime.target import DeployTarget, Status, Volumes

_OWN = ("inner", "_app")


class NativeAwareTarget:
    def __init__(self, inner: DeployTarget, app: FastAPI) -> None:
        object.__setattr__(self, "inner", inner)
        object.__setattr__(self, "_app", app)

    # Anything else (a test target's `containers`, `transport`, `client`, `aclose`…) is the
    # inner target's, read and written.
    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _OWN:
            object.__setattr__(self, name, value)
        else:
            setattr(self.inner, name, value)

    async def build(self, tag: str, files: dict[str, str]) -> str:
        return await self.inner.build(tag, files)

    async def run(
        self, name: str, image: str, env: dict[str, str], labels: dict[str, str], role: str,
        volumes: Volumes | None = None,
    ) -> str:  # fmt: skip
        return await self.inner.run(name, image, env, labels, role, volumes=volumes)

    async def stop(self, name: str) -> None:
        if not is_native(name):
            await self.inner.stop(name)

    async def remove(self, name: str) -> None:
        if not is_native(name):
            await self.inner.remove(name)

    async def status(self, name: str) -> Status:
        scope = parse(name)
        if scope is None:
            return await self.inner.status(name)
        app = self._app
        if scope.env == "check":
            found = name in app.state.native_checks
        elif scope.env == "deployed":
            found = await router.deployed_row(app, scope) is not None
        else:
            found = router.preview_session(app, scope) is not None
        return "running" if found else "missing"

    async def url(self, name: str) -> str:
        if is_native(name):
            return router.url(name)
        return await self.inner.url(name)

    async def remove_orphans(self, role: str, keep: set[str]) -> int:
        return await self.inner.remove_orphans(role, keep)

    async def remove_volume(self, name: str) -> None:
        if not is_native(name):
            await self.inner.remove_volume(name)

    @property
    def reaches_docker(self) -> bool:
        return bool(getattr(self.inner, "reaches_docker", False))

    async def remove_data_volume(self, volume: str, *, project_id: str) -> bool:
        return await self.inner.remove_data_volume(volume, project_id=project_id)

    async def preview_volumes(self) -> list[str]:
        return await self.inner.preview_volumes()

    async def env(self, name: str) -> dict[str, str] | None:
        scope = parse(name)
        if scope is None:
            return await self.inner.env(name)
        app = self._app
        if scope.env == "deployed":
            rt = await router.deployed_row(app, scope)
            if rt is None:
                return None
            out: dict[str, str] = {}
            for var, sealed in (
                ("AGENT_API_KEY", rt.agent_key_sealed),
                ("MODEL_API_KEY", rt.agent_token_sealed),
                ("WEBHOOK_SECRET", rt.webhook_secret_sealed),
            ):
                try:
                    out[var] = router.open_sealed(app, sealed)
                except router.Unreadable:
                    pass
            return out
        if scope.env == "preview":
            found = router.preview_session(app, scope)
            if found is None:
                return None
            session, key = found
            return {"AGENT_API_KEY": key, "MODEL_API_KEY": session.model_token}
        return {} if name in app.state.native_checks else None

    async def read_file(self, name: str, path: str) -> bytes | None:
        if is_native(name):
            return None  # no container, no files: its data is in Postgres
        return await self.inner.read_file(name, path)

    async def read_volume_file(
        self, volume: str, path: str, image: str, *, owner_id: str, project_id: str
    ) -> bytes | None:
        return await self.inner.read_volume_file(
            volume, path, image, owner_id=owner_id, project_id=project_id
        )

    async def own_image(self) -> str | None:
        return await self.inner.own_image()

    async def remove_image(self, tag: str) -> bool:
        if not is_native(tag):
            return await self.inner.remove_image(tag)
        return False
