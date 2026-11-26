"""Real connectors: the connector activity's executor for catalog pieces (ADR 0009 §5-6, #101).

For each call it:

1. Finds the catalog entry and action the spec named (from the trusted call, not data).
2. Takes the connection from the run's trusted bindings (acceptance #22), and fetches
   its credential **inside the activity**, just in time. The credential is passed to the
   piece runtime for this call only. It's never returned, logged or put in an error, so
   it never reaches workflow history, traces or payloads (acceptance #23).
3. Passes our idempotency key to the provider when the piece has a prop for it.
4. Normalises what went wrong:
   - 401 (or a connector's override, like Resend's 400 for a bad key) becomes
     `not_authenticated`, and the connection moves to `needs_reauth`;
   - 429 is `rate_limited`, with the provider's Retry-After, which the retry waits for;
   - a **write** whose request may have reached the provider (a timeout, a 5xx, a
     dropped connection) is reported as an unknown outcome, so the operation journal
     marks it uncertain instead of failed, and it's never retried blindly (§10, #56).
5. Runs the piece in the run's sandbox, from its verified package, when the worker
   has a sandbox launcher (ADR 0010 §7, #115); otherwise in the shared runtime, for
   development. A sandbox lost mid-call is, for a write, an unknown outcome.
6. Stores files the piece wrote under the tenant's object-storage prefix, and puts
   their keys in the output in place of the runtime's references.
"""

from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.request
from typing import Any

from agent_engine import ConnectorCall, NodeError, StepResult
from agent_spec import CanonicalError
from agent_spec.catalog import AuthType, Catalog, CatalogEntry, ConnectorKind
from agent_telemetry import inject

_FILE_REF = re.compile(r"^agent-builder-file://(\d+)/")
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class OutcomeUnknown(Exception):
    """A write may or may not have reached the provider. The journal records it as uncertain."""


class PieceRuntimeClient:
    """The piece runtime's HTTP API (runtime/piece-runtime). With `path="/v1/call"`, an
    MCP host's in a sandbox (packages/mcp-host): the same contract and answers."""

    def __init__(
        self, url: str, token: str, *, timeout: float = 90.0, path: str = "/v1/run"
    ) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.path = path

    async def run(self, body: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(self._post, body)

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - operator configuration
            f"{self.url}{self.path}",
            data=json.dumps(body).encode(),
            # The trace continues in the service called (#38).
            headers=inject(
                {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
            ),
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            detail = _error_of(exc.read())
            if exc.code == 502:
                # A sandbox's gateway: the sandbox had the call and went away (#115).
                return {
                    "ok": False,
                    "error": {
                        "code": "connector_error",
                        "message": "the sandbox went away during the call",
                        "retryable": True,
                        "sent": None,
                    },
                }
            if exc.code == 503:  # busy, or (a gateway) the sandbox wasn't reached
                raise NodeError(
                    CanonicalError.CONNECTOR_ERROR, f"the piece runtime is unavailable ({detail})"
                ) from None
            raise NodeError(
                CanonicalError.INTERNAL_ERROR,
                f"the piece runtime refused the call ({exc.code}: {detail})",
            ) from None
        except TimeoutError:
            # The runtime may have dispatched the action: unknown, not "not sent".
            return {
                "ok": False,
                "error": {
                    "code": "execution_timed_out",
                    "message": "the piece runtime timed out",
                    "retryable": True,
                    "sent": None,
                },
            }
        except (urllib.error.URLError, OSError) as exc:
            raise NodeError(
                CanonicalError.CONNECTOR_ERROR,
                f"the piece runtime is unreachable: {getattr(exc, 'reason', exc)}",
            ) from None


def _error_of(raw: bytes) -> str:
    try:
        return str(json.loads(raw).get("error", ""))[:200]
    except (ValueError, AttributeError):
        return ""


class CatalogConnectors:
    """Runs catalog connector actions with the run's connections: pieces through the piece
    runtime, MCP tools on their MCP servers (#102)."""

    def __init__(
        self,
        *,
        catalog: Catalog,
        connections: Any,  # agent_connections.ConnectionService
        runtime: Any = None,  # PieceRuntimeClient, or anything with `async run(body) -> dict`
        pieces: dict[str, str] | None = None,  # piece package -> name in connectors/pieces.lock
        objects: Any = None,  # an object store, for files the piece writes
        mcp_servers: dict[str, Any] | None = None,  # catalog `source` -> McpServer
        sandboxes: Any = None,  # SandboxLauncher: pieces run in the run's sandbox (#115)
        files: Any = None,  # run_files.RunFiles: files into and out of steps (ADR 0019)
    ) -> None:
        """With `sandboxes`, every piece call runs in its run's sandbox, from the run's
        verified package, and a run without a package can't call pieces. Without it,
        pieces run in the shared `runtime`: for development and tests only."""
        self.sandboxes = sandboxes
        self.catalog = catalog
        self.connections = connections
        self.runtime = runtime
        self.pieces = pieces or {}
        self.objects = objects
        self.mcp_servers = mcp_servers or {}
        self.files = files

    @classmethod
    def pieces_from_lock(cls, lock_path: str) -> dict[str, str]:
        with open(lock_path, encoding="utf-8") as f:
            lock = json.load(f)
        return {entry["package"]: name for name, entry in lock["pieces"].items()}

    async def run(self, call: ConnectorCall) -> StepResult:
        entry, action = self._resolve(call)
        runtime = await self._runtime(call) if entry.kind is ConnectorKind.PIECE else None
        credential = await self._credential(call, entry)
        if entry.kind is ConnectorKind.MCP:
            outcome = await self._mcp(entry, action, call, credential)
            secrets = [v for v in credential.secret.values() if isinstance(v, str) and len(v) >= 6]
            if outcome.get("ok"):
                return StepResult(_scrub(outcome["output"], secrets))
            await self._failed(call, entry, outcome["error"], secrets)
        props = dict(call.input)
        if self.files is not None:  # the run's files, as the piece takes them
            props = await self.files.inline(call, props, max_bytes=action.max_file_bytes)
        if action.idempotency_prop:
            props[action.idempotency_prop] = call.idempotency_key
        result = await runtime.run(  # type: ignore[union-attr]
            {
                "piece": self.pieces[entry.source],  # type: ignore[index]
                "action": action.binding,
                "credential": _runtime_credential(credential),
                "props": props,
                "egress": list(entry.egress),
                "writes": action.writes,
                "call": {
                    "tenant_id": call.tenant_id,
                    "execution_id": call.execution_id,
                    "node_id": call.node_id,
                    "instance": call.instance,
                    "attempt": call.attempt,
                },
            }
        )
        secrets = [v for v in credential.secret.values() if isinstance(v, str) and len(v) >= 6]
        if result.get("ok"):
            output = await self._files(call, result.get("output"), result.get("files") or [])
            return StepResult(_scrub(output, secrets))
        await self._failed(call, entry, result.get("error") or {}, secrets)
        raise AssertionError("unreachable")  # pragma: no cover

    # --- steps -----------------------------------------------------------------------

    def _resolve(self, call: ConnectorCall) -> tuple[CatalogEntry, Any]:
        if call.connector_id is None or call.connector_version is None:
            raise NodeError(
                CanonicalError.CONNECTOR_ERROR, f"'{call.connector}' has no catalog entry"
            )
        entry = self.catalog.get(call.connector_id, call.connector_version)
        if entry is None:
            raise NodeError(
                CanonicalError.CONNECTOR_ERROR,
                f"{call.connector_id}@{call.connector_version} is not in this worker's catalog",
            )
        action = entry.actions.get(call.action)
        if action is None:
            raise NodeError(CanonicalError.INVALID_INPUT, f"no action '{call.action}'")
        if entry.kind is ConnectorKind.MCP:
            server = self.mcp_servers.get(entry.source)
            if self.sandboxes is not None and server is not None and server.transport == "stdio":
                raise NodeError(
                    CanonicalError.CONNECTOR_ERROR,
                    f"{entry.source} is a stdio MCP server: with sandboxes, those run in the "
                    "run's sandbox, from its package, never on the worker",
                )
            if server is None and self.sandboxes is None:
                raise NodeError(
                    CanonicalError.CONNECTOR_ERROR,
                    f"{entry.connector_id}'s MCP server '{entry.source}' isn't configured here",
                )
            return entry, action
        if entry.kind is not ConnectorKind.PIECE or entry.source not in self.pieces:
            raise NodeError(
                CanonicalError.CONNECTOR_ERROR,
                f"{entry.connector_id} isn't a piece this worker's runtime has",
            )
        if self.runtime is None and self.sandboxes is None:
            raise NodeError(CanonicalError.CONNECTOR_ERROR, "no piece runtime configured here")
        return entry, action

    async def _mcp(self, entry: CatalogEntry, action: Any, call: ConnectorCall, credential: Any):
        """An HTTP MCP server directly; a stdio one in the run's sandbox when the worker
        uses sandboxes (#115), else (development) as a local subprocess."""
        from .mcp_connectors import call_tool, tool_request

        server = self.mcp_servers.get(entry.source)
        if server is not None:
            return await call_tool(server, entry, action, call, credential)
        if not call.package or not call.tenant_id:
            raise NodeError(
                CanonicalError.INTERNAL_ERROR,
                f"{entry.source} runs only in a run's sandbox, and this run has no package",
            )
        host = await self.sandboxes.mcp_for(
            call.tenant_id, call.execution_id, call.package, entry.source
        )
        request = tool_request(action, call, _runtime_credential(credential))
        request["credential"] = request.pop("secret")
        return await host.run(request)

    async def _runtime(self, call: ConnectorCall) -> Any:
        """The run's sandbox when this worker uses them, else the shared runtime."""
        if self.sandboxes is None:
            return self.runtime
        if not call.package or not call.tenant_id:
            raise NodeError(
                CanonicalError.INTERNAL_ERROR,
                "this worker runs pieces only in a run's sandbox, from its verified package, "
                "and this run has no package",
            )
        return await self.sandboxes.runtime_for(call.tenant_id, call.execution_id, call.package)

    async def _credential(self, call: ConnectorCall, entry: CatalogEntry) -> Any:
        from agent_connections import (
            ConnectionNotFound,
            ConnectionNotUsable,
            NeedsReauth,
            RefreshUnavailable,
        )

        if not call.connection_id or not call.tenant_id or not call.principal_id:
            raise NodeError(
                CanonicalError.CONNECTION_REQUIRED, f"no connection is bound for '{call.connector}'"
            )
        try:
            return await self.connections.credential(
                call.tenant_id,
                call.connection_id,
                principal_id=call.principal_id,
                connector_id=entry.connector_id,
            )
        except NeedsReauth as exc:
            raise NodeError(CanonicalError.NOT_AUTHENTICATED, str(exc)) from None
        except (ConnectionNotFound, ConnectionNotUsable) as exc:
            raise NodeError(CanonicalError.CONNECTION_REQUIRED, str(exc)) from None
        except RefreshUnavailable as exc:
            raise NodeError(CanonicalError.CONNECTOR_ERROR, str(exc)) from None

    async def _failed(
        self, call: ConnectorCall, entry: CatalogEntry, error: dict[str, Any], secrets: list[str]
    ) -> None:
        status = error.get("status")
        message = _scrub(str(error.get("message") or "the connector failed"), secrets)[:500]
        rule = entry.error_rule(status, message)
        code = rule.code if rule else _code(error.get("code"))
        if code is CanonicalError.NOT_AUTHENTICATED and call.connection_id:
            await self.connections.mark_needs_reauth(
                call.tenant_id,
                call.connection_id,
                f"the provider rejected the credential: {message}",
            )
        definitive = (
            error.get("sent") is False  # nothing left the runtime
            or (isinstance(status, int) and 400 <= status < 500)  # the provider said no
            or rule is not None  # a reviewed provider answer (e.g. Slack's ok: false)
        )
        if call.side_effects and not definitive:
            raise OutcomeUnknown(f"{call.connector}.{call.action}: {message}")
        retry_after = error.get("retry_after")
        raise NodeError(
            code, message, retry_after=float(retry_after) if retry_after is not None else None
        )

    async def _files(self, call: ConnectorCall, output: Any, files: list[dict[str, Any]]) -> Any:
        if not files:
            return output
        if self.files is not None and call.tenant_id:  # run files (ADR 0019 §6)
            kept = await self.files.keep(call, files)

            def ref(value: Any) -> Any:
                if isinstance(value, str) and (m := _FILE_REF.match(value)):
                    index = int(m.group(1))
                    return kept[index] if index < len(kept) else value
                if isinstance(value, dict):
                    return {k: ref(v) for k, v in value.items()}
                if isinstance(value, list):
                    return [ref(v) for v in value]
                return value

            return ref(output)
        if self.objects is None or not call.tenant_id:
            raise NodeError(
                CanonicalError.CONNECTOR_ERROR, "the piece wrote files, and there's no store"
            )
        import base64

        keys = []
        instance = _SAFE.sub("_", call.instance)
        for i, f in enumerate(files):
            name = _SAFE.sub("_", str(f.get("name") or "file"))[:100] or "file"
            folder = f"tenants/{call.tenant_id}/connector-files/{call.execution_id}/{instance}"
            key = f"{folder}/{i}-{name}"
            await asyncio.to_thread(self.objects.put, key, base64.b64decode(f["data"]))
            keys.append(key)

        def swap(value: Any) -> Any:
            if isinstance(value, str) and (m := _FILE_REF.match(value)):
                index = int(m.group(1))
                return keys[index] if index < len(keys) else value
            if isinstance(value, dict):
                return {k: swap(v) for k, v in value.items()}
            if isinstance(value, list):
                return [swap(v) for v in value]
            return value

        return swap(output)


PieceConnectors = CatalogConnectors  # the name it had in #101


def _code(value: Any) -> CanonicalError:
    try:
        return CanonicalError(value)
    except ValueError:
        return CanonicalError.CONNECTOR_ERROR


def _runtime_credential(credential: Any) -> dict[str, Any]:
    secret = credential.secret
    if credential.auth_type == AuthType.API_KEY.value:
        return {"type": "api_key", "api_key": secret["api_key"]}
    if credential.auth_type == AuthType.BASIC.value:
        return {"type": "basic", "username": secret["username"], "password": secret["password"]}
    if credential.auth_type == AuthType.OAUTH2.value:
        return {
            "type": "oauth2",
            "access_token": secret["access_token"],
            "token_type": secret.get("token_type", "Bearer"),
        }
    raise NodeError(CanonicalError.CONNECTOR_ERROR, f"unsupported auth type {credential.auth_type}")


def _scrub(value: Any, secrets: list[str]) -> Any:
    """Belt and braces: a provider that echoes the credential back doesn't leak it."""
    if not secrets:
        return value
    if isinstance(value, str):
        for s in secrets:
            value = value.replace(s, "[redacted]")
        return value
    if isinstance(value, dict):
        return {k: _scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, secrets) for v in value]
    return value


async def check_bindings(spec: Any, context: Any, connections: Any) -> None:
    """At admission (acceptance #22): every catalog connector the spec uses is bound to a
    connection that's in the run's tenant, active, the right connector, and usable by
    the run's principal. Raises ConnectionRequired."""
    from agent_connections import ConnectionNotFound
    from agent_engine.errors import ConnectionRequired
    from agent_spec.catalog import PLATFORM_CONNECTOR

    bindings = dict(getattr(context, "connections", None) or {})
    needed = {n: u for n, u in spec.connectors.items() if u.connector_id != PLATFORM_CONNECTOR}
    extra = sorted(set(bindings) - set(needed))
    if extra:
        raise ConnectionRequired(f"bindings for connectors the spec doesn't use: {extra}")
    for name, use in sorted(needed.items()):
        connection_id = bindings.get(name)
        if connection_id is None:
            raise ConnectionRequired(f"'{name}' ({use.connector_id}) needs a connection")
        try:
            connection = await connections.get(
                context.tenant_id, context.principal_id, connection_id
            )
        except ConnectionNotFound:
            raise ConnectionRequired(f"'{name}': no usable connection {connection_id}") from None
        if connection.connector_id != use.connector_id:
            raise ConnectionRequired(
                f"'{name}' needs a {use.connector_id} connection, not {connection.connector_id}"
            )
        if connection.status != "active":
            raise ConnectionRequired(f"'{name}': the connection is {connection.status}")
