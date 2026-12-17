"""Zerolag's public, versioned API (`/v1` on the API host), reached with a personal token
(`zlp_…`). Every route is a call declared through `core.call`; anything else is a 404."""

from zerolag.public_api import routes_meta  # noqa: F401  (registers its calls)
from zerolag.public_api.core import catch_all_router, on_invalid, router

__all__ = ["catch_all_router", "on_invalid", "router"]
