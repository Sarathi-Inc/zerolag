"""Where connection secrets live: OpenBao KV v2, never PostgreSQL (ADR 0009 §5).

Paths inside the `connections` mount:

    <tenant>/<connection>     a connection's credential (tokens, API key, PKCE verifier)
    apps/<connector_id>       the deployment's OAuth client for a connector

Tenant IDs are UUIDs, so they can't collide with `apps/`. Deleting a secret
removes every version and its metadata, not just the latest version.

The OpenBao client uses the HTTP API through the standard library, like the
payload codec's transit client, so there's no extra dependency.
"""

from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Protocol

from agent_openbao import TokenSource, current, renew

_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class SecretStoreError(Exception):
    """The secret store refused a request (bad token, denied by policy)."""


class SecretStoreUnavailable(SecretStoreError):
    """The secret store couldn't be reached, timed out, or failed on its side."""


def secret_path(*segments: str) -> str:
    """A path from safe segments only: no `..`, slashes or empty parts."""
    for segment in segments:
        if not isinstance(segment, str) or not _SEGMENT.match(segment) or ".." in segment:
            raise ValueError(f"not a safe secret path segment: {segment!r}")
    return "/".join(segments)


class SecretStore(Protocol):
    async def read(self, path: str) -> dict[str, Any] | None: ...

    async def write(self, path: str, data: dict[str, Any]) -> None: ...

    async def delete(self, path: str) -> None:
        """Delete every version of the secret. Deleting a missing secret is fine."""
        ...

    async def list(self, prefix: str) -> list[str]:
        """Secret paths directly under `prefix` (one level; no sub-folders)."""
        ...


class InMemorySecretStore:
    """For tests and local tools. Keeps every version, like KV v2."""

    def __init__(self) -> None:
        self.versions: dict[str, list[dict[str, Any]]] = {}

    async def read(self, path: str) -> dict[str, Any] | None:
        versions = self.versions.get(path)
        return json.loads(json.dumps(versions[-1])) if versions else None

    async def write(self, path: str, data: dict[str, Any]) -> None:
        self.versions.setdefault(path, []).append(json.loads(json.dumps(data)))

    async def delete(self, path: str) -> None:
        self.versions.pop(path, None)

    async def list(self, prefix: str) -> list[str]:
        prefix = prefix.rstrip("/") + "/"
        return sorted(
            p for p in self.versions if p.startswith(prefix) and "/" not in p[len(prefix) :]
        )


class OpenBaoKV:
    """OpenBao's KV v2 engine over its HTTP API."""

    def __init__(
        self,
        addr: str,
        token: str | TokenSource,
        *,
        mount: str = "connections",
        timeout: float = 10.0,
    ) -> None:
        self.addr = addr.rstrip("/")
        self.token = token
        self.mount = mount.strip("/")
        self.timeout = timeout

    def _call(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, again: bool = True
    ) -> Any:
        request = urllib.request.Request(  # noqa: S310 - the address is operator configuration
            f"{self.addr}/v1/{self.mount}/{urllib.parse.quote(path)}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"X-Vault-Token": current(self.token), "Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                raw = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code == 403 and again and renew(self.token):  # expired early: log in again
                return self._call(method, path, body, again=False)
            # The error body names the path at most; it never echoes secret data.
            detail = exc.read().decode(errors="replace")[:200]
            error = SecretStoreUnavailable if exc.code >= 500 else SecretStoreError
            where = f"{self.mount}/{path}"
            raise error(f"OpenBao {method} {where} failed ({exc.code}): {detail}") from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            raise SecretStoreUnavailable(f"OpenBao unreachable at {self.addr}: {reason}") from None
        except (TimeoutError, OSError) as exc:
            raise SecretStoreUnavailable(f"OpenBao at {self.addr}: {exc}") from None
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            raise SecretStoreUnavailable("OpenBao returned an unexpected response") from None

    async def read(self, path: str) -> dict[str, Any] | None:
        body = await asyncio.to_thread(self._call, "GET", f"data/{path}")
        if body is None:
            return None
        try:
            data = body["data"]["data"]
        except (KeyError, TypeError):
            raise SecretStoreUnavailable("OpenBao returned a malformed secret") from None
        return data  # None when the latest version was soft-deleted

    async def write(self, path: str, data: dict[str, Any]) -> None:
        await asyncio.to_thread(self._call, "POST", f"data/{path}", {"data": data})

    async def delete(self, path: str) -> None:
        await asyncio.to_thread(self._call, "DELETE", f"metadata/{path}")

    async def list(self, prefix: str) -> list[str]:
        prefix = prefix.strip("/")
        body = await asyncio.to_thread(self._call, "LIST", f"metadata/{prefix}/")
        if body is None:
            return []
        keys = body.get("data", {}).get("keys", [])
        return sorted(f"{prefix}/{k}" for k in keys if not k.endswith("/"))
