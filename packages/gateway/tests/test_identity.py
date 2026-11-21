"""Who is calling: OIDC tokens and API keys (ADR 0012 §2, #137, acceptance #22)."""

import json
import os
import time
import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")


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
    secret = key.split("_", 2)[2]  # the secret itself may contain "_"
    assert len(secret) >= 32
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
    assert secret not in json.dumps(listed.json(), default=str)  # the secret isn't kept
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        stored = await conn.fetchrow("SELECT secret_sha256, last_used_at FROM api_keys")
    assert secret not in stored["secret_sha256"] and stored["last_used_at"]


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


# --- members (#141) ---------------------------------------------------------------------


async def test_a_removed_member_cant_sign_in_or_use_a_key_that_acts_as_them(gateway):
    client, issuer = gateway["client"], gateway["issuer"]
    admin = bearer(issuer.token(sub="adam", realm_access={"roles": ["admin", "member"]}))
    alice = bearer(issuer.token(realm_access={"roles": ["admin", "member"]}))
    assert (await client.get("/v1/whoami", headers=alice)).status_code == 200  # joins
    key = (
        await client.post(
            "/v1/api-keys",
            headers=alice,
            json={"name": "mine", "roles": ["member"], "act_as_creator": True},
        )
    ).json()["key"]
    service = (
        await client.post("/v1/api-keys", headers=alice, json={"name": "bot", "roles": ["member"]})
    ).json()["key"]
    await client.get("/v1/whoami", headers=admin)  # adam joins too

    removed = await client.delete("/v1/members/alice-subject", headers=admin)
    assert removed.status_code == 200
    refused = await client.get("/v1/whoami", headers=alice)
    assert refused.status_code == 401 and "removed you" in refused.json()["error"]["message"]
    assert (await client.get("/v1/whoami", headers=bearer(key))).status_code == 401
    assert (
        await client.get("/v1/whoami", headers=bearer(service))
    ).status_code == 200  # the tenant's
    listed = (await client.get("/v1/members", headers=admin)).json()["members"]
    assert {m["principal_id"]: m["removed_by"] for m in listed}["alice-subject"] == "adam"

    assert (
        await client.post("/v1/members/alice-subject/reinstate", headers=admin)
    ).status_code == 200
    assert (await client.get("/v1/whoami", headers=alice)).status_code == 200
    assert (await client.get("/v1/whoami", headers=bearer(key))).status_code == 200


async def test_members_are_managed_by_owners_and_admins_of_their_tenant(gateway):
    client, issuer = gateway["client"], gateway["issuer"]
    admin = bearer(issuer.token(realm_access={"roles": ["admin"]}))
    member = bearer(issuer.token(sub="bob", realm_access={"roles": ["member"]}))
    await client.get("/v1/whoami", headers=member)
    yourself = await client.delete("/v1/members/alice-subject", headers=admin)
    assert yourself.status_code == 422  # no locking yourself out
    assert (await client.delete("/v1/members/alice-subject", headers=member)).status_code == 403
    globex = bearer(
        issuer.token(sub="gina", organization=["globex"], realm_access={"roles": ["admin"]})
    )
    assert (await client.delete("/v1/members/bob", headers=globex)).status_code == 404
    assert (await client.get("/v1/whoami", headers=member)).status_code == 200


async def test_credentials_never_reach_the_logs_or_the_audit_trail(gateway, caplog):
    """Acceptance #23: a key's secret and a token are used, never written down."""
    import logging

    client = gateway["client"]
    token = gateway["issuer"].token(realm_access={"roles": ["admin", "member"]})
    made = (
        await client.post(
            "/v1/api-keys", headers=bearer(token), json={"name": "bot", "roles": ["member"]}
        )
    ).json()
    secret = made["key"].split("_", 2)[2]
    with caplog.at_level(logging.DEBUG):
        await client.get("/v1/whoami", headers=bearer(made["key"]))
        await client.get("/v1/whoami?x=1", headers=bearer(made["key"][:-4] + "zzzz"))  # refused
        await client.post("/v1/agents", headers=bearer(token), json={"spec": {"x": made["key"]}})
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        audit = json.dumps(
            [dict(r) for r in await conn.fetch("SELECT * FROM audit_events")], default=str
        )
    for credential in (secret, token):
        assert credential not in caplog.text
        assert credential not in audit
