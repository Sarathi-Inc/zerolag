"""The connection steps a person starts from the API (ADR 0009 §5, amended for #216).

Each step reads or writes a connection's secret, so it runs where the secret store is
reachable: on a worker, never in the gateway. The gateway asks for one (as a short
workflow, `agent_worker.connection_ops`) and gets back only what's safe to show: the
connection's record, and for an OAuth sign-in the provider's URL to visit.

`run_op` is that step: plain values in, plain values out, and a failure as
`ConnectionOpFailed` with a stable code the gateway answers with.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .oauth import OAuthAppMissing, OAuthError
from .service import (
    AuthorizationInvalid,
    Connection,
    ConnectionNotFound,
    ConnectionNotUsable,
    ConnectionService,
    InvalidConnection,
    NotPermitted,
)

OPS = ("begin_oauth", "complete_oauth", "reauthorize", "revoke")


class ConnectionOpFailed(Exception):
    """`code` is one of: not_found, not_permitted, invalid, authorization_invalid,
    not_usable, app_missing, provider_error. The message is safe to show the caller."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def connection_dict(connection: Connection) -> dict[str, Any]:
    """What may be shown about a connection: never a credential (it has none)."""
    out: dict[str, Any] = {}
    for name in Connection.__dataclass_fields__:
        value = getattr(connection, name)
        if isinstance(value, datetime):
            value = value.isoformat()
        elif isinstance(value, tuple):
            value = list(value)
        out[name] = value
    out["shared"] = connection.shared
    return out


def _failed(exc: Exception) -> ConnectionOpFailed:
    for kind, code in (
        (ConnectionNotFound, "not_found"),
        (NotPermitted, "not_permitted"),
        (InvalidConnection, "invalid"),
        (AuthorizationInvalid, "authorization_invalid"),
        (ConnectionNotUsable, "not_usable"),
        (OAuthAppMissing, "app_missing"),
        (OAuthError, "provider_error"),
    ):
        if isinstance(exc, kind):
            return ConnectionOpFailed(code, str(exc))
    raise exc


async def run_op(service: ConnectionService, op: str, args: dict[str, Any]) -> dict[str, Any]:
    """One step, for the tenant and principal in `args` (from the caller's verified
    identity, set by the gateway; never from a request body)."""
    tenant, principal = args["tenant_id"], args["principal_id"]
    admin = bool(args.get("admin"))
    try:
        if op == "begin_oauth":
            connection, url = await service.begin_oauth(
                tenant,
                principal,
                connector_id=args["connector_id"],
                display_name=args["display_name"],
                redirect_uri=args["redirect_uri"],
                scopes=args.get("scopes"),
                shared=bool(args.get("shared")),
                shared_with=args.get("shared_with"),
            )
            return {"connection": connection_dict(connection), "authorize_url": url}
        if op == "complete_oauth":
            connection = await service.complete_oauth(
                tenant, principal, state=args["state"], code=args["code"]
            )
            return {"connection": connection_dict(connection)}
        if op == "reauthorize":
            connection, url = await service.reauthorize(
                tenant,
                principal,
                args["connection_id"],
                redirect_uri=args["redirect_uri"],
                admin=admin,
            )
            return {"connection": connection_dict(connection), "authorize_url": url}
        if op == "revoke":
            connection = await service.revoke(tenant, principal, args["connection_id"], admin=admin)
            return {"connection": connection_dict(connection)}
    except Exception as exc:  # mapped to a code, or re-raised as it is
        raise _failed(exc) from None
    raise ValueError(f"no connection step {op!r}")
