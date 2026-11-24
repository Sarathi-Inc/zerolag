"""Authorisation, publishing and bindings (ADR 0012 §3, #138, acceptance #35, #24, #22)."""

import copy
import os
from pathlib import Path

import pytest
import yaml

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
EXAMPLES = Path(__file__).resolve().parents[3] / "examples"


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def example(name):
    return yaml.safe_load((EXAMPLES / name).read_text())


def as_role(gateway, *roles, **claims):
    return bearer(gateway["issuer"].token(realm_access={"roles": list(roles)}, **claims))


async def publish(gateway, spec, *roles):
    return await gateway["client"].post(
        "/v1/agents", headers=as_role(gateway, *(roles or ("publisher",))), json={"spec": spec}
    )


# --- publishing ------------------------------------------------------------------------------


async def test_a_publisher_publishes_a_version_that_then_never_changes(gateway):
    made = await publish(gateway, example("support-triage.yaml"))
    assert made.status_code == 201, made.text
    body = made.json()
    assert (body["agent_id"], body["version"]) == ("support-triage", "1.0.0")
    assert body["spec_digest"].startswith("sha256:") and body["published_by"] == "alice-subject"
    again = await publish(gateway, example("support-triage.yaml"))
    assert again.status_code == 409  # a version is published once
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        with pytest.raises(Exception, match="never changes"):
            await conn.execute("UPDATE agents SET spec = '{}'::jsonb")
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        await conn.execute("UPDATE agents SET status = 'retired'")  # retiring is allowed


async def test_the_latest_version_is_served_and_older_ones_by_name(gateway):
    first = example("support-triage.yaml")
    second = {**copy.deepcopy(first), "version": "1.1.0"}
    assert (await publish(gateway, first)).status_code == 201
    assert (await publish(gateway, second)).status_code == 201
    member = as_role(gateway, "member")
    latest = await gateway["client"].get("/v1/agents/support-triage", headers=member)
    assert latest.json()["version"] == "1.1.0" and latest.json()["spec"]["id"] == "support-triage"
    old = await gateway["client"].get("/v1/agents/support-triage?version=1.0.0", headers=member)
    assert old.json()["version"] == "1.0.0"
    listed = await gateway["client"].get("/v1/agents", headers=member)
    assert [(a["agent_id"], a["version"]) for a in listed.json()["agents"]] == [
        ("support-triage", "1.1.0")
    ]
    missing = await gateway["client"].get("/v1/agents/nope-agent", headers=member)
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize("roles", [("member",), ("operator",), ("admin",)])
async def test_only_owners_and_publishers_publish(gateway, roles):
    refused = await publish(gateway, {"not": "even a spec"}, *roles)
    assert refused.status_code == 403  # refused before anything about the spec is said
    assert refused.json()["error"]["code"] == "not_authorized"
    assert (await publish(gateway, example("support-triage.yaml"), "owner")).status_code == 201


@pytest.mark.parametrize("name", sorted(p.name for p in (EXAMPLES / "invalid").glob("*.yaml")))
async def test_an_unsafe_spec_is_refused_with_its_problems(gateway, name):
    """Acceptance #35: nothing that fails strict validation (warnings included) publishes."""
    refused = await publish(gateway, example(f"invalid/{name}"))
    assert refused.status_code == 422, refused.text
    error = refused.json()["error"]
    assert error["code"] == "invalid_input" and error["issues"]
    assert all({"code", "path", "message", "severity"} <= set(i) for i in error["issues"])
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        assert await conn.fetchval("SELECT count(*) FROM agents") == 0


async def test_a_spec_with_only_warnings_is_refused_too(gateway):
    spec = example("support-triage.yaml")
    spec["schema_version"] = "0.1.0"  # loads, upgraded, with a warning
    refused = await publish(gateway, spec)
    assert refused.status_code == 422
    assert [i["code"] for i in refused.json()["error"]["issues"]] == ["schema_upgraded"]


async def test_a_model_the_deployment_cant_price_or_serve_is_refused(gateway):
    spec = example("support-triage.yaml")
    spec["models"]["classifier"]["model_id"] = "unlisted-2026-01-01"
    refused = await publish(gateway, spec)
    assert refused.status_code == 422
    assert "no price for example_provider/unlisted-2026-01-01" in refused.json()["error"]["message"]


async def test_a_published_version_records_its_signed_package(gateway, registry_for):
    from agent_gateway.identity import Identity

    built = []

    async def builder(tenant_id, spec):
        built.append((tenant_id, spec["id"]))
        return f"registry.local/agents/{tenant_id}/support-triage@sha256:" + "a" * 64

    registry = registry_for(gateway["db"], builder=builder)
    publisher = Identity(gateway["acme"], "pat", "user", frozenset({"publisher"}), "oidc")
    published = await registry.publish(publisher, example("support-triage.yaml"))
    assert built == [(gateway["acme"], "support-triage")]  # in the tenant's own repository
    assert published.package.endswith("@sha256:" + "a" * 64)
    refused = example("support-triage.yaml")
    refused["version"] = "2.0.0"
    refused["models"]["classifier"]["model_id"] = "unlisted-2026-01-01"
    with pytest.raises(Exception, match="no price"):
        await registry.publish(publisher, refused)
    assert len(built) == 1  # nothing is built for a spec that's refused


def with_skills(spec, uses):
    return {**spec, "skills_used": uses}


async def test_a_spec_built_with_reviewed_skills_publishes(gateway):
    from agent_worker.builder.skills import reviewed

    uses = [s.use() for s in reviewed().values()]
    made = await publish(gateway, with_skills(example("support-triage.yaml"), uses))
    assert made.status_code == 201, made.text


async def test_a_skill_that_isnt_reviewed_is_refused(gateway):
    from agent_worker.builder.skills import reviewed

    real = reviewed()["spec-format"].use()
    for bad in (
        {"id": "community-trick", "version": "1.0.0", "content_hash": "sha256:" + "a" * 64},
        {**real, "content_hash": "sha256:" + "0" * 64},  # the right name, changed content
        {**real, "version": "0.9.0"},  # a version no longer reviewed
    ):
        refused = await publish(gateway, with_skills(example("support-triage.yaml"), [real, bad]))
        assert refused.status_code == 422, refused.text
        [issue] = refused.json()["error"]["issues"]
        assert (issue["code"], issue["path"]) == ("skill_not_reviewed", "skills_used[1]")


async def test_a_hand_written_spec_without_skills_still_publishes(gateway):
    spec = example("support-triage.yaml")
    assert "skills_used" not in spec
    assert (await publish(gateway, spec)).status_code == 201


async def test_agents_are_per_tenant(gateway):
    assert (await publish(gateway, example("support-triage.yaml"))).status_code == 201
    globex = as_role(gateway, "member", organization=["globex"], sub="bob")
    assert (await gateway["client"].get("/v1/agents", headers=globex)).json()["agents"] == []
    found = await gateway["client"].get("/v1/agents/support-triage", headers=globex)
    assert found.status_code == 404


async def test_a_key_limited_to_some_agents_sees_only_those(gateway):
    for name in ("support-triage.yaml", "notes-search.yaml"):
        assert (await publish(gateway, example(name))).status_code == 201
    made = await gateway["client"].post(
        "/v1/api-keys",
        headers=as_role(gateway, "admin", "member"),
        json={"name": "triage-bot", "roles": ["member"], "agents": ["support-triage"]},
    )
    key = bearer(made.json()["key"])
    listed = await gateway["client"].get("/v1/agents", headers=key)
    assert [a["agent_id"] for a in listed.json()["agents"]] == ["support-triage"]
    other = await gateway["client"].get("/v1/agents/notes-search", headers=key)
    assert other.status_code == 403


# --- bindings --------------------------------------------------------------------------------


async def connection(gateway, connector, status="active", tenant=None):
    async with gateway["db"].tenant(tenant or gateway["acme"]) as conn:
        return str(
            await conn.fetchval(
                """INSERT INTO connections (tenant_id, connector_id, auth_type, display_name,
                       created_by, status) VALUES (app_tenant(), $1, 'api_key', $1, 'alice', $2)
                   RETURNING id""",
                connector,
                status,
            )
        )


async def bind(gateway, bindings, *roles):
    return await gateway["client"].put(
        "/v1/agents/support-triage/bindings",
        headers=as_role(gateway, *(roles or ("admin",))),
        json={"bindings": bindings},
    )


async def test_an_admin_binds_each_connector_to_a_right_and_active_connection(gateway):
    """Acceptance #22: the binding, never the request, decides the connection."""
    assert (await publish(gateway, example("support-triage.yaml"))).status_code == 201
    helpdesk = await connection(gateway, "helpdesk")
    done = await bind(gateway, {"helpdesk": helpdesk})
    assert done.status_code == 200, done.text
    seen = await gateway["client"].get(
        "/v1/agents/support-triage/bindings", headers=as_role(gateway, "member")
    )
    assert seen.json()["bindings"] == {"helpdesk": helpdesk}

    async def refused(bindings, *roles, status=422):
        response = await bind(gateway, bindings, *roles)
        assert response.status_code == status, response.text
        return response.json()["error"]["message"]

    assert "needs a helpdesk connection, not crm" in await refused(
        {"helpdesk": await connection(gateway, "crm")}
    )
    assert "is pending" in await refused(
        {"helpdesk": await connection(gateway, "helpdesk", "pending")}
    )
    assert "no connectors named ['mail']" in await refused({"mail": helpdesk})
    assert "no connection" in await refused({"helpdesk": "not-a-uuid"})
    globex_connection = await connection(gateway, "helpdesk", tenant=gateway["globex"])
    assert "no connection" in await refused({"helpdesk": globex_connection})  # another tenant's
    await refused({"helpdesk": helpdesk}, "member", status=403)
    await refused({"helpdesk": helpdesk}, "publisher", status=403)
    assert seen.json()["bindings"] == {"helpdesk": helpdesk}  # none of those changed anything


async def test_an_agent_on_claude_haiku_publishes(gateway):
    """#199: the deployment's default model for agents is in its catalog and rate card."""
    spec = example("support-triage.yaml")
    spec["models"]["classifier"] = {"provider": "anthropic", "model_id": "claude-haiku-5-5"}
    made = await publish(gateway, spec)
    assert made.status_code == 201, made.text


def test_the_deployments_first_model_for_agents_is_claude_haiku():
    """The builder offers models in the rate card's order, the first as the default."""
    from pathlib import Path

    import yaml

    from agent_worker.builder.roles import runtime_models

    root = Path(__file__).resolve().parents[3]
    rates = yaml.safe_load((root / "deploy/model-proxy/rates.yaml").read_text())
    models = runtime_models(rates)
    assert models[0] == {"provider": "anthropic", "model_id": "claude-haiku-5-5"}
    assert {"provider": "local", "model_id": "qwen2.5:0.5b"} in models  # offline, still
    assert all(m["provider"] != "builder" for m in models)  # never the builder's own


async def test_a_package_that_cant_be_built_publishes_nothing(gateway, registry_for):
    from agent_gateway.identity import Identity
    from agent_gateway.registry import PackageBuildFailed

    calls = []

    async def failing(tenant_id, spec):
        calls.append(spec["version"])
        raise OSError("the registry is down")

    registry = registry_for(gateway["db"], builder=failing)
    publisher = Identity(gateway["acme"], "pat", "user", frozenset({"publisher"}), "oidc")
    spec = example("support-triage.yaml")
    with pytest.raises(PackageBuildFailed, match="couldn't be built and signed"):
        await registry.publish(publisher, spec)
    assert await registry.version(gateway["acme"], "support-triage", "1.0.0") is None

    async def working(tenant_id, spec):
        calls.append(spec["version"])
        return f"registry.local/agents/{tenant_id}/support-triage@sha256:" + "b" * 64

    registry.builder = working
    published = await registry.publish(publisher, spec)  # the same version: a retry
    assert published.package.endswith("b" * 64) and calls == ["1.0.0", "1.0.0"]


async def test_a_failed_build_is_a_retryable_503(gateway, monkeypatch):
    from agent_gateway.registry import PackageBuildFailed

    async def failing(identity, spec):
        raise PackageBuildFailed("support-triage 9.9.9's package couldn't be built and signed")

    monkeypatch.setattr(gateway["app"].state.registry, "publish", failing)
    answer = await publish(gateway, example("support-triage.yaml"))
    assert answer.status_code == 503
    error = answer.json()["error"]
    assert error["retryable"] is True and "nothing was published" in error["message"]
