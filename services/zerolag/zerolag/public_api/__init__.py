"""Zerolag's public, versioned API (`/v1` on the API host), reached with a personal token
(`zlp_…`). Every route is a call declared through `core.call`; anything else is a 404."""

from zerolag.public_api import (  # noqa: F401  (register their calls)
    routes_activity,
    routes_admin,
    routes_agents,
    routes_approve,
    routes_build,
    routes_change,
    routes_deploy,
    routes_meta,
    routes_requests,
    routes_skills,
    routes_try,
    routes_use,
)
from zerolag.public_api.core import catch_all_router, on_invalid, router

__all__ = ["catch_all_router", "on_invalid", "router"]
