"""Who is calling: OIDC tokens and API keys (ADR 0012 §2, #137, acceptance #22)."""

import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_gateway.app import create_app
from agent_gateway.identity import Authenticator, OidcVerifier

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
ISSUER = "https://id.example.test/realms/agent-builder"
AUDIENCE = "agent-builder"


class Issuer:
    """A stand-in identity provider: a signing key, and its JWKS served locally."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        body = json.dumps({"keys": [{**jwk, "kid": "k1", "alg": "RS256", "use": "sig"}]}).encode()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.jwks_url = f"http://127.0.0.1:{self.server.server_address[1]}/certs"

    def token(self, *, key=None, **claims):
        now = int(time.time())
        payload = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": "alice-subject",
            "iat": now,
            "exp": now + 300,
            "organization": ["acme"],
            "realm_access": {"roles": ["admin", "member", "offline_access"]},
            "preferred_username": "alice",
            **claims,
        }
        payload = {k: v for k, v in payload.items() if v is not None}
        return jwt.encode(payload, key or self.key, algorithm="RS256", headers={"kid": "k1"})


@pytest_asyncio.fixture
async def gateway():
    from platform_db import Database, connect, migrate

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    acme, globex = await db.create_tenant("Acme"), await db.create_tenant("Globex")
    for tenant, org in ((acme, "acme"), (globex, "globex")):
        async with db.tenant(tenant) as conn:
            await conn.execute(
                "INSERT INTO tenant_identities (tenant_id, issuer, organization)"
                " VALUES (app_tenant(), $1, $2)",
                ISSUER,
                org,
            )
    issuer = Issuer()
    verifier = OidcVerifier(ISSUER, AUDIENCE, jwks_url=issuer.jwks_url)
    app = create_app(Authenticator(db, verifier), db)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    yield {"client": client, "db": db, "issuer": issuer, "acme": acme, "globex": globex,
           "schema": schema}  # fmt: skip
    await client.aclose()
    issuer.server.shutdown()
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def test_a_token_names_its_tenant_through_the_mapping(gateway):
    me = await gateway["client"].get("/v1/whoami", headers=bearer(gateway["issuer"].token()))
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["tenant_id"] == gateway["acme"] and body["principal_id"] == "alice-subject"
    assert body["roles"] == ["admin", "member"]  # offline_access isn't a platform role
    assert me.headers["X-Request-ID"]
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        assert (
            await conn.fetchval(
                "SELECT display_name FROM principals WHERE external_id = 'alice-subject'"
            )
            == "alice"
        )


async def test_nothing_in_the_request_can_choose_the_tenant(gateway):
    """Acceptance #22: a tenant in the query, a header or the body changes nothing."""
    client, token = gateway["client"], gateway["issuer"].token()
    me = await client.get(
        f"/v1/whoami?tenant_id={gateway['globex']}",
        headers={**bearer(token), "X-Tenant-ID": gateway["globex"]},
    )
    assert me.json()["tenant_id"] == gateway["acme"]


@pytest.mark.parametrize(
    "claims, message",
    [
        ({"exp": int(time.time()) - 600, "iat": int(time.time()) - 900}, "expired"),
        ({"aud": "someone-else"}, "isn't valid"),
        ({"iss": "https://elsewhere.example/realms/x"}, "isn't valid"),
        ({"sub": None}, "isn't valid"),
        ({"organization": ["initech"]}, "isn't set up here"),
        ({"organization": ["acme", "globex"]}, "exactly one organisation"),
        ({"organization": None}, "exactly one organisation"),
    ],
)
async def test_bad_tokens_are_not_authenticated(gateway, claims, message):
    token = gateway["issuer"].token(**claims)
    response = await gateway["client"].get("/v1/whoami", headers=bearer(token))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"
    assert message in response.json()["error"]["message"]


async def test_a_token_signed_by_another_key_is_refused(gateway):
    forged = gateway["issuer"].token(
        key=rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    assert (await gateway["client"].get("/v1/whoami", headers=bearer(forged))).status_code == 401
    assert (await gateway["client"].get("/v1/whoami")).status_code == 401  # no credential


async def test_a_suspended_tenant_cant_sign_in(gateway):
    from platform_db import connect

    admin = await connect(DATABASE_URL)
    try:
        await admin.execute(f'SET search_path TO "{gateway["schema"]}"')
        await admin.execute("UPDATE tenants SET status = 'suspended' WHERE id = $1",
                            uuid.UUID(gateway["acme"]))  # fmt: skip
    finally:
        await admin.close()
    response = await gateway["client"].get("/v1/whoami", headers=bearer(gateway["issuer"].token()))
    assert response.status_code == 401


# --- API keys --------------------------------------------------------------------------------


async def make_key(gateway, **body):
    admin = bearer(gateway["issuer"].token())
    return await gateway["client"].post(
        "/v1/api-keys", headers=admin, json={"name": "ci", "roles": ["member"], **body}
    )


async def test_an_api_key_is_shown_once_stored_hashed_and_acts_as_a_service(gateway):
    made = await make_key(gateway, agents=["support-triage"], connector_actions=["mail.emails.get"])
    assert made.status_code == 201, made.text
    key = made.json()["key"]
    assert key.startswith("abk_")
    me = await gateway["client"].get("/v1/whoami", headers=bearer(key))
    assert me.status_code == 200
    body = me.json()
    assert (body["tenant_id"], body["kind"], body["roles"]) == (
        gateway["acme"],
        "service",
        ["member"],
    )
    assert body["agents"] == ["support-triage"] and body["connector_actions"] == ["mail.emails.get"]
    assert body["principal_id"].startswith("key:")  # a service, never a user
    listed = await gateway["client"].get("/v1/api-keys", headers=bearer(gateway["issuer"].token()))
    assert key.split("_")[2] not in json.dumps(listed.json(), default=str)  # the secret isn't kept
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        stored = await conn.fetchrow("SELECT secret_sha256, last_used_at FROM api_keys")
    assert key.split("_")[2] not in stored["secret_sha256"] and stored["last_used_at"]


async def test_a_key_can_act_as_its_creator_only_if_made_to(gateway):
    key = (await make_key(gateway, act_as_creator=True)).json()["key"]
    me = (await gateway["client"].get("/v1/whoami", headers=bearer(key))).json()
    assert (me["kind"], me["principal_id"]) == ("user", "alice-subject")


async def test_a_key_cant_have_more_than_its_creator(gateway):
    beyond = await make_key(gateway, roles=["owner"])  # alice is admin and member
    assert beyond.status_code == 403
    key = (await make_key(gateway)).json()["key"]  # a member key...
    more = await gateway["client"].post(
        "/v1/api-keys", headers=bearer(key), json={"name": "x", "roles": ["member"]}
    )
    assert more.status_code == 403  # ...can't make keys at all


async def test_a_revoked_or_expired_key_is_refused(gateway):
    from platform_db import connect

    client, admin = gateway["client"], bearer(gateway["issuer"].token())
    made = (await make_key(gateway)).json()
    assert (await client.delete(f"/v1/api-keys/{made['id']}", headers=admin)).status_code == 200
    assert (await client.get("/v1/whoami", headers=bearer(made["key"]))).status_code == 401
    old = (await make_key(gateway, expires_in_days=1)).json()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'SET search_path TO "{gateway["schema"]}"')
        await conn.execute("UPDATE api_keys SET expires_at = now() - interval '1 minute'"
                           " WHERE id = $1", uuid.UUID(old["id"]))  # fmt: skip
    finally:
        await conn.close()
    assert (await client.get("/v1/whoami", headers=bearer(old["key"]))).status_code == 401
    tampered = made["key"][:-2] + ("aa" if not made["key"].endswith("aa") else "bb")
    assert (await client.get("/v1/whoami", headers=bearer(tampered))).status_code == 401


async def test_another_tenants_admin_cant_revoke_a_key(gateway):
    made = (await make_key(gateway)).json()
    globex_admin = bearer(gateway["issuer"].token(organization=["globex"], sub="bob"))
    response = await gateway["client"].delete(f"/v1/api-keys/{made['id']}", headers=globex_admin)
    assert response.status_code == 404
    assert (
        await gateway["client"].get("/v1/whoami", headers=bearer(made["key"]))
    ).status_code == 200


async def test_every_authenticated_request_is_audited(gateway):
    client = gateway["client"]
    await client.get(
        "/v1/whoami", headers={**bearer(gateway["issuer"].token()), "X-Request-ID": "r-1"}
    )
    await client.get(
        "/v1/whoami", headers=bearer("abk_nottherealkey000_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
    )
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        rows = await conn.fetch("SELECT principal_id, credential, method, path, status, request_id"
                                " FROM audit_events")  # fmt: skip
    assert [dict(r) for r in rows] == [
        {
            "principal_id": "alice-subject",
            "credential": "oidc",
            "method": "GET",
            "path": "/v1/whoami",
            "status": 200,
            "request_id": "r-1",
        }
    ]  # the refused request had no identity to audit under
