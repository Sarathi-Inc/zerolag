"""Who is calling (ADR 0012 §2, #137).

Every request carries one credential, `Authorization: Bearer <credential>`:

* **An OIDC access token** from the deployment's identity provider (Keycloak in the
  reference stack). The gateway checks its signature against the issuer's keys
  (cached), and its issuer, audience and expiry. The tenant is the token's
  organisation, mapped to a platform tenant by `tenant_identities`. The principal is
  the token's subject. Roles come from the configured claim, keeping only the
  platform's own.
* **An API key**, `abk_<prefix>_<secret>`, for services. Only a SHA-256 hash of the
  secret is stored, and it's checked inside the database. A key carries its grants:
  roles, and optionally which agents and connector actions. It acts as a principal only
  if it was created to; otherwise it's a service, never a user.

Nothing else decides identity: a tenant, principal, role or connection in a request's
body or query string is ignored.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

ROLES = ("owner", "admin", "publisher", "operator", "member")
# Any other role the identity provider assigns may name who can decide an approval: a
# spec's `approver_roles` (e.g. `finance_manager`).
_APPROVER_ROLE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_KEY = re.compile(r"^abk_(?P<prefix>[a-z0-9]{12})_(?P<secret>[A-Za-z0-9_-]{32,64})$")


class NotAuthenticated(Exception):
    """No usable credential. The message is safe to show the caller."""


class NotAuthorized(Exception):
    pass


@dataclass(frozen=True)
class Identity:
    tenant_id: str
    principal_id: str
    kind: str  # "user" | "service"
    roles: frozenset[str]
    credential: str  # "oidc", or the API key's ID
    agents: tuple[str, ...] | None = None  # None: every agent the roles allow
    connector_actions: tuple[str, ...] | None = None  # None: as the spec grants
    approver_roles: frozenset[str] = frozenset()  # business roles, for approvals

    def require(self, *roles: str) -> None:
        if not self.roles & set(roles):
            raise NotAuthorized(f"this needs one of these roles: {', '.join(roles)}")


class OidcVerifier:
    """Checks access tokens from one OIDC issuer."""

    def __init__(
        self,
        issuer: str,
        audience: str,
        *,
        jwks_url: str | None = None,
        organization_claim: str = "organization",
        roles_claim: str = "realm_access.roles",
        leeway: float = 30.0,
    ) -> None:
        self.issuer = issuer.rstrip("/")
        self.audience = audience
        self.jwks = jwt.PyJWKClient(
            jwks_url or f"{self.issuer}/protocol/openid-connect/certs",
            cache_keys=True,
            lifespan=300,
        )
        self.organization_claim = organization_claim
        self.roles_claim = roles_claim
        self.leeway = leeway

    def verify(self, token: str) -> dict[str, Any]:
        try:
            key = self.jwks.get_signing_key_from_jwt(token)
            return jwt.decode(
                token,
                key.key,
                algorithms=["RS256", "PS256", "ES256"],
                audience=self.audience,
                issuer=self.issuer,
                leeway=self.leeway,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except jwt.ExpiredSignatureError:
            raise NotAuthenticated("the token has expired") from None
        except (jwt.InvalidTokenError, jwt.PyJWKClientError):
            raise NotAuthenticated("the token isn't valid here") from None

    def organization(self, claims: dict[str, Any]) -> str:
        """The one organisation the token is for. Keycloak sends a list of aliases, or
        a map of alias to attributes; other providers a string."""
        value = claims.get(self.organization_claim)
        if isinstance(value, dict):
            value = list(value)
        if isinstance(value, str):
            value = [value]
        names = [v for v in value or [] if isinstance(v, str) and v]
        if len(names) != 1:
            raise NotAuthenticated("the token must name exactly one organisation")
        return names[0]

    def roles(self, claims: dict[str, Any]) -> frozenset[str]:
        value: Any = claims
        for part in self.roles_claim.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return frozenset(r for r in value or [] if r in ROLES)

    def approver_roles(self, claims: dict[str, Any]) -> frozenset[str]:
        """The token's other roles: the ones a spec's approvals may name."""
        value: Any = claims
        for part in self.roles_claim.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return frozenset(
            r
            for r in value or []
            if isinstance(r, str) and r not in ROLES and _APPROVER_ROLE.match(r)
        )


class Authenticator:
    def __init__(self, db: Any, verifier: OidcVerifier | None) -> None:
        self.db = db
        self.verifier = verifier

    async def authenticate(self, authorization: str | None) -> Identity:
        scheme, _, credential = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not credential:
            raise NotAuthenticated("send `Authorization: Bearer <token or API key>`")
        credential = credential.strip()
        if credential.startswith("abk_"):
            return await self._api_key(credential)
        if self.verifier is None:
            raise NotAuthenticated("this gateway takes API keys only")
        return await self._oidc(credential)

    async def _oidc(self, token: str) -> Identity:
        claims = self.verifier.verify(token)  # type: ignore[union-attr]
        organization = self.verifier.organization(claims)  # type: ignore[union-attr]
        async with self.db.pool.acquire() as conn:
            tenant = await conn.fetchval(
                "SELECT resolve_identity_tenant($1, $2)", claims["iss"], organization
            )
        if tenant is None:
            raise NotAuthenticated("your organisation isn't set up here")
        principal = str(claims["sub"])
        async with self.db.tenant(str(tenant)) as conn:
            await conn.execute(
                """INSERT INTO principals (tenant_id, kind, external_id, display_name)
                   VALUES (app_tenant(), 'user', $1, $2)
                   ON CONFLICT (tenant_id, kind, external_id) DO NOTHING""",
                principal,
                claims.get("preferred_username") or claims.get("email"),
            )
            if await _removed(conn, principal):
                raise NotAuthenticated("an administrator removed you from this tenant")
        return Identity(
            tenant_id=str(tenant),
            principal_id=principal,
            kind="user",
            roles=self.verifier.roles(claims),  # type: ignore[union-attr]
            credential="oidc",
            approver_roles=self.verifier.approver_roles(claims),  # type: ignore[union-attr]
        )

    async def _api_key(self, credential: str) -> Identity:
        match = _KEY.match(credential)
        if not match:
            raise NotAuthenticated("that isn't an API key")
        digest = hashlib.sha256(match["secret"].encode()).hexdigest()
        async with self.db.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM verify_api_key($1, $2)", match["prefix"], digest
            )
        if row is None:
            raise NotAuthenticated("that API key isn't valid, or was revoked or has expired")
        tenant = str(row["tenant_id"])
        async with self.db.tenant(tenant) as conn:
            if row["principal_id"] and await _removed(conn, row["principal_id"]):
                raise NotAuthenticated("this key acts as someone removed from the tenant")
            await conn.execute(
                """UPDATE api_keys SET last_used_at = now()
                   WHERE tenant_id = app_tenant() AND id = $1""",
                row["id"],
            )
        grants = json.loads(row["grants"]) if isinstance(row["grants"], str) else row["grants"]
        return Identity(
            tenant_id=tenant,
            principal_id=row["principal_id"] or f"key:{row['id']}",
            kind="user" if row["principal_id"] else "service",
            roles=frozenset(r for r in grants.get("roles", []) if r in ROLES),
            credential=str(row["id"]),
            agents=_tuple(grants.get("agents")),
            connector_actions=_tuple(grants.get("connector_actions")),
            approver_roles=frozenset(grants.get("approver_roles") or []),
        )


async def _removed(conn: Any, principal: str) -> bool:
    return bool(
        await conn.fetchval(
            """SELECT removed_at IS NOT NULL FROM principals
               WHERE tenant_id = app_tenant() AND kind = 'user' AND external_id = $1""",
            principal,
        )
    )


# --- members ----------------------------------------------------------------------------


async def list_members(db: Any, tenant_id: str) -> list[dict[str, Any]]:
    async with db.tenant(tenant_id) as conn:
        rows = await conn.fetch(
            """SELECT external_id, display_name, created_at, removed_at, removed_by
               FROM principals WHERE tenant_id = app_tenant() AND kind = 'user'
               ORDER BY created_at"""
        )
    return [
        {
            "principal_id": r["external_id"],
            "display_name": r["display_name"],
            "joined_at": r["created_at"].isoformat(),
            "removed_at": r["removed_at"].isoformat() if r["removed_at"] else None,
            "removed_by": r["removed_by"],
        }
        for r in rows
    ]


async def set_removed(db: Any, admin: Identity, principal: str, *, removed: bool) -> bool:
    """Remove a member from the tenant, or reinstate one. False: no such member."""
    if removed and principal == admin.principal_id:
        raise ValueError("you can't remove yourself")
    async with db.tenant(admin.tenant_id) as conn:
        done = await conn.execute(
            """UPDATE principals SET removed_at = CASE WHEN $2 THEN now() END,
                   removed_by = CASE WHEN $2 THEN $3 END
               WHERE tenant_id = app_tenant() AND kind = 'user' AND external_id = $1""",
            principal,
            removed,
            admin.principal_id,
        )
    return done.endswith(" 1")


def _tuple(value: Any) -> tuple[str, ...] | None:
    return None if value is None else tuple(str(v) for v in value)


# --- API keys ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NewKey:
    id: str
    key: str  # shown once, never stored
    prefix: str


async def create_key(
    db: Any,
    creator: Identity,
    *,
    name: str,
    roles: list[str],
    agents: list[str] | None = None,
    connector_actions: list[str] | None = None,
    act_as_creator: bool = False,
    expires_in: timedelta | None = None,
    approver_roles: list[str] | None = None,
) -> NewKey:
    """A key with at most its creator's roles. Its secret is returned once."""
    unknown = set(roles) - set(ROLES)
    if unknown:
        raise ValueError(f"unknown roles: {sorted(unknown)}")
    beyond = set(roles) - creator.roles
    if beyond:
        raise NotAuthorized(f"a key can't have roles its creator doesn't: {sorted(beyond)}")
    beyond = set(approver_roles or []) - creator.approver_roles
    if beyond:
        raise NotAuthorized(f"a key can't have roles its creator doesn't: {sorted(beyond)}")
    prefix = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(12))
    secret = secrets.token_urlsafe(32)
    grants = {
        "roles": sorted(roles),
        "agents": agents,
        "connector_actions": connector_actions,
        "approver_roles": sorted(approver_roles or []),
    }
    expires = datetime.now(UTC) + expires_in if expires_in else None
    async with db.tenant(creator.tenant_id) as conn:
        key_id = await conn.fetchval(
            """INSERT INTO api_keys (tenant_id, prefix, secret_sha256, name, grants,
                   principal_id, created_by, expires_at)
               VALUES (app_tenant(), $1, $2, $3, $4::jsonb, $5, $6, $7) RETURNING id""",
            prefix,
            hashlib.sha256(secret.encode()).hexdigest(),
            name,
            json.dumps(grants),
            creator.principal_id if act_as_creator else None,
            creator.principal_id,
            expires,
        )
    return NewKey(str(key_id), f"abk_{prefix}_{secret}", prefix)


async def list_keys(db: Any, tenant_id: str) -> list[dict[str, Any]]:
    async with db.tenant(tenant_id) as conn:
        rows = await conn.fetch(
            """SELECT id, prefix, name, grants, principal_id, created_by, created_at,
                      expires_at, revoked_at, last_used_at
               FROM api_keys WHERE tenant_id = app_tenant() ORDER BY created_at"""
        )
    return [
        {
            **{k: (str(v) if k == "id" else v) for k, v in dict(r).items()},
            "grants": json.loads(r["grants"]) if isinstance(r["grants"], str) else r["grants"],
        }
        for r in rows
    ]


async def revoke_key(db: Any, tenant_id: str, key_id: str) -> bool:
    async with db.tenant(tenant_id) as conn:
        done = await conn.execute(
            """UPDATE api_keys SET revoked_at = now()
               WHERE tenant_id = app_tenant() AND id = $1::uuid AND revoked_at IS NULL""",
            key_id,
        )
    return done.endswith("1")
