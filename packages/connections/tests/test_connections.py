"""Connections and their credentials (ADR 0009 §5, #99, acceptance #26)."""

import asyncio
import os
import urllib.parse
import uuid

import pytest
import pytest_asyncio
from oauth_provider import CLIENT_ID, CLIENT_SECRET

from agent_connections import (
    AuthorizationInvalid,
    ConnectionNotFound,
    ConnectionNotUsable,
    ConnectionService,
    InMemorySecretStore,
    InvalidConnection,
    NeedsReauth,
    NotPermitted,
    OAuthApp,
    OAuthClient,
    RefreshUnavailable,
    SecretOAuthApps,
)
from agent_spec.catalog import Catalog, CatalogEntry
from platform_db import Database, connect, migrate
from platform_db.deletion import Deletion

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)
REDIRECT = "https://agents.example.com/oauth/callback"
API_KEY = "sk-test-0123456789abcdefghij"


class Clock:
    def __init__(self, now: float = 1_900_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def catalog(provider_url: str) -> Catalog:
    mail = CatalogEntry.model_validate(
        {
            "connector_id": "mail",
            "version": "1.0.0",
            "kind": "fake",
            "title": "Mail",
            "auth": "oauth2",
            "scopes": ["mail.read", "mail.send", "mail.admin"],
            "oauth2": {
                "authorization_url": f"{provider_url}/authorize",
                "token_url": f"{provider_url}/token",
                "revocation_url": f"{provider_url}/revoke",
                "authorize_params": {"access_type": "offline"},
            },
            "actions": {"messages.send": {"description": "Send.", "writes": True}},
        }
    )
    keys = CatalogEntry.model_validate(
        {
            "connector_id": "weather",
            "version": "1.0.0",
            "kind": "fake",
            "title": "Weather",
            "auth": "api_key",
            "actions": {"forecast.get": {"description": "Forecast.", "writes": False}},
        }
    )
    return Catalog([mail, keys])


@pytest_asyncio.fixture
async def env(provider):
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    secrets = InMemorySecretStore()
    clock = Clock()
    apps = SecretOAuthApps(secrets)
    await apps.put("mail", OAuthApp(CLIENT_ID, CLIENT_SECRET))
    service = ConnectionService(
        db, secrets, catalog(provider.url), oauth=OAuthClient(clock=clock), clock=clock
    )
    service.acme = await db.create_tenant("Acme")
    service.globex = await db.create_tenant("Globex")
    service.provider, service.clock, service.store = provider, clock, secrets
    yield service
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def oauth_connection(env, principal="alice", **kw):
    _, url = await env.begin_oauth(
        env.acme,
        principal,
        connector_id="mail",
        display_name="Alice's mail",
        redirect_uri=REDIRECT,
        scopes=kw.pop("scopes", ["mail.read", "mail.send"]),
        **kw,
    )
    code, state = env.provider.authorize(url)
    return await env.complete_oauth(env.acme, principal, state=state, code=code)


async def row_text(env, connection_id) -> str:
    async with env.db.tenant(env.acme) as conn:
        return await conn.fetchval(
            "SELECT row_to_json(c)::text FROM connections c WHERE id = $1",
            uuid.UUID(connection_id),
        )


def use(env, connection_id, principal="alice", connector="mail", tenant=None):
    return env.credential(
        tenant or env.acme, connection_id, principal_id=principal, connector_id=connector
    )


# --- secrets stay out of PostgreSQL --------------------------------------------------------


async def test_an_api_key_lives_in_the_secret_store_only(env):
    c = await env.create_with_secret(
        env.acme,
        "alice",
        connector_id="weather",
        display_name="Weather",
        credential={"api_key": API_KEY},
    )
    assert c.status == "active" and c.owner_principal_id == "alice"
    assert API_KEY not in await row_text(env, c.id)
    cred = await use(env, c.id, connector="weather")
    assert cred.secret == {"type": "api_key", "api_key": API_KEY}
    assert API_KEY not in repr(cred)


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"connector_id": "mail", "credential": {"api_key": "x"}}, "not a secret"),
        ({"connector_id": "weather", "credential": {"key": "x"}}, "exactly: api_key"),
        ({"connector_id": "weather", "credential": {"api_key": ""}}, "exactly: api_key"),
        ({"connector_id": "nope", "credential": {"api_key": "x"}}, "not in the connector"),
        (
            {"connector_id": "weather", "credential": {"api_key": "x"}, "scopes": ["all"]},
            "has no scopes",
        ),
        (
            {"connector_id": "weather", "credential": {"api_key": "x"}, "shared_with": ["b"]},
            "only shared",
        ),
    ],
)
async def test_secret_connections_must_fit_the_connector(env, kwargs, message):
    with pytest.raises(InvalidConnection, match=message):
        await env.create_with_secret(env.acme, "alice", display_name="x", **kwargs)


# --- OAuth with PKCE --------------------------------------------------------------------------


async def test_oauth_authorises_with_pkce_and_keeps_tokens_out_of_the_database(env):
    pending, url = await env.begin_oauth(
        env.acme,
        "alice",
        connector_id="mail",
        display_name="Alice's mail",
        redirect_uri=REDIRECT,
        scopes=["mail.read", "mail.send"],
    )
    assert pending.status == "pending"
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    assert query["scope"] == "mail.read mail.send"
    assert query["access_type"] == "offline" and query["redirect_uri"] == REDIRECT
    verifier = env.store.versions[f"{env.acme}/{pending.id}"][-1]["pending"]["verifier"]
    assert verifier not in url and query["state"] not in await row_text(env, pending.id)

    code, state = env.provider.authorize(url)
    active = await env.complete_oauth(env.acme, "alice", state=state, code=code)
    assert active.status == "active" and active.health == "healthy"
    assert active.scopes == ("mail.read", "mail.send")
    text = await row_text(env, active.id)
    for token in env.provider.access_tokens | env.provider.refresh_tokens:
        assert token not in text
    cred = await use(env, active.id)
    assert cred.secret["access_token"] in env.provider.access_tokens
    assert "refresh_token" not in cred.secret  # only the token service needs it


async def test_a_wrong_verifier_is_refused_by_the_provider(env):
    pending, url = await env.begin_oauth(
        env.acme, "alice", connector_id="mail", display_name="m", redirect_uri=REDIRECT
    )
    code, state = env.provider.authorize(url)
    path = f"{env.acme}/{pending.id}"
    env.store.versions[path][-1]["pending"]["verifier"] = "x" * 64
    with pytest.raises(AuthorizationInvalid, match="refused"):
        await env.complete_oauth(env.acme, "alice", state=state, code=code)
    assert (await env.get(env.acme, "alice", pending.id)).status == "error"


async def test_only_the_principal_who_began_can_finish_once_before_it_expires(env):
    _, url = await env.begin_oauth(
        env.acme, "alice", connector_id="mail", display_name="m", redirect_uri=REDIRECT
    )
    code, state = env.provider.authorize(url)
    with pytest.raises(AuthorizationInvalid):
        await env.complete_oauth(env.acme, "mallory", state=state, code=code)
    with pytest.raises(AuthorizationInvalid):
        await env.complete_oauth(env.globex, "alice", state=state, code=code)  # other tenant
    await env.complete_oauth(env.acme, "alice", state=state, code=code)
    with pytest.raises(AuthorizationInvalid):
        await env.complete_oauth(env.acme, "alice", state=state, code=code)  # replayed

    pending, url = await env.begin_oauth(
        env.acme, "alice", connector_id="mail", display_name="m", redirect_uri=REDIRECT
    )
    code, state = env.provider.authorize(url)
    env.clock.now += 601
    with pytest.raises(AuthorizationInvalid, match="expired"):
        await env.complete_oauth(env.acme, "alice", state=state, code=code)
    assert (await env.get(env.acme, "alice", pending.id)).status == "error"


# --- who may use a connection --------------------------------------------------------------------


async def test_personal_connections_are_for_their_owner_only(env):
    c = await oauth_connection(env)
    await use(env, c.id)
    for principal, connector, tenant in [
        ("bob", "mail", None),
        ("alice", "weather", None),
        ("alice", "mail", "globex"),
    ]:
        with pytest.raises(ConnectionNotFound):
            await use(env, c.id, principal, connector, env.globex if tenant == "globex" else None)
    with pytest.raises(ConnectionNotFound):
        await use(env, "not-a-uuid")
    assert [x.id for x in await env.list_usable(env.acme, "alice")] == [c.id]
    assert await env.list_usable(env.acme, "bob") == []


async def test_shared_connections_are_for_the_tenant_or_listed_principals(env):
    everyone = await env.create_with_secret(
        env.acme,
        "admin",
        connector_id="weather",
        display_name="Team weather",
        credential={"api_key": API_KEY},
        shared=True,
    )
    some = await env.create_with_secret(
        env.acme,
        "admin",
        connector_id="weather",
        display_name="Finance weather",
        credential={"api_key": API_KEY},
        shared=True,
        shared_with=["alice"],
    )
    await use(env, everyone.id, "bob", "weather")
    await use(env, some.id, "alice", "weather")
    with pytest.raises(ConnectionNotFound):
        await use(env, some.id, "bob", "weather")
    with pytest.raises(NotPermitted):
        await env.revoke(env.acme, "alice", some.id)  # can use it, can't manage it


# --- refresh -----------------------------------------------------------------------------


async def test_an_expiring_token_is_refreshed_and_the_rotated_token_kept(env):
    c = await oauth_connection(env)
    first = (await use(env, c.id)).secret["access_token"]
    env.clock.now += 3600 - 30  # inside the refresh window
    second = (await use(env, c.id)).secret["access_token"]
    assert second != first and env.provider.refresh_calls == 1
    stored = env.store.versions[f"{env.acme}/{c.id}"][-1]
    assert stored["refresh_token"] in env.provider.refresh_tokens  # the rotated one
    assert (await use(env, c.id)).secret["access_token"] == second  # no second refresh
    assert env.provider.refresh_calls == 1


async def test_refresh_is_single_flight(env):
    c = await oauth_connection(env)
    env.clock.now += 3600
    results = await asyncio.gather(*(use(env, c.id) for _ in range(5)))
    assert env.provider.refresh_calls == 1
    assert len({r.secret["access_token"] for r in results}) == 1


async def test_a_refused_refresh_needs_reauthorisation(env):
    c = await oauth_connection(env)
    env.clock.now += 3600
    env.provider.mode = "refuse"
    with pytest.raises(NeedsReauth):
        await use(env, c.id)
    current = await env.get(env.acme, "alice", c.id)
    assert (current.status, current.health) == ("needs_reauth", "failing")
    with pytest.raises(NeedsReauth):
        await use(env, c.id)
    assert env.provider.refresh_calls == 1  # not retried against the provider

    env.provider.mode = "ok"
    _, url = await env.reauthorize(env.acme, "alice", c.id, redirect_uri=REDIRECT)
    code, state = env.provider.authorize(url)
    again = await env.complete_oauth(env.acme, "alice", state=state, code=code)
    assert again.id == c.id and again.status == "active"
    await use(env, c.id)


async def test_a_refusal_with_200_and_an_error_field_needs_reauthorisation(env):
    # Slack (ok: false) and GitHub answer token errors with 200 and an error field.
    c = await oauth_connection(env)
    env.clock.now += 3600
    env.provider.mode = "refuse_200"
    with pytest.raises(NeedsReauth):
        await use(env, c.id)
    current = await env.get(env.acme, "alice", c.id)
    assert current.status == "needs_reauth"


async def test_a_provider_outage_is_retryable_and_leaves_the_connection_active(env):
    c = await oauth_connection(env)
    env.clock.now += 3600
    env.provider.mode = "down"
    with pytest.raises(RefreshUnavailable):
        await use(env, c.id)
    current = await env.get(env.acme, "alice", c.id)
    assert (current.status, current.health) == ("active", "failing")
    env.provider.mode = "ok"
    await use(env, c.id)


@pytest.mark.parametrize("change", ["revoke", "unshare", "needs_reauth"])
async def test_renewal_rechecks_status_and_permission_under_the_lock(env, change):
    """Acceptance #26: a token isn't renewed for a connection changed while the call waited."""
    mail = await oauth_connection(env, "admin", shared=True)
    env.clock.now += 3600
    held = asyncio.Event()
    release = asyncio.Event()

    async def hold_the_lock_and_change():
        async with env.db.tenant(env.acme) as conn:
            await conn.execute(
                "SELECT 1 FROM connections WHERE id = $1 FOR UPDATE", uuid.UUID(mail.id)
            )
            held.set()
            await release.wait()
            sql = {
                "revoke": "UPDATE connections SET status = 'revoked' WHERE id = $1",
                "unshare": "UPDATE connections SET shared_with = '{}' WHERE id = $1",
                "needs_reauth": "UPDATE connections SET status = 'needs_reauth' WHERE id = $1",
            }[change]
            await conn.execute(sql, uuid.UUID(mail.id))

    holder = asyncio.create_task(hold_the_lock_and_change())
    await held.wait()
    call = asyncio.create_task(use(env, mail.id, "bob"))  # passes the first check, then waits
    await asyncio.sleep(0.2)
    assert not call.done()
    release.set()
    await holder
    with pytest.raises((ConnectionNotFound, ConnectionNotUsable)):
        await call
    assert env.provider.refresh_calls == 0


# --- ending connections --------------------------------------------------------------------------


async def test_revoking_revokes_at_the_provider_and_deletes_the_secret(env):
    c = await oauth_connection(env)
    refresh = env.store.versions[f"{env.acme}/{c.id}"][-1]["refresh_token"]
    with pytest.raises(ConnectionNotFound):
        await env.revoke(env.acme, "bob", c.id)
    revoked = await env.revoke(env.acme, "alice", c.id)
    assert revoked.status == "revoked" and revoked.revoked_at is not None
    assert env.provider.revoked == [("refresh_token", refresh)]
    assert f"{env.acme}/{c.id}" not in env.store.versions
    with pytest.raises(ConnectionNotUsable):
        await use(env, c.id)
    assert await env.list_usable(env.acme, "alice") == []


async def test_a_user_deletion_removes_their_connections_and_their_share(env):
    mine = await oauth_connection(env)
    shared = await env.create_with_secret(
        env.acme,
        "alice",
        connector_id="weather",
        display_name="Team",
        credential={"api_key": API_KEY},
        shared=True,
    )
    listed = await env.create_with_secret(
        env.acme,
        "admin",
        connector_id="weather",
        display_name="Finance",
        credential={"api_key": API_KEY},
        shared=True,
        shared_with=["alice", "bob"],
    )
    result = await env.forget_principal(env.acme, "alice")
    assert result == {"deleted": 1, "unshared": 1}
    assert f"{env.acme}/{mine.id}" not in env.store.versions
    assert len(env.provider.revoked) == 1
    team = await env.get(env.acme, "bob", shared.id)
    assert team.created_by == "deleted-principal"  # the tenant keeps it
    assert (await env.get(env.acme, "bob", listed.id)).shared_with == ("bob",)
    assert "alice" not in await row_text(env, listed.id)


async def test_tenant_deletion_deletes_every_secret_of_the_tenant_only(env):
    await oauth_connection(env)
    await env.create_with_secret(
        env.acme, "bob", connector_id="weather", display_name="w", credential={"api_key": API_KEY}
    )
    other = await env.create_with_secret(
        env.globex,
        "carol",
        connector_id="weather",
        display_name="w",
        credential={"api_key": API_KEY},
    )
    await env.store.write(f"{env.acme}/{uuid.uuid4()}", {"orphan": True})  # a failed write
    await Deletion(env.db).begin_tenant(env.acme)
    assert await env.delete_tenant_secrets(env.acme) == 3
    assert await env.remaining_secrets(env.acme) == []
    assert len(env.provider.revoked) == 1
    assert await env.store.read(f"{env.globex}/{other.id}") is not None


def test_admins_manage_shared_connections_never_another_persons_own():
    """#216: an admin sees and manages every shared connection; a person's own is theirs."""
    from datetime import UTC, datetime

    from agent_connections import Connection

    now = datetime.now(UTC)
    base = dict(
        id="c", tenant_id="t", connector_id="mail", auth_type="oauth2", display_name="m",
        shared_with=None, created_by="alice", scopes=(), status="active", status_reason=None,
        health="healthy", access_expires_at=None, created_at=now, updated_at=now,
        last_refreshed_at=None, last_used_at=None, revoked_at=None,
    )  # fmt: skip
    own = Connection(owner_principal_id="alice", **base)
    assert own.manageable_by("alice") and not own.manageable_by("carol", admin=True)
    assert not own.visible_to("carol", admin=True)
    shared = Connection(owner_principal_id=None, **{**base, "shared_with": ("dave",)})
    assert shared.manageable_by("alice") and shared.manageable_by("carol", admin=True)
    assert not shared.manageable_by("carol") and not shared.usable_by("carol")
    assert shared.visible_to("carol", admin=True) and not shared.visible_to("carol")
