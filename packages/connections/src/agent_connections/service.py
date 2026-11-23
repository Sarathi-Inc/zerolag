# ruff: noqa: S608 - queries interpolate only the constant _COLUMNS list
"""Connections: who may use which provider account, with secrets kept in OpenBao (ADR 0009 §5).

A connection belongs to a tenant and is either:

* **personal**: owned by one principal, usable only by them; or
* **shared**: owned by the tenant, usable by every principal in it, or only by
  the principals in `shared_with`.

PostgreSQL holds what's safe to show (owner, scopes, status, health). The
credential itself (OAuth tokens, an API key, the PKCE verifier while an
authorisation is pending) lives only in the secret store, at
`<tenant>/<connection>`.

**Using a connection** (`credential`) checks, in the tenant's transaction, that
it exists, is the expected connector, is active, and that the principal may use
it. An OAuth token close to expiry is refreshed **single-flight**: under a row
lock, so two workers can't both spend a rotating refresh token. After taking
the lock the connection's status and the principal's permission are checked
*again*, so a connection revoked or unshared while a run waited isn't renewed
(acceptance #26). A refresh the provider refuses marks the connection
`needs_reauth`; one that fails on the provider's side leaves it active and
reports the failure as retryable.

Errors never reveal whether another principal's connection exists: an unusable
connection looks missing.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from agent_spec.catalog import AuthType, Catalog, CatalogEntry
from platform_db import Database

from .oauth import (
    OAuthApps,
    OAuthClient,
    OAuthError,
    OAuthUnauthorized,
    SecretOAuthApps,
    Tokens,
    authorization_url,
    new_state,
    new_verifier,
    state_hash,
)
from .secrets import SecretStore, secret_path

STATUSES = ("pending", "active", "needs_reauth", "revoked", "error")
DELETED_PRINCIPAL = "deleted-principal"

_COLUMNS = (
    "id, tenant_id, connector_id, auth_type, display_name, owner_principal_id, shared_with, "
    "created_by, scopes, status, status_reason, health, access_expires_at, created_at, "
    "updated_at, last_refreshed_at, last_used_at, revoked_at"
)


class ConnectionServiceError(Exception):
    """Base class for connection errors."""


class ConnectionNotFound(ConnectionServiceError):
    """No such connection that this principal may use (it may exist for someone else)."""


class ConnectionNotUsable(ConnectionServiceError):
    """The connection exists for this principal but can't be used now."""

    def __init__(self, status: str, message: str) -> None:
        self.status = status
        super().__init__(message)


class NeedsReauth(ConnectionNotUsable):
    """The provider refused the connection's grant: the user must authorise it again."""

    def __init__(self, message: str = "the connection must be authorised again") -> None:
        super().__init__("needs_reauth", message)


class RefreshUnavailable(ConnectionServiceError):
    """The provider couldn't renew the token just now. Retrying later may work."""


class AuthorizationInvalid(ConnectionServiceError):
    """An OAuth callback doesn't match a pending authorisation of this principal."""


class NotPermitted(ConnectionServiceError):
    """The principal can use the connection but not manage it."""


class InvalidConnection(ConnectionServiceError, ValueError):
    """The request doesn't fit the connector (auth type, scopes, credential shape)."""


@dataclass(frozen=True)
class Connection:
    id: str
    tenant_id: str
    connector_id: str
    auth_type: str
    display_name: str
    owner_principal_id: str | None
    shared_with: tuple[str, ...] | None
    created_by: str
    scopes: tuple[str, ...]
    status: str
    status_reason: str | None
    health: str
    access_expires_at: datetime | None
    created_at: datetime
    updated_at: datetime
    last_refreshed_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None

    @property
    def shared(self) -> bool:
        return self.owner_principal_id is None

    def usable_by(self, principal_id: str) -> bool:
        if self.owner_principal_id is not None:
            return self.owner_principal_id == principal_id
        return self.shared_with is None or principal_id in self.shared_with

    def visible_to(self, principal_id: str, *, admin: bool = False) -> bool:
        """Who may see it: those who may use it, and admins for every shared one."""
        return self.usable_by(principal_id) or (admin and self.shared)

    def manageable_by(self, principal_id: str, *, admin: bool = False) -> bool:
        """A personal connection: only its owner. A shared one: whoever set it up, or a
        tenant admin. Admins can't manage another person's own connection."""
        if self.owner_principal_id is not None:
            return self.owner_principal_id == principal_id
        return admin or self.created_by == principal_id


@dataclass(frozen=True)
class Credential:
    """What a connector call needs, for that call only. Its secret is never printed."""

    connection_id: str
    connector_id: str
    auth_type: str
    scopes: tuple[str, ...]
    secret: dict[str, Any] = field(repr=False)
    expires_at: float | None = None


def _connection(row: Any) -> Connection:
    data = dict(row)
    data["id"], data["tenant_id"] = str(data["id"]), str(data["tenant_id"])
    data["scopes"] = tuple(data["scopes"] or ())
    data["shared_with"] = None if data["shared_with"] is None else tuple(data["shared_with"])
    return Connection(**data)


def _ts(seconds: float | None) -> datetime | None:
    return None if seconds is None else datetime.fromtimestamp(seconds, UTC)


class ConnectionService:
    def __init__(
        self,
        db: Database,
        secrets: SecretStore,
        catalog: Catalog,
        *,
        apps: OAuthApps | None = None,
        oauth: OAuthClient | None = None,
        clock: Any = time.time,
        refresh_skew_seconds: float = 60.0,
        authorization_ttl_seconds: float = 600.0,
    ) -> None:
        self.db = db
        self.secrets = secrets
        self.catalog = catalog
        self.apps = apps if apps is not None else SecretOAuthApps(secrets)
        self.oauth = oauth if oauth is not None else OAuthClient(clock=clock)
        self.clock = clock
        self.refresh_skew = refresh_skew_seconds
        self.authorization_ttl = authorization_ttl_seconds

    # --- creating ------------------------------------------------------------------------------

    async def create_with_secret(
        self,
        tenant_id: str,
        principal_id: str,
        *,
        connector_id: str,
        display_name: str,
        credential: dict[str, str],
        shared: bool = False,
        shared_with: Sequence[str] | None = None,
        scopes: Sequence[str] = (),
    ) -> Connection:
        """A connection with an API key or basic credentials, active at once."""
        entry = self._entry(connector_id)
        if entry.auth not in (AuthType.API_KEY, AuthType.BASIC):
            raise InvalidConnection(f"'{connector_id}' uses {entry.auth.value}, not a secret")
        secret = _secret_of(entry.auth, credential)
        scopes = self._scopes(entry, scopes, default=())
        async with self.db.tenant(tenant_id) as conn:
            row = await self._insert(
                conn,
                entry,
                principal_id,
                display_name,
                shared,
                shared_with,
                scopes,
                status="active",
            )
            # Inside the transaction: if the secret can't be written, no row is left.
            await self.secrets.write(self._path(tenant_id, row["id"]), secret)
        return _connection(row)

    async def begin_oauth(
        self,
        tenant_id: str,
        principal_id: str,
        *,
        connector_id: str,
        display_name: str,
        redirect_uri: str,
        scopes: Sequence[str] | None = None,
        shared: bool = False,
        shared_with: Sequence[str] | None = None,
    ) -> tuple[Connection, str]:
        """Start an OAuth authorisation. Returns the pending connection and the URL to visit."""
        entry = self._oauth_entry(connector_id)
        granted = self._scopes(entry, scopes, default=entry.scopes)
        app = await self.apps.get(connector_id)
        state, verifier = new_state(), new_verifier()
        async with self.db.tenant(tenant_id) as conn:
            row = await self._insert(
                conn,
                entry,
                principal_id,
                display_name,
                shared,
                shared_with,
                granted,
                status="pending",
                state=state,
                expires=self.clock() + self.authorization_ttl,
            )
            await self.secrets.write(
                self._path(tenant_id, row["id"]),
                {"pending": {"verifier": verifier, "redirect_uri": redirect_uri}},
            )
        url = authorization_url(
            entry.oauth2,  # type: ignore[arg-type]
            app,
            redirect_uri=redirect_uri,
            scopes=granted,
            state=state,
            verifier=verifier,
        )
        return _connection(row), url

    async def reauthorize(
        self,
        tenant_id: str,
        principal_id: str,
        connection_id: str,
        *,
        redirect_uri: str,
        admin: bool = False,
    ) -> tuple[Connection, str]:
        """Authorise an existing OAuth connection again (after `needs_reauth`)."""
        state, verifier = new_state(), new_verifier()
        async with self.db.tenant(tenant_id) as conn:
            current = await self._locked(conn, connection_id)
            if current is None or not current.visible_to(principal_id, admin=admin):
                raise ConnectionNotFound(f"no connection {connection_id}")
            if not current.manageable_by(principal_id, admin=admin):
                raise NotPermitted("only the connection's owner can authorise it again")
            if current.auth_type != AuthType.OAUTH2.value or current.status == "revoked":
                raise ConnectionNotUsable(current.status, "this connection can't be reauthorised")
            entry = self._oauth_entry(current.connector_id)
            app = await self.apps.get(current.connector_id)
            secret = await self.secrets.read(self._path(tenant_id, connection_id)) or {}
            secret["pending"] = {"verifier": verifier, "redirect_uri": redirect_uri}
            await self.secrets.write(self._path(tenant_id, connection_id), secret)
            row = await conn.fetchrow(
                f"UPDATE connections SET auth_state_hash = $2, auth_expires_at = $3, "
                f"updated_at = now() WHERE id = $1 RETURNING {_COLUMNS}",
                _uuid(connection_id),
                state_hash(state),
                _ts(self.clock() + self.authorization_ttl),
            )
        url = authorization_url(
            entry.oauth2,  # type: ignore[arg-type]
            app,
            redirect_uri=redirect_uri,
            scopes=current.scopes,
            state=state,
            verifier=verifier,
        )
        return _connection(row), url

    async def complete_oauth(
        self, tenant_id: str, principal_id: str, *, state: str, code: str
    ) -> Connection:
        """Finish an authorisation from the provider's callback.

        Only the principal who started it can finish it, before it expires, once.
        """
        failure: AuthorizationInvalid | None = None
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"SELECT {_COLUMNS}, auth_expires_at AS deadline FROM connections "
                "WHERE auth_state_hash = $1 FOR UPDATE",
                state_hash(state),
            )
            if row is None or row["created_by"] != principal_id:
                raise AuthorizationInvalid("no pending authorisation matches this callback")
            current = _connection({k: v for k, v in row.items() if k != "deadline"})
            path = self._path(tenant_id, current.id)
            secret = await self.secrets.read(path) or {}
            pending = secret.pop("pending", None)
            if row["deadline"].timestamp() < self.clock() or pending is None:
                failure = AuthorizationInvalid("the authorisation expired; start again")
            else:
                entry = self._oauth_entry(current.connector_id)
                app = await self.apps.get(current.connector_id)
                try:
                    tokens = await self.oauth.exchange_code(
                        entry.oauth2,  # type: ignore[arg-type]
                        app,
                        code=code,
                        redirect_uri=pending["redirect_uri"],
                        verifier=pending["verifier"],
                    )
                except OAuthError as exc:
                    failure = AuthorizationInvalid(f"the provider refused the authorisation: {exc}")
            if failure is not None:
                # Recorded (and the pending state cleared) before reporting the failure.
                await self.secrets.write(path, secret)
                await conn.execute(
                    "UPDATE connections SET auth_state_hash = NULL, auth_expires_at = NULL, "
                    "status = CASE WHEN status = 'pending' THEN 'error' ELSE status END, "
                    "status_reason = $2, updated_at = now() WHERE id = $1",
                    current.id,
                    str(failure)[:500],
                )
            else:
                await self.secrets.write(path, _token_secret(tokens))
                row = await conn.fetchrow(
                    f"UPDATE connections SET status = 'active', status_reason = NULL, "
                    f"health = 'healthy', scopes = $2, access_expires_at = $3, "
                    f"auth_state_hash = NULL, auth_expires_at = NULL, last_refreshed_at = now(), "
                    f"updated_at = now() WHERE id = $1 RETURNING {_COLUMNS}",
                    current.id,
                    list(tokens.scopes) if tokens.scopes is not None else list(current.scopes),
                    _ts(tokens.expires_at),
                )
        if failure is not None:
            raise failure
        return _connection(row)

    # --- using -----------------------------------------------------------------------------------

    async def credential(
        self, tenant_id: str, connection_id: str, *, principal_id: str, connector_id: str
    ) -> Credential:
        """The credential for one connector call, refreshed if it's about to expire."""
        async with self.db.tenant(tenant_id) as conn:
            current = self._check(
                await self._get(conn, connection_id), principal_id, connector_id, connection_id
            )
            if not self._expiring(current):
                credential = await self._credential(current)
                await self._touch(conn, connection_id)
                return credential
        return await self._refresh(tenant_id, connection_id, principal_id, connector_id)

    async def _refresh(
        self, tenant_id: str, connection_id: str, principal_id: str, connector_id: str
    ) -> Credential:
        failure: ConnectionServiceError | None = None
        async with self.db.tenant(tenant_id) as conn:
            # Single-flight: one refresh per connection at a time, across workers.
            current = await self._locked(conn, connection_id)
            # Rechecked under the lock: it may have been revoked, unshared or
            # marked needs_reauth while we waited (acceptance #26).
            current = self._check(current, principal_id, connector_id, connection_id)
            if not self._expiring(current):  # another worker renewed it while we waited
                credential = await self._credential(current)
                await self._touch(conn, connection_id)
                return credential
            path = self._path(tenant_id, connection_id)
            secret = await self.secrets.read(path) or {}
            refresh_token = secret.get("refresh_token")
            entry = self._oauth_entry(current.connector_id)
            if not refresh_token:
                failure = NeedsReauth("the token expired and the provider gave no refresh token")
            else:
                try:
                    app = await self.apps.get(current.connector_id)
                    tokens = await self.oauth.refresh(
                        entry.oauth2,  # type: ignore[arg-type]
                        app,
                        refresh_token,
                    )
                except OAuthUnauthorized as exc:
                    failure = NeedsReauth(f"the provider refused to renew the token: {exc}")
                except OAuthError as exc:
                    failure = RefreshUnavailable(f"couldn't renew the token: {exc}")
            if isinstance(failure, NeedsReauth):
                await self._set_status(conn, connection_id, "needs_reauth", str(failure))
            elif failure is not None:
                await conn.execute(
                    "UPDATE connections SET health = 'failing', updated_at = now() WHERE id = $1",
                    connection_id,
                )
            else:
                # The new tokens are stored before the row commits. If the commit
                # fails, the next call refreshes again with the stored token.
                secret.update(_token_secret(tokens))
                await self.secrets.write(path, secret)
                row = await conn.fetchrow(
                    f"UPDATE connections SET access_expires_at = $2, last_refreshed_at = now(), "
                    f"last_used_at = now(), health = 'healthy', updated_at = now() "
                    f"WHERE id = $1 RETURNING {_COLUMNS}",
                    _uuid(connection_id),
                    _ts(tokens.expires_at),
                )
                return await self._credential(_connection(row), secret)
        raise failure  # type: ignore[misc]

    async def mark_needs_reauth(self, tenant_id: str, connection_id: str, reason: str) -> None:
        """A provider rejected the credential on a call (401): ask the user to authorise again."""
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                "UPDATE connections SET status = 'needs_reauth', status_reason = $2, "
                "health = 'failing', updated_at = now() WHERE id = $1 AND status = 'active'",
                _uuid(connection_id),
                reason[:500],
            )

    # --- reading -----------------------------------------------------------------------------

    async def get(
        self, tenant_id: str, principal_id: str, connection_id: str, *, admin: bool = False
    ) -> Connection:
        """`admin` also shows shared connections the principal isn't among the users of,
        to manage them; using one still needs `usable_by`."""
        async with self.db.tenant(tenant_id) as conn:
            current = await self._get(conn, connection_id)
        if current is None or not current.visible_to(principal_id, admin=admin):
            raise ConnectionNotFound(f"no connection {connection_id}")
        return current

    async def list_usable(
        self,
        tenant_id: str,
        principal_id: str,
        connector_id: str | None = None,
        *,
        admin: bool = False,
    ) -> list[Connection]:
        """Connections the principal may use (revoked ones left out); with `admin`, every
        shared one too. Never another person's own connection."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                f"SELECT {_COLUMNS} FROM connections WHERE status <> 'revoked' "
                "AND ($1::text IS NULL OR connector_id = $1) "
                "AND (owner_principal_id = $2 OR (owner_principal_id IS NULL "
                "AND ($3 OR shared_with IS NULL OR $2 = ANY (shared_with)))) ORDER BY created_at",
                connector_id,
                principal_id,
                admin,
            )
        return [_connection(r) for r in rows]

    # --- ending ------------------------------------------------------------------------------

    async def revoke(
        self, tenant_id: str, principal_id: str, connection_id: str, *, admin: bool = False
    ) -> Connection:
        """Revoke at the provider where it supports it, delete the secret, keep the record."""
        async with self.db.tenant(tenant_id) as conn:
            current = await self._locked(conn, connection_id)
            if current is None or not current.visible_to(principal_id, admin=admin):
                raise ConnectionNotFound(f"no connection {connection_id}")
            if current.status == "revoked":
                return current
            if not current.manageable_by(principal_id, admin=admin):
                raise NotPermitted("only the connection's owner can revoke it")
            reason = await self._end(tenant_id, current)
            row = await conn.fetchrow(
                f"UPDATE connections SET status = 'revoked', status_reason = $2, "
                f"revoked_at = now(), access_expires_at = NULL, auth_state_hash = NULL, "
                f"auth_expires_at = NULL, updated_at = now() WHERE id = $1 RETURNING {_COLUMNS}",
                _uuid(connection_id),
                reason,
            )
        return _connection(row)

    async def forget_principal(self, tenant_id: str, principal_id: str) -> dict[str, int]:
        """User deletion (#82): their own connections go, and their place in sharing lists."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                f"SELECT {_COLUMNS} FROM connections WHERE owner_principal_id = $1 FOR UPDATE",
                principal_id,
            )
            for row in rows:
                await self._end(tenant_id, _connection(row))
            deleted = await conn.fetchval(
                "WITH d AS (DELETE FROM connections WHERE owner_principal_id = $1 RETURNING 1) "
                "SELECT count(*) FROM d",
                principal_id,
            )
            unshared = await conn.fetchval(
                "WITH u AS (UPDATE connections SET shared_with = array_remove(shared_with, $1), "
                "updated_at = now() WHERE $1 = ANY (shared_with) RETURNING 1) "
                "SELECT count(*) FROM u",
                principal_id,
            )
            # Shared connections they set up stay with the tenant, without their ID.
            await conn.execute(
                "UPDATE connections SET created_by = $2 WHERE created_by = $1",
                principal_id,
                DELETED_PRINCIPAL,
            )
        return {"deleted": deleted, "unshared": unshared}

    async def delete_tenant_secrets(self, tenant_id: str) -> int:
        """Tenant deletion (#82): revoke what the provider can revoke, then delete every secret.

        Runs while the tenant is `deleting`, before its rows go. Secrets are found by
        listing the tenant's path, so one left behind by a failed write goes too.
        """
        async with self.db.tenant(tenant_id, deleting=True) as conn:
            rows = await conn.fetch(f"SELECT {_COLUMNS} FROM connections WHERE status <> 'revoked'")
        for row in rows:
            await self._revoke_at_provider(tenant_id, _connection(row))
        paths = await self.secrets.list(secret_path(tenant_id))
        for path in paths:
            await self.secrets.delete(path)
        return len(paths)

    async def remaining_secrets(self, tenant_id: str) -> list[str]:
        return await self.secrets.list(secret_path(tenant_id))

    # --- internals -----------------------------------------------------------------------------

    def _path(self, tenant_id: str, connection_id: Any) -> str:
        return secret_path(str(tenant_id), str(connection_id))

    def _entry(self, connector_id: str) -> CatalogEntry:
        entry = self.catalog.latest(connector_id)
        if entry is None:
            raise InvalidConnection(f"'{connector_id}' is not in the connector catalog")
        return entry

    def _oauth_entry(self, connector_id: str) -> CatalogEntry:
        entry = self._entry(connector_id)
        if entry.auth is not AuthType.OAUTH2 or entry.oauth2 is None:
            raise InvalidConnection(f"'{connector_id}' has no OAuth2 settings in the catalog")
        return entry

    @staticmethod
    def _scopes(
        entry: CatalogEntry, scopes: Sequence[str] | None, *, default: Sequence[str]
    ) -> tuple[str, ...]:
        chosen = tuple(dict.fromkeys(default if scopes is None else scopes))
        unknown = [s for s in chosen if s not in entry.scopes]
        if unknown:
            raise InvalidConnection(f"'{entry.connector_id}' has no scopes {unknown}")
        return chosen

    async def _insert(
        self,
        conn: Any,
        entry: CatalogEntry,
        principal_id: str,
        display_name: str,
        shared: bool,
        shared_with: Sequence[str] | None,
        scopes: Sequence[str],
        *,
        status: str,
        state: str | None = None,
        expires: float | None = None,
    ) -> Any:
        if shared_with is not None and not shared:
            raise InvalidConnection("only shared connections have a sharing list")
        return await conn.fetchrow(
            f"INSERT INTO connections (tenant_id, connector_id, auth_type, display_name, "
            f"owner_principal_id, shared_with, created_by, scopes, status, auth_state_hash, "
            f"auth_expires_at) VALUES (app_tenant(), $1, $2, $3, $4, $5, $6, $7, $8, $9, $10) "
            f"RETURNING {_COLUMNS}",
            entry.connector_id,
            entry.auth.value,
            display_name,
            None if shared else principal_id,
            None if shared_with is None else sorted(set(shared_with)),
            principal_id,
            list(scopes),
            status,
            None if state is None else state_hash(state),
            _ts(expires),
        )

    async def _get(self, conn: Any, connection_id: str) -> Connection | None:
        row = await conn.fetchrow(
            f"SELECT {_COLUMNS} FROM connections WHERE id = $1", _uuid(connection_id)
        )
        return None if row is None else _connection(row)

    async def _locked(self, conn: Any, connection_id: str) -> Connection | None:
        row = await conn.fetchrow(
            f"SELECT {_COLUMNS} FROM connections WHERE id = $1 FOR UPDATE", _uuid(connection_id)
        )
        return None if row is None else _connection(row)

    @staticmethod
    def _check(
        current: Connection | None, principal_id: str, connector_id: str, connection_id: str
    ) -> Connection:
        if current is None or not current.usable_by(principal_id):
            raise ConnectionNotFound(f"no connection {connection_id}")
        if current.connector_id != connector_id:
            raise ConnectionNotFound(f"no {connector_id} connection {connection_id}")
        if current.status == "needs_reauth":
            raise NeedsReauth()
        if current.status != "active":
            raise ConnectionNotUsable(current.status, f"the connection is {current.status}")
        return current

    def _expiring(self, current: Connection) -> bool:
        expires = current.access_expires_at
        return (
            current.auth_type == AuthType.OAUTH2.value
            and expires is not None
            and expires.timestamp() <= self.clock() + self.refresh_skew
        )

    async def _credential(
        self, current: Connection, secret: dict[str, Any] | None = None
    ) -> Credential:
        if secret is None:
            secret = await self.secrets.read(self._path(current.tenant_id, current.id))
        if not secret:
            raise ConnectionNotUsable("error", "the connection's secret is missing")
        if current.auth_type == AuthType.OAUTH2.value:
            usable = {"access_token": secret["access_token"]}
            if secret.get("token_type"):
                usable["token_type"] = secret["token_type"]
        else:
            usable = {k: v for k, v in secret.items() if k != "pending"}
        return Credential(
            connection_id=current.id,
            connector_id=current.connector_id,
            auth_type=current.auth_type,
            scopes=current.scopes,
            secret=usable,  # never the refresh token: only the token service needs it
            expires_at=secret.get("expires_at"),
        )

    async def _touch(self, conn: Any, connection_id: str) -> None:
        await conn.execute(
            "UPDATE connections SET last_used_at = now() WHERE id = $1", _uuid(connection_id)
        )

    async def _set_status(self, conn: Any, connection_id: str, status: str, reason: str) -> None:
        await conn.execute(
            "UPDATE connections SET status = $2, status_reason = $3, health = 'failing', "
            "updated_at = now() WHERE id = $1",
            _uuid(connection_id),
            status,
            reason[:500],
        )

    async def _end(self, tenant_id: str, current: Connection) -> str | None:
        """Revoke at the provider (best effort), then delete the secret. The reason, if any."""
        reason = await self._revoke_at_provider(tenant_id, current)
        await self.secrets.delete(self._path(tenant_id, current.id))
        return reason

    async def _revoke_at_provider(self, tenant_id: str, current: Connection) -> str | None:
        if current.auth_type != AuthType.OAUTH2.value:
            return None
        entry = self.catalog.latest(current.connector_id)
        if entry is None or entry.oauth2 is None or not entry.oauth2.revocation_url:
            return None
        secret = await self.secrets.read(self._path(tenant_id, current.id)) or {}
        token, hint = secret.get("refresh_token"), "refresh_token"
        if not token:
            token, hint = secret.get("access_token"), "access_token"
        if not token:
            return None
        try:
            app = await self.apps.get(current.connector_id)
            await self.oauth.revoke(entry.oauth2, app, token, hint)
        except OAuthError as exc:
            # The secret is deleted regardless; the token can't be used from here again.
            return f"provider revocation failed: {exc}"[:500]
        return None


def _uuid(value: str) -> Any:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise ConnectionNotFound(f"no connection {value}") from None


def _secret_of(auth: AuthType, credential: dict[str, str]) -> dict[str, str]:
    fields = {AuthType.API_KEY: ("api_key",), AuthType.BASIC: ("username", "password")}[auth]
    if set(credential) != set(fields) or not all(
        isinstance(credential[f], str) and credential[f] for f in fields
    ):
        raise InvalidConnection(f"a {auth.value} credential has exactly: {', '.join(fields)}")
    return {"type": auth.value, **credential}


def _token_secret(tokens: Tokens) -> dict[str, Any]:
    return {
        "type": "oauth2",
        "access_token": tokens.access_token,
        "refresh_token": tokens.refresh_token,
        "token_type": tokens.token_type,
        "expires_at": tokens.expires_at,
    }
