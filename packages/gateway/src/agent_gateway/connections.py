"""Connections from the API (ADR 0009 §5, amended for #216).

A person connects an account (Gmail, Slack, GitHub) or enters an API key (Resend); an
admin binds connections to agents (`PUT /v1/agents/{id}/bindings`).

- **Who:** anyone in the tenant connects their own accounts; owners and admins also make
  *shared* ones, for the tenant or some of its members, and manage every shared one. No
  one sees or manages another person's own connection. Connecting needs a person: an
  API key (a service) can list connections, not make them.
- **Secrets never pass through the gateway's reads.** An OAuth sign-in's start, finish,
  reauthorisation and revocation run on a worker (`ops`, a `ConnectionOp` workflow),
  which has the OpenBao policy for connections. An API key typed in is written by the
  gateway to OpenBao under a create-only policy: it can't read a secret back, or
  overwrite one (deploy/openbao/connections-gateway.hcl), as for webhook secrets.
- **The provider sends the person back to one URL**, the deployment's
  (`CONNECTIONS_REDIRECT_URI`): the UI's callback page, which posts `state` and `code`
  here. A request can't choose it. Only the person who started a sign-in can finish it,
  so a sign-in link sent to someone else can't connect their account to the sender's.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, ClassVar

from .identity import Identity, NotAuthorized
from .registry import require

Ops = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
SHARE_ROLES = ("owner", "admin")


class ConnectionRefused(Exception):
    """`code` and `status` say how to answer; the message is safe to show the caller."""

    STATUS: ClassVar[dict[str, int]] = {
        "not_found": 404,
        "not_permitted": 403,
        "invalid": 422,
        "authorization_invalid": 400,
        "not_usable": 409,
        "app_missing": 409,
        "provider_error": 502,
    }

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.status = self.STATUS.get(code, 400)


class Connections:
    def __init__(
        self,
        db: Any,
        catalog: Any,
        ops: Ops,
        *,
        redirect_uri: str,
        key_secrets: Any = None,  # the `connections` KV mount, create-only for the gateway
    ) -> None:
        from agent_connections import ConnectionService

        from .service import _NoSecrets

        self.catalog = catalog
        self.ops = ops
        self.redirect_uri = redirect_uri
        # Reading records needs no secret; this one can't reach any.
        self.records = ConnectionService(db, _NoSecrets(), catalog)
        self.keys = ConnectionService(db, key_secrets, catalog) if key_secrets else None

    # --- what can be connected ----------------------------------------------------------------

    def connectors(self, identity: Identity) -> list[dict[str, Any]]:
        from agent_spec.catalog import PLATFORM_CONNECTOR, AuthType

        require(identity, "read_agents")
        latest = {e.connector_id: self.catalog.latest(e.connector_id) for e in self.catalog}
        return [
            {
                "id": entry.connector_id,
                "version": entry.version,
                "title": entry.title,
                "description": entry.description,
                "auth": entry.auth.value,
                "scopes": list(entry.scopes),
            }
            for entry in sorted(latest.values(), key=lambda e: e.connector_id)
            if entry.connector_id != PLATFORM_CONNECTOR and entry.auth is not AuthType.NONE
        ]

    # --- reading ------------------------------------------------------------------------------

    async def list(self, identity: Identity, connector: str | None = None) -> list[dict[str, Any]]:
        from agent_connections import connection_dict

        require(identity, "read_agents")
        found = await self.records.list_usable(
            identity.tenant_id, identity.principal_id, connector, admin=_admin(identity)
        )
        return [_shown(connection_dict(c), identity) for c in found]

    async def get(self, identity: Identity, connection_id: str) -> dict[str, Any]:
        from agent_connections import ConnectionNotFound, connection_dict

        require(identity, "read_agents")
        try:
            found = await self.records.get(
                identity.tenant_id, identity.principal_id, connection_id, admin=_admin(identity)
            )
        except (ConnectionNotFound, ValueError):
            raise ConnectionRefused("not_found", f"no connection {connection_id}") from None
        return _shown(connection_dict(found), identity)

    # --- making and ending --------------------------------------------------------------------

    async def create(
        self,
        identity: Identity,
        *,
        connector: str,
        display_name: str,
        shared: bool = False,
        shared_with: list[str] | None = None,
        scopes: list[str] | None = None,
        credential: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """An OAuth connector: a pending connection and the URL to send the person to.
        An API-key connector: an active connection, with the key written to OpenBao."""
        from agent_spec.catalog import PLATFORM_CONNECTOR, AuthType

        self._person(identity)
        if (shared or shared_with) and not _admin(identity):
            raise NotAuthorized("only owners and admins can make shared connections")
        if shared_with is not None and not shared:
            raise ConnectionRefused("invalid", "shared_with is for shared connections")
        entry = self.catalog.latest(connector)
        if entry is None or connector == PLATFORM_CONNECTOR or entry.auth is AuthType.NONE:
            raise ConnectionRefused("invalid", f"'{connector}' isn't a connector to connect")
        if entry.auth is AuthType.OAUTH2:
            if credential:
                raise ConnectionRefused("invalid", f"'{connector}' connects by signing in")
            return await self._op(
                "begin_oauth",
                identity,
                connector_id=connector,
                display_name=display_name,
                redirect_uri=self.redirect_uri,
                scopes=scopes,
                shared=shared,
                shared_with=shared_with,
            )
        if not credential:
            raise ConnectionRefused("invalid", f"'{connector}' needs its {entry.auth.value}")
        return await self._with_key(
            identity, entry, display_name, credential, shared, shared_with, scopes
        )

    async def complete(self, identity: Identity, *, state: str, code: str) -> dict[str, Any]:
        self._person(identity)
        return await self._op("complete_oauth", identity, state=state, code=code)

    async def reauthorize(self, identity: Identity, connection_id: str) -> dict[str, Any]:
        self._person(identity)
        return await self._op(
            "reauthorize", identity, connection_id=connection_id, redirect_uri=self.redirect_uri
        )

    async def revoke(self, identity: Identity, connection_id: str) -> dict[str, Any]:
        self._person(identity)
        return await self._op("revoke", identity, connection_id=connection_id)

    # --- internals ----------------------------------------------------------------------------

    @staticmethod
    def _person(identity: Identity) -> None:
        require(identity, "run")  # any role in the tenant
        if identity.kind != "user":
            raise NotAuthorized("connections are made and ended by a person, not an API key")

    async def _op(self, op: str, identity: Identity, **args: Any) -> dict[str, Any]:
        from agent_connections import ConnectionOpFailed

        # Who, from the verified identity only.
        trusted = {
            "tenant_id": identity.tenant_id,
            "principal_id": identity.principal_id,
            "admin": _admin(identity),
        }
        try:
            answer = await self.ops(op, {**args, **trusted})
        except ConnectionOpFailed as exc:
            raise ConnectionRefused(exc.code, str(exc)) from None
        answer["connection"] = _shown(answer["connection"], identity)
        return answer

    async def _with_key(
        self,
        identity: Identity,
        entry: Any,
        display_name: str,
        credential: dict[str, str],
        shared: bool,
        shared_with: list[str] | None,
        scopes: list[str] | None,
    ) -> dict[str, Any]:
        from agent_connections import InvalidConnection, connection_dict

        if self.keys is None:
            raise ConnectionRefused("not_usable", "this gateway can't store API keys")
        try:
            made = await self.keys.create_with_secret(
                identity.tenant_id,
                identity.principal_id,
                connector_id=entry.connector_id,
                display_name=display_name,
                credential=credential,
                shared=shared,
                shared_with=shared_with,
                scopes=scopes or (),
            )
        except InvalidConnection as exc:
            raise ConnectionRefused("invalid", str(exc)) from None
        return {"connection": _shown(connection_dict(made), identity)}


def _admin(identity: Identity) -> bool:
    return bool(identity.roles & set(SHARE_ROLES))


def _shown(connection: dict[str, Any], identity: Identity) -> dict[str, Any]:
    """The record, and what this caller may do with it."""
    owner, created_by = connection["owner_principal_id"], connection["created_by"]
    mine = owner == identity.principal_id
    if owner is not None:
        manage = mine
    else:
        manage = _admin(identity) or created_by == identity.principal_id
    shown = {k: v for k, v in connection.items() if k != "tenant_id"}
    shown["can_manage"] = manage and identity.kind == "user"
    shown["can_use"] = (
        mine
        if owner is not None
        else connection["shared_with"] is None or identity.principal_id in connection["shared_with"]
    )
    return shown
