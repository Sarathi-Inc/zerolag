"""Authorisation and published agents (ADR 0012 §3, #138).

* **Roles per operation** (`ALLOWED`), one table for the whole gateway.
* **Publishing** an agent version refuses anything that isn't safe to run (#35):
  - strict validation against the deployment's connector catalog, where a warning
    is refused too;
  - every model priced by the rate card, and listed in the model catalog.

  Then, where the deployment builds packages, it builds and signs one (ADR 0010). The
  version is recorded, and never changes after.
* **A key's grants narrow the caller:** which agents, and which connector actions. A
  run's connector actions are the spec's grants and the caller's (#24): the gateway
  passes the caller's, and the engine intersects them with the spec's.
* **Connection bindings** (spec connector → connection) are set per agent by the
  tenant's administrators, checked to be the right connector and active, and are the
  only way a run gets a connection (#22).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from .identity import Identity, NotAuthorized

ALLOWED: dict[str, tuple[str, ...]] = {
    "publish": ("owner", "publisher"),
    "bind": ("owner", "admin"),
    "keys": ("owner", "admin"),
    "members": ("owner", "admin"),
    "webhooks": ("owner", "admin"),
    "read_agents": ("owner", "admin", "publisher", "operator", "member"),
    "run": ("owner", "admin", "publisher", "operator", "member"),
    "see_all_runs": ("owner", "admin", "operator"),
    "approve": ("owner", "operator"),
    "cancel": ("owner", "operator"),
}


def require(identity: Identity, operation: str, *, agent_id: str | None = None) -> None:
    """The caller may do this: a role the operation allows, and (for a key limited to
    some agents) this agent."""
    identity.require(*ALLOWED[operation])
    if agent_id is not None and identity.agents is not None and agent_id not in identity.agents:
        raise NotAuthorized(f"this credential can't use the agent '{agent_id}'")


class PublishRefused(Exception):
    def __init__(self, message: str, issues: list[dict[str, str]] | None = None) -> None:
        super().__init__(message)
        self.issues = issues or []


class AlreadyPublished(Exception):
    pass


class AgentNotFound(Exception):
    pass


class BindingRefused(Exception):
    pass


@dataclass(frozen=True)
class Published:
    agent_id: str
    version: str
    spec: dict[str, Any]
    spec_digest: str
    package: str | None
    published_by: str
    published_at: Any

    def public(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "version": self.version,
            "spec_digest": self.spec_digest,
            "package": self.package,
            "published_by": self.published_by,
            "published_at": self.published_at.isoformat() if self.published_at else None,
        }


def canonical(data: dict[str, Any]) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


class Registry:
    def __init__(
        self,
        db: Any,
        catalog: Any,
        *,
        rates: Any = None,  # agent_engine.rates.RateCard
        models: Any = None,  # agent_model_proxy.ModelCatalog
        builder: Any = None,  # async (tenant_id, spec) -> "host/repo@sha256:..." (signed)
    ) -> None:
        self.db, self.catalog, self.rates, self.models, self.builder = (
            db,
            catalog,
            rates,
            models,
            builder,
        )

    # --- publishing ---------------------------------------------------------------------

    async def publish(self, identity: Identity, spec_data: dict[str, Any]) -> Published:
        from agent_spec import parse_spec
        from agent_spec.validation import validate_data

        identity.require(*ALLOWED["publish"])  # before anything about the spec is said
        report = validate_data(spec_data, self.catalog)
        problems = [*report.errors, *report.warnings]
        if problems:
            raise PublishRefused(
                "the spec doesn't pass strict validation",
                [
                    {
                        "code": i.code,
                        "path": i.path,
                        "message": i.message,
                        "severity": str(i.severity),
                    }
                    for i in problems
                ],
            )
        spec = parse_spec(spec_data)
        require(identity, "publish", agent_id=spec.id)
        if self.rates is not None:
            unpriced = self.rates.unpriced(spec)
            if unpriced:
                raise PublishRefused(f"the rate card has no price for {', '.join(unpriced)}")
        if self.models is not None:
            missing = sorted(
                {
                    f"{p}/{m}"
                    for cfg in spec.models.values()
                    for p, m in [(cfg.provider, cfg.model_id)]
                    + [(f.provider, f.model_id) for f in cfg.fallbacks]
                    if self.models.get(p, m) is None
                }
            )
            if missing:
                raise PublishRefused(f"this deployment doesn't serve {', '.join(missing)}")
        async with self.db.tenant(identity.tenant_id) as conn:
            taken = await conn.fetchval(
                "SELECT 1 FROM agents WHERE tenant_id = app_tenant() AND agent_id = $1"
                " AND version = $2",
                spec.id,
                spec.version,
            )
        if taken:
            raise AlreadyPublished(f"{spec.id} {spec.version} is already published")
        digest = "sha256:" + hashlib.sha256(canonical(dict(spec_data))).hexdigest()
        package = (
            await self.builder(identity.tenant_id, dict(spec_data))
            if self.builder is not None
            else None
        )
        try:
            async with self.db.tenant(identity.tenant_id) as conn:
                row = await conn.fetchrow(
                    """INSERT INTO agents (tenant_id, agent_id, version, spec, spec_digest,
                           package, published_by)
                       VALUES (app_tenant(), $1, $2, $3::jsonb, $4, $5, $6) RETURNING *""",
                    spec.id,
                    spec.version,
                    json.dumps(spec_data),
                    digest,
                    package,
                    identity.principal_id,
                )
        except Exception as exc:  # a concurrent publish of the same version
            if "agents_pkey" in str(exc):
                raise AlreadyPublished(f"{spec.id} {spec.version} is already published") from None
            raise
        return _published(row)

    # --- reading ------------------------------------------------------------------------

    async def get(self, identity: Identity, agent_id: str, version: str | None = None) -> Published:
        require(identity, "read_agents", agent_id=agent_id)
        async with self.db.tenant(identity.tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT * FROM agents WHERE tenant_id = app_tenant() AND agent_id = $1
                     AND ($2::text IS NULL OR version = $2) AND status = 'published'
                   ORDER BY published_at DESC LIMIT 1""",
                agent_id,
                version,
            )
        if row is None:
            raise AgentNotFound(
                f"no published agent '{agent_id}'" + (f" {version}" if version else "")
            )
        return _published(row)

    async def version(self, tenant_id: str, agent_id: str, version: str) -> Published | None:
        """A version whatever its status: a run on a retired version stays readable."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT * FROM agents WHERE tenant_id = app_tenant() AND agent_id = $1
                     AND version = $2""",
                agent_id,
                version,
            )
        return _published(row) if row else None

    async def list(self, identity: Identity) -> list[dict[str, Any]]:
        require(identity, "read_agents")
        async with self.db.tenant(identity.tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT DISTINCT ON (agent_id) agent_id, version, spec_digest, package,
                          published_by, published_at, spec
                   FROM agents WHERE tenant_id = app_tenant() AND status = 'published'
                   ORDER BY agent_id, published_at DESC"""
            )
        agents = [_published(r) for r in rows]
        return [
            a.public() for a in agents if identity.agents is None or a.agent_id in identity.agents
        ]

    # --- bindings -----------------------------------------------------------------------

    async def set_bindings(
        self, identity: Identity, agent_id: str, bindings: dict[str, str]
    ) -> dict[str, str]:
        """Replace the agent's bindings. Each is a spec connector of its latest version,
        bound to an active connection of that connector, in the tenant."""
        require(identity, "bind", agent_id=agent_id)
        agent = await self.get(identity, agent_id)
        from agent_spec import parse_spec
        from agent_spec.catalog import PLATFORM_CONNECTOR

        connectors = {
            name: use.connector_id
            for name, use in parse_spec(agent.spec).connectors.items()
            if use.connector_id != PLATFORM_CONNECTOR
        }
        unknown = sorted(set(bindings) - set(connectors))
        if unknown:
            raise BindingRefused(f"{agent_id} has no connectors named {unknown}")
        async with self.db.tenant(identity.tenant_id) as conn:
            for name, connection_id in bindings.items():
                try:
                    row = await conn.fetchrow(
                        """SELECT connector_id, status FROM connections
                           WHERE tenant_id = app_tenant() AND id = $1::uuid""",
                        connection_id,
                    )
                except Exception:  # not a UUID
                    row = None
                if row is None:
                    raise BindingRefused(f"'{name}': no connection {connection_id}")
                if row["connector_id"] != connectors[name]:
                    raise BindingRefused(
                        f"'{name}' needs a {connectors[name]} connection, not {row['connector_id']}"
                    )
                if row["status"] != "active":
                    raise BindingRefused(f"'{name}': the connection is {row['status']}")
            await conn.execute(
                "DELETE FROM agent_bindings WHERE tenant_id = app_tenant() AND agent_id = $1",
                agent_id,
            )
            for name, connection_id in bindings.items():
                await conn.execute(
                    """INSERT INTO agent_bindings (tenant_id, agent_id, connector, connection_id,
                           set_by) VALUES (app_tenant(), $1, $2, $3::uuid, $4)""",
                    agent_id,
                    name,
                    connection_id,
                    identity.principal_id,
                )
        return dict(bindings)

    async def bindings(self, identity: Identity, agent_id: str) -> dict[str, str]:
        require(identity, "read_agents", agent_id=agent_id)
        async with self.db.tenant(identity.tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT connector, connection_id FROM agent_bindings
                   WHERE tenant_id = app_tenant() AND agent_id = $1""",
                agent_id,
            )
        return {r["connector"]: str(r["connection_id"]) for r in rows}


def _published(row: Any) -> Published:
    spec = row["spec"]
    return Published(
        agent_id=row["agent_id"],
        version=row["version"],
        spec=json.loads(spec) if isinstance(spec, str) else spec,
        spec_digest=row["spec_digest"],
        package=row["package"],
        published_by=row["published_by"],
        published_at=row["published_at"],
    )
