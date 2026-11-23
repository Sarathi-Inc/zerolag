"""The gateway under test: a real database, a stand-in identity provider, the local catalogs."""

import asyncio
import json
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


ROOT = Path(__file__).resolve().parents[3]


def registry_for(db, builder=None):
    """The deployment's catalogs, as the local stack has them."""
    import yaml

    from agent_engine.rates import RateCard
    from agent_gateway.registry import Registry
    from agent_model_proxy import ModelCatalog
    from agent_spec.catalog import load_catalog

    catalog = load_catalog(ROOT / "connectors" / "catalog", ROOT / "examples" / "catalog")
    rates = RateCard.parse(yaml.safe_load((ROOT / "deploy/model-proxy/rates.yaml").read_text()))
    models = ModelCatalog.load(ROOT / "deploy/model-proxy/models.yaml")
    return Registry(db, catalog, rates=rates, models=models, builder=builder)


@pytest.fixture(name="registry_for")
def registry_for_fixture():
    return registry_for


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
    app = create_app(Authenticator(db, verifier), db, registry=registry_for(db))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    yield {"client": client, "db": db, "issuer": issuer, "acme": acme, "globex": globex, "app": app,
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


# --- MCP (ADR 0015) ----------------------------------------------------------------------

MCP_AUDIENCE = "agent-builder-mcp"
RESOURCE = "http://gw/mcp"


@asynccontextmanager
async def serve_mcp(gateway, server=None):
    """The gateway's app again, with /mcp: tokens for it need the MCP audience. With no
    server, the adapter's own (the tenant's agents as tools)."""
    from agent_gateway.mcp import McpAdapter

    db, issuer = gateway["db"], gateway["issuer"]
    adapter = McpAdapter(
        Authenticator(db, OidcVerifier(ISSUER, MCP_AUDIENCE, jwks_url=issuer.jwks_url)),
        resource_url=RESOURCE,
        authorization_servers=(ISSUER,),
        server=server,
    )
    state = gateway["app"].state
    app = create_app(state.authenticator, db, registry=state.registry, runs=state.runs, mcp=adapter)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    # The SDK's task group must start and end in one task; pytest's setup and teardown
    # are two. So it runs in a task of its own, as uvicorn's lifespan does.
    started, stop = asyncio.Event(), asyncio.Event()

    async def serve():
        async with adapter.run():
            started.set()
            await stop.wait()

    task = asyncio.create_task(serve())
    await started.wait()
    try:
        yield {**gateway, "app": app, "client": http, "adapter": adapter}
    finally:
        stop.set()
        await task
        await http.aclose()


def mcp_client(app, token):
    """The SDK's own client, in-process, speaking 2026-07-28."""
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    from agent_gateway.mcp import PROTOCOL

    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://gw",
        headers={"Authorization": f"Bearer {token}"},
    )
    return Client(streamable_http_client(RESOURCE, http_client=http), mode=PROTOCOL)


# --- A2A (ADR 0016) ----------------------------------------------------------------------

A2A_AUDIENCE = "agent-builder-a2a"
A2A_BASE = "http://gw"


def serve_a2a(gateway, **kw):
    """The gateway's app again, with /a2a: tokens for it need the A2A audience."""
    from agent_gateway.a2a import A2AAdapter

    db, issuer = gateway["db"], gateway["issuer"]
    adapter = A2AAdapter(
        Authenticator(db, OidcVerifier(ISSUER, A2A_AUDIENCE, jwks_url=issuer.jwks_url)),
        base_url=A2A_BASE,
        issuer=ISSUER,
        **kw,
    )
    state = gateway["app"].state
    app = create_app(state.authenticator, db, registry=state.registry, runs=state.runs, a2a=adapter)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    return {**gateway, "app": app, "client": http, "adapter": adapter}
