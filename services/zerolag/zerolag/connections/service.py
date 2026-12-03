"""Which provider serves which connection, and the owner's connection lookups."""

from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.connections.composio import ComposioProvider, composio_configured
from zerolag.connections.custom import CustomProvider
from zerolag.connections.models import Connection
from zerolag.connections.provider import ConnectionProvider

NOT_CONNECTED = "That app isn't connected."
NEEDS_RECONNECT = "That app needs reconnecting."


def providers(app: Any) -> dict[str, ConnectionProvider]:
    """The providers this Zerolag can use, by name ("composio", later "http" and "mcp").

    Tests set `app.state.connection_providers` to a dict (e.g. {"composio": FakeProvider()}).
    Otherwise Composio is present only when its key is set; with no key its apps are absent.
    """
    override = getattr(app.state, "connection_providers", None)
    if override is not None:
        return override
    found: dict[str, ConnectionProvider] = {}
    settings = app.state.settings
    if composio_configured(settings):
        cached = getattr(app.state, "composio_provider", None)
        if cached is None:
            cached = ComposioProvider(
                settings.composio_api_key.get_secret_value(),
                settings.composio_base_url,
                httpx.AsyncClient(trust_env=False, follow_redirects=False),
            )
            app.state.composio_provider = cached
        found["composio"] = cached
    custom = getattr(app.state, "custom_providers", None)
    if custom is None:
        custom = {
            kind: CustomProvider(kind, app.state.sessionmaker, settings=settings)
            for kind in ("http", "mcp")
        }
        app.state.custom_providers = custom
    found.update(custom)
    return found


def provider_for(app: Any, connection: Connection) -> ConnectionProvider | None:
    """The provider that runs this connection, or None when it isn't set up on this Zerolag."""
    return providers(app).get(connection.provider)


async def connection_for(db: AsyncSession, owner_id: str, app_slug: str) -> Connection | None:
    """The owner's connection for an app (never another owner's): an active one when there
    is one, else the most recent."""
    rows = list(
        (
            await db.scalars(
                select(Connection)
                .where(Connection.owner_id == owner_id, Connection.app == app_slug)
                .order_by(Connection.created_at.desc())
            )
        ).all()
    )
    for row in rows:
        if row.status == "active":
            return row
    return rows[0] if rows else None


def refusal_for(connection: Connection | None) -> str | None:
    """The plain sentence when the connection can't be used, else None."""
    if connection is None or connection.status == "pending":
        return NOT_CONNECTED
    if connection.status != "active":
        return NEEDS_RECONNECT
    return None
