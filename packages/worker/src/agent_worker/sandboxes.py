"""A run's sandbox, from the worker's side (ADR 0010 §7, #115).

A run started from a verified package runs its pieces, and its stdio MCP servers, in
its own sandbox. For each such call, the connector activity asks the sandbox launcher
for the run's sandbox, then calls the piece host (or the MCP server's host) inside it
through the gateway:

* **One sandbox per run, created when first needed.** Creation is idempotent per
  tenant and execution, so every call, from any worker, gets the same sandbox. A
  sandbox that stopped, or was collected while the run waited, is replaced. It owns
  no state, so the run loses nothing.
* **The package decides what runs.** The launcher verifies the package (signature,
  contents) before it starts anything, and takes the egress allow-list from it.
* **Credentials only per call:** the access token goes in that call's body, as with
  the shared runtime. The sandbox never gets a refresh token or OpenBao access.
* **Released when the run ends**, by the workflow's final activity. The launcher's
  idle timeout and collection cover a worker that never gets there.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from typing import Any

from agent_engine import NodeError
from agent_spec import CanonicalError
from agent_telemetry import inject

from .connectors import PieceRuntimeClient


def sandbox_id(tenant_id: str, execution_id: str) -> str:
    from agent_sandbox import sandbox_id as launcher_id

    return launcher_id(tenant_id, execution_id)


class SandboxLauncher:
    """The sandbox launcher's API (packages/sandbox), for the worker."""

    def __init__(self, url: str, token: str, *, timeout: float = 180.0) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout  # verifying, pulling and starting a sandbox

    async def runtime_for(
        self, tenant_id: str, execution_id: str, package: str
    ) -> PieceRuntimeClient:
        """The piece host in this run's sandbox, created if it isn't running."""
        body = {"tenant_id": tenant_id, "execution_id": execution_id, "package": package}
        sandbox = await asyncio.to_thread(self._call, "POST", "/v1/sandboxes", body)
        return PieceRuntimeClient(sandbox["endpoint"], sandbox["token"])

    async def mcp_for(
        self, tenant_id: str, execution_id: str, package: str, source: str
    ) -> PieceRuntimeClient:
        """The MCP host for one of the package's stdio servers, in this run's sandbox."""
        body = {"tenant_id": tenant_id, "execution_id": execution_id, "package": package}
        sandbox = await asyncio.to_thread(self._call, "POST", "/v1/sandboxes", body)
        if source not in sandbox.get("mcp", []):
            raise NodeError(
                CanonicalError.CONNECTOR_ERROR,
                f"the run's package has no MCP server for '{source}'",
            )
        return PieceRuntimeClient(
            f"{sandbox['endpoint']}/mcp/{source}", sandbox["token"], path="/v1/call"
        )

    async def release(self, tenant_id: str, execution_id: str) -> None:
        sid = sandbox_id(tenant_id, execution_id)
        await asyncio.to_thread(self._call, "DELETE", f"/v1/sandboxes/{sid}", None)

    def _call(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - operator configuration
            self.url + path,
            data=json.dumps(body).encode() if body is not None else None,
            # The trace continues in the service called (#38).
            headers=inject(
                {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
            ),
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            detail = _detail(exc.read())
            if exc.code in (409, 422):  # not verified, or a conflicting package: never retry
                raise NodeError(
                    CanonicalError.INTERNAL_ERROR, f"the run's sandbox was refused: {detail}"
                ) from None
            # Nothing was sent to a provider: the call is safe to retry.
            raise NodeError(
                CanonicalError.CONNECTOR_ERROR,
                f"the run's sandbox isn't available ({exc.code}: {detail})",
            ) from None
        except (urllib.error.URLError, OSError) as exc:
            raise NodeError(
                CanonicalError.CONNECTOR_ERROR,
                f"the sandbox launcher is unreachable: {getattr(exc, 'reason', exc)}",
            ) from None


def _detail(raw: bytes) -> str:
    try:
        return str(json.loads(raw).get("error", ""))[:200]
    except (ValueError, AttributeError):
        return ""
