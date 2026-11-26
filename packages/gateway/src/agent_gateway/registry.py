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
import logging
import secrets
from dataclasses import dataclass
from typing import Any

from .identity import Identity, NotAuthorized

log = logging.getLogger("agent_gateway.registry")

ALLOWED: dict[str, tuple[str, ...]] = {
    "publish": ("owner", "publisher"),
    "unpublish": ("owner", "admin", "publisher"),  # #276: take it offline
    "bind": ("owner", "admin"),
    "keys": ("owner", "admin"),
    "members": ("owner", "admin"),
    "webhooks": ("owner", "admin"),
    "knowledge": ("owner", "admin"),  # manage knowledge sources (#219)
    "memory_summary": ("owner", "admin"),  # counts only, never content (#219)
    "conversation_summary": ("owner", "admin"),  # counts only, never content (ADR 0020)
    "read_agents": ("owner", "admin", "publisher", "operator", "member"),
    "run": ("owner", "admin", "publisher", "operator", "member"),
    "see_all_runs": ("owner", "admin", "operator"),
    "approve": ("owner", "operator"),
    "cancel": ("owner", "operator"),
    "triggers": ("owner", "admin", "operator"),  # turn an agent's triggers on (ADR 0018)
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


class ReleaseRefused(Exception):
    pass


def _major(version: str) -> str:
    return version.split(".", 1)[0]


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


def unreviewed_skills(spec: Any) -> list[dict[str, Any]]:
    """Each skill a spec says shaped it that isn't in the platform's reviewed set by ID,
    version and hash (technical guide §6, §7; #174). A spec that names none (written by
    hand) has nothing to check. Checked when a version is published, not when it runs:
    updating a skill doesn't stop the agents already published with an earlier one."""
    if not spec.skills_used:
        return []
    from agent_worker.builder.skills import reviewed

    known = {(s.id, s.version, s.content_hash) for s in reviewed().values()}
    return [
        {
            "code": "skill_not_reviewed",
            "path": f"skills_used[{i}]",
            "message": f"skill {use.id} {use.version} ({use.content_hash}) isn't in the "
            "reviewed set: rebuild the draft, or have the skill reviewed",
            "severity": "error",
        }
        for i, use in enumerate(spec.skills_used)
        if (use.id, use.version, use.content_hash) not in known
    ]


def canonical(data: dict[str, Any]) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


class PackageBuildFailed(Exception):
    """The version's package couldn't be built, pushed or signed (#235): nothing was
    published, and publishing it again tries again."""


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
        unreviewed = unreviewed_skills(spec)
        if unreviewed:
            raise PublishRefused("the spec names skills that aren't reviewed", unreviewed)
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
        digest = "sha256:" + hashlib.sha256(canonical(dict(spec_data))).hexdigest()
        async with self.db.tenant(identity.tenant_id) as conn:
            taken = await conn.fetchrow(
                "SELECT status, spec_digest FROM agents WHERE tenant_id = app_tenant()"
                " AND agent_id = $1 AND version = $2",
                spec.id,
                spec.version,
            )
            if taken is not None and taken["status"] == "retired":
                # Unpublished (#276): the same spec brings that version back as it was;
                # a changed one is a new version, since a version never changes.
                if taken["spec_digest"] != digest:
                    raise AlreadyPublished(
                        f"{spec.id} {spec.version} was published with another spec: "
                        "publish a new version"
                    )
                row = await conn.fetchrow(
                    """UPDATE agents SET status = 'published', published_by = $3,
                           published_at = now()
                       WHERE tenant_id = app_tenant() AND agent_id = $1 AND version = $2
                       RETURNING *""",
                    spec.id,
                    spec.version,
                    identity.principal_id,
                )
                return _published(row)
        if taken:
            raise AlreadyPublished(f"{spec.id} {spec.version} is already published")
        package = None
        if self.builder is not None:
            try:
                package = await self.builder(identity.tenant_id, dict(spec_data))
            except Exception as exc:  # nothing is recorded: publishing again retries it
                log.exception("building %s %s's package failed", spec.id, spec.version)
                raise PackageBuildFailed(
                    f"{spec.id} {spec.version}'s package couldn't be built and signed"
                ) from exc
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

    async def unpublish(self, identity: Identity, agent_id: str) -> list[str]:
        """Take the agent offline (#276): every version retired, so nothing new starts on
        it, through any channel; and its release pin cleared. Its versions, runs and files
        stay, for audit, until retention. The versions it retired, newest first."""
        require(identity, "unpublish", agent_id=agent_id)
        async with self.db.tenant(identity.tenant_id) as conn:
            rows = await conn.fetch(
                """UPDATE agents SET status = 'retired'
                   WHERE tenant_id = app_tenant() AND agent_id = $1 AND status = 'published'
                   RETURNING version, published_at""",
                agent_id,
            )
            if not rows:
                raise AgentNotFound(f"no published agent '{agent_id}'")
            await conn.execute(
                "DELETE FROM agent_releases WHERE tenant_id = app_tenant() AND agent_id = $1",
                agent_id,
            )
        return [r["version"] for r in sorted(rows, key=lambda r: r["published_at"], reverse=True)]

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

    async def runnable(self, identity: Identity) -> list[Published]:
        """Each agent this caller may run, as a new run gets it: its stable release, or
        without one its latest published version. In agent-ID order (MCP discovery,
        ADR 0015 §3). A canary isn't described: the stable version is the agent's face."""
        require(identity, "read_agents")
        require(identity, "run")
        async with self.db.tenant(identity.tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT DISTINCT ON (a.agent_id) a.*
                   FROM agents a
                   LEFT JOIN agent_releases r
                     ON r.tenant_id = a.tenant_id AND r.agent_id = a.agent_id
                   WHERE a.tenant_id = app_tenant() AND a.status = 'published'
                     AND (r.stable_version IS NULL OR a.version = r.stable_version)
                   ORDER BY a.agent_id, a.published_at DESC"""
            )
        return [
            _published(r)
            for r in rows
            if identity.agents is None or r["agent_id"] in identity.agents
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
                           WHERE tenant_id = app_tenant() AND id = $1::uuid
                             -- shared, or the binder's own: never another person's (#216)
                             AND (owner_principal_id IS NULL OR owner_principal_id = $2)""",
                        connection_id,
                        identity.principal_id,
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

    # --- releases: canaries and rollbacks (#37) ------------------------------------------

    async def release(self, identity: Identity, agent_id: str) -> dict[str, Any]:
        """Which versions new runs get. Without a release: the latest published one."""
        require(identity, "read_agents", agent_id=agent_id)
        async with self.db.tenant(identity.tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT stable_version, canary_version, canary_percent, updated_by, updated_at
                   FROM agent_releases WHERE tenant_id = app_tenant() AND agent_id = $1""",
                agent_id,
            )
        if row is None:
            latest = await self.get(identity, agent_id)
            return {
                "agent_id": agent_id,
                "stable_version": latest.version,
                "canary_version": None,
                "canary_percent": 0,
                "pinned": False,
            }
        return {
            "agent_id": agent_id,
            "stable_version": row["stable_version"],
            "canary_version": row["canary_version"],
            "canary_percent": row["canary_percent"],
            "updated_by": row["updated_by"],
            "updated_at": row["updated_at"].isoformat(),
            "pinned": True,
        }

    async def set_release(
        self,
        identity: Identity,
        agent_id: str,
        *,
        stable_version: str,
        canary_version: str | None = None,
        canary_percent: int = 0,
    ) -> dict[str, Any]:
        """Pin the stable version, and optionally send a share of new runs to a canary.
        Both must be published, and the canary must keep the stable version's contract:
        the same major version (a breaking change is asked for by version, #37)."""
        require(identity, "publish", agent_id=agent_id)
        stable = await self.get(identity, agent_id, stable_version)
        if canary_version is None:
            if canary_percent:
                raise ReleaseRefused("a canary share needs a canary version")
        else:
            if canary_version == stable_version:
                raise ReleaseRefused("the canary must be another version than the stable one")
            if not 1 <= canary_percent <= 100:
                raise ReleaseRefused("canary_percent must be between 1 and 100")
            canary = await self.get(identity, agent_id, canary_version)
            if _major(canary.version) != _major(stable.version):
                raise ReleaseRefused(
                    f"{canary.version} changes the contract of {stable.version} (another major "
                    "version): callers ask for it by version, it isn't canaried"
                )
        async with self.db.tenant(identity.tenant_id) as conn:
            await conn.execute(
                """INSERT INTO agent_releases (tenant_id, agent_id, stable_version, canary_version,
                       canary_percent, updated_by)
                   VALUES (app_tenant(), $1, $2, $3, $4, $5)
                   ON CONFLICT (tenant_id, agent_id) DO UPDATE SET stable_version = $2,
                       canary_version = $3, canary_percent = $4, updated_by = $5,
                       updated_at = now()""",
                agent_id,
                stable_version,
                canary_version,
                canary_percent if canary_version else 0,
                identity.principal_id,
            )
        return await self.release(identity, agent_id)

    async def promote(self, identity: Identity, agent_id: str) -> dict[str, Any]:
        """The canary becomes the stable version, for every new run."""
        current = await self.release(identity, agent_id)
        if not current["canary_version"]:
            raise ReleaseRefused(f"{agent_id} has no canary to promote")
        return await self.set_release(identity, agent_id, stable_version=current["canary_version"])

    async def rollback(self, identity: Identity, agent_id: str) -> dict[str, Any]:
        """New runs all get the stable version again. Runs already on the canary finish
        on it: a run is pinned to its version, and rolling back undoes no side effect."""
        current = await self.release(identity, agent_id)
        if not current["canary_version"]:
            raise ReleaseRefused(f"{agent_id} has no canary to roll back")
        return await self.set_release(identity, agent_id, stable_version=current["stable_version"])

    async def choose(
        self,
        identity: Identity,
        agent_id: str,
        *,
        version: str | None = None,
        idempotency_key: str | None = None,
    ) -> str | None:
        """The version a new run gets. Asked for by name: that one. Otherwise the release
        decides; the same caller's same idempotency key always gets the same version, so
        a retry joins its run instead of starting another on the other version."""
        if version is not None:
            return version
        async with self.db.tenant(identity.tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT stable_version, canary_version, canary_percent FROM agent_releases
                   WHERE tenant_id = app_tenant() AND agent_id = $1""",
                agent_id,
            )
        if row is None:
            return None  # the latest published version
        if not row["canary_version"]:
            return row["stable_version"]
        if idempotency_key:
            seed = f"{identity.principal_id}:{agent_id}:{idempotency_key}".encode()
            bucket = int(hashlib.sha256(seed).hexdigest()[:8], 16) % 100
        else:
            bucket = secrets.randbelow(100)
        return row["canary_version"] if bucket < row["canary_percent"] else row["stable_version"]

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
