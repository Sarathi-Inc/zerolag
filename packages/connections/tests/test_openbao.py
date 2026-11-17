"""Connection secrets in a real OpenBao: KV v2, and the worker's path-scoped policy (#99)."""

import json
import os
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

from agent_connections import OpenBaoKV, SecretStoreError
from agent_connections.secrets import secret_path

BAO = os.environ.get("AGENT_BUILDER_OPENBAO_ADDR")
ROOT_TOKEN = os.environ.get("AGENT_BUILDER_OPENBAO_TOKEN", "dev-root-token-local-only")
POLICY = Path(__file__).resolve().parents[3] / "deploy" / "openbao" / "connections-worker.hcl"
pytestmark = pytest.mark.skipif(
    not BAO, reason="set AGENT_BUILDER_OPENBAO_ADDR (e.g. http://127.0.0.1:8200) to test OpenBao"
)


def bao(method, path, body=None, token=ROOT_TOKEN):
    request = urllib.request.Request(
        f"{BAO}/v1/{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"X-Vault-Token": token},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


@pytest.fixture(scope="module")
def mount():
    mounts = bao("GET", "sys/mounts")
    if "connections/" not in mounts.get("data", mounts):
        bao("POST", "sys/mounts/connections", {"type": "kv", "options": {"version": "2"}})
    return "connections"


@pytest.fixture(scope="module")
def worker_token(mount):
    name = f"connections-worker-test-{uuid.uuid4().hex[:6]}"
    bao("PUT", f"sys/policies/acl/{name}", {"policy": POLICY.read_text()})
    token = bao("POST", "auth/token/create", {"policies": [name], "ttl": "10m"})
    return token["auth"]["client_token"]


def tenant_paths():
    tenant = str(uuid.uuid4())
    return tenant, secret_path(tenant, str(uuid.uuid4())), secret_path(tenant, str(uuid.uuid4()))


async def test_secrets_round_trip_and_delete_every_version(mount):
    kv = OpenBaoKV(BAO, ROOT_TOKEN, mount=mount)
    tenant, a, b = tenant_paths()
    await kv.write(a, {"access_token": "one"})
    await kv.write(a, {"access_token": "two"})  # a second version
    await kv.write(b, {"api_key": "k"})
    assert await kv.read(a) == {"access_token": "two"}
    assert await kv.list(tenant) == sorted([a, b])
    await kv.delete(a)
    assert await kv.read(a) is None
    # Not just the latest version: the metadata (and every old version) is gone.
    with pytest.raises(urllib.error.HTTPError) as exc:
        bao("GET", f"{mount}/metadata/{a}")
    assert exc.value.code == 404
    await kv.delete(a)  # deleting a missing secret is fine
    await kv.delete(b)
    assert await kv.list(tenant) == []
    assert await kv.read(secret_path(str(uuid.uuid4()), "x")) is None


async def test_the_worker_policy_reaches_connection_secrets_only(mount, worker_token):
    kv = OpenBaoKV(BAO, worker_token, mount=mount)
    tenant, a, _ = tenant_paths()
    await kv.write(a, {"access_token": "t"})
    assert await kv.read(a) == {"access_token": "t"}
    assert await kv.list(tenant) == [a]
    await kv.delete(a)

    connector = f"test{uuid.uuid4().hex[:8]}"
    bao("POST", f"{mount}/data/apps/{connector}", {"data": {"client_id": "c"}})
    assert await kv.read(f"apps/{connector}") == {"client_id": "c"}
    with pytest.raises(SecretStoreError, match="403"):
        await kv.write(f"apps/{connector}", {"client_id": "mine"})  # read only
    with pytest.raises(SecretStoreError, match="403"):
        await kv.list("apps")  # the OAuth clients can't be listed...
    with pytest.raises(SecretStoreError, match="403"):
        await kv.delete(f"apps/{connector}")  # ...or deleted
    assert await kv.read(f"apps/{connector}") == {"client_id": "c"}
    for method, path in [("GET", "sys/mounts"), ("GET", "sys/policies/acl")]:
        with pytest.raises(urllib.error.HTTPError) as exc:
            bao(method, path, token=worker_token)
        assert exc.value.code == 403
    elsewhere = OpenBaoKV(BAO, worker_token, mount="secret")
    with pytest.raises(SecretStoreError, match="403"):
        await elsewhere.write("x", {"a": "b"})
    bao("DELETE", f"{mount}/metadata/apps/{connector}")


async def test_a_bad_token_fails_clearly(mount):
    kv = OpenBaoKV(BAO, "not-a-token", mount=mount)
    with pytest.raises(SecretStoreError, match="403"):
        await kv.read(secret_path(str(uuid.uuid4()), "x"))


def test_paths_are_built_from_safe_segments_only():
    for bad in ["..", "a/b", "", "../x", " x"]:
        with pytest.raises(ValueError):
            secret_path(bad)
    assert secret_path("t", "c") == "t/c"


@pytest.mark.skipif(
    not os.environ.get("AGENT_BUILDER_DATABASE_URL"), reason="needs AGENT_BUILDER_DATABASE_URL"
)
async def test_the_service_works_with_the_worker_token(mount, worker_token):
    from agent_connections import ConnectionService
    from agent_spec.catalog import Catalog, CatalogEntry
    from platform_db import Database, connect, migrate
    from platform_db.deletion import Deletion

    dsn = os.environ["AGENT_BUILDER_DATABASE_URL"]
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(dsn, schema=schema)
    db = await Database.connect(dsn, schema=schema, role="agent_builder_app")
    entry = CatalogEntry.model_validate(
        {
            "connector_id": "weather",
            "version": "1.0.0",
            "kind": "fake",
            "title": "Weather",
            "auth": "api_key",
            "actions": {"forecast.get": {"description": "Forecast.", "writes": False}},
        }
    )
    kv = OpenBaoKV(BAO, worker_token, mount=mount)
    service = ConnectionService(db, kv, Catalog([entry]))
    try:
        tenant = await db.create_tenant("Acme")
        c = await service.create_with_secret(
            tenant,
            "alice",
            connector_id="weather",
            display_name="w",
            credential={"api_key": "k-123"},
        )
        cred = await service.credential(tenant, c.id, principal_id="alice", connector_id="weather")
        assert cred.secret["api_key"] == "k-123"
        await Deletion(db).begin_tenant(tenant)
        assert await service.delete_tenant_secrets(tenant) == 1
        assert await service.remaining_secrets(tenant) == []
    finally:
        await db.close()
        conn = await connect(dsn)
        try:
            await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        finally:
            await conn.close()
