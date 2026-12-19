"""Build from your own AI tool, plan 3 task 2: use tokens for backends. A token with `deploy`
asks for a use token for one agent (always a request); once the owner approves, the new token's
plaintext is shown once, to the requesting token only."""

# ruff: noqa: F401, F811

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from pydantic import SecretStr
from sqlalchemy import select, update
from test_account_mcp import _error, running, session
from test_generate_build import _login, _project
from test_memory_jobs import _owner
from test_outside_routes import _auth
from test_outside_tasks import running_app, settings
from test_personal_tokens import _make

from zerolag.accounts.models import User
from zerolag.handoffs import members
from zerolag.outside import tokens
from zerolag.outside.models import PersonalToken, TokenRequest
from zerolag.public_api import requests, routes_deploy

DECIDE = "/api/token-requests/{}/decision"
BAD_CAP = {"detail": "Choose a daily spending cap from $0.50 up to this token's own cap."}
BAD_EXPIRY = {"detail": "Choose 30, 90 or 365 days for the token to expire."}
NO_SECRET_KEY = "Use tokens need Zerolag's secret key to be set."
REQUESTER_GONE = "The token that asked for this one was revoked or has expired."


def _url(pid: str) -> str:
    return f"/v1/agents/{pid}/tokens/requests"


async def _name(app, oid: str, pid: str) -> str:
    async with app.state.sessionmaker() as s:
        return await members.name_of(s, oid, pid)


async def _world(app, **over):
    """(owner's client, owner id, agent id, requesting token row, its plaintext)."""
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    args = {"permissions": ["deploy"], "daily_cap_usd": Decimal("5.00"), **over}
    token, plain = await _make(app, oid, name="Claude Code", **args)
    return c, oid, pid, token, plain


async def _approved(app, client, c, pid: str, plain: str, body: dict) -> str:
    r = await client.post(_url(pid), headers=_auth(plain), json=body)
    assert r.status_code == 202, r.text
    rid = r.json()["request"]["id"]
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved", r.json()
    return rid


async def _made(app, requester_id: str) -> PersonalToken:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(PersonalToken).where(PersonalToken.requested_by_id == requester_id)
        )


async def test_the_owner_approves_and_the_requesting_token_reads_it_once(app, client):
    c, oid, pid, token, plain = await _world(app, confirm_risky=False)
    body = {"name": "Billing backend"}
    r = await client.post(_url(pid), headers=_auth(plain), json=body)
    assert r.status_code == 202, r.text  # a request, even with confirmations off
    req = r.json()["request"]
    assert req["call"] == "request_use_token" and req["status"] == "pending"
    assert req["summary"] == f"A token for Billing backend to use {await _name(app, oid, pid)}"
    assert await _made(app, token.id) is None  # nothing is made before the owner answers

    r = await c.post(DECIDE.format(req["id"]), json={"approve": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    assert r.json()["result"] == {"token_shown": False}
    assert "zlp_" not in r.text
    owner_list = await c.get("/api/token-requests?status=all")
    assert "zlp_" not in owner_list.text
    assert owner_list.json()["requests"][0]["result"] == {"token_shown": False}

    async with app.state.sessionmaker() as s:
        row = await s.get(TokenRequest, req["id"])
    assert set(row.result_json) == {"token"} and "zlp_" not in str(row.result_json)  # sealed

    _t, other = await _make(app, oid, permissions=["deploy"])
    r = await client.get(f"/v1/requests/{req['id']}", headers=_auth(other))
    assert r.status_code == 404
    listed = await client.get("/v1/requests", headers=_auth(plain))
    assert "zlp_" not in listed.text
    assert listed.json()["requests"][0]["result"] == {"token_ready": True}

    for _ in range(2):  # a plain read neither shows the token nor uses it up
        r = await client.get(f"/v1/requests/{req['id']}", headers=_auth(plain))
        assert r.status_code == 200, r.text
        assert r.json()["result"] == {"token_ready": True}
        assert "zlp_" not in r.text
    r = await client.get(f"/v1/requests/{req['id']}?reveal=token", headers=_auth(plain))
    assert r.status_code == 200, r.text
    shown = r.json()["result"]["token"]
    assert shown.startswith("zlp_")
    r = await client.get(f"/v1/requests/{req['id']}?reveal=token", headers=_auth(plain))
    assert r.json()["result"] == {"token_shown": True}
    assert "zlp_" not in r.text
    r = await client.get(f"/v1/requests/{req['id']}", headers=_auth(plain))
    assert r.json()["result"] == {"token_shown": True}
    assert "zlp_" not in r.text
    assert "zlp_" not in (await c.get("/api/token-requests?status=all")).text

    made = await _made(app, token.id)
    assert made.permissions == ["use"]
    assert (made.all_agents, made.project_ids) == (False, [pid])
    assert made.name == "Billing backend" and made.confirm_risky is True
    assert made.daily_cap_usd == Decimal("5.00")  # the requesting token's cap by default
    days = (made.expires_at - datetime.now(UTC)).days
    assert 89 <= days <= 90
    async with app.state.sessionmaker() as s:
        live = await tokens.authenticate(s, shown, datetime.now(UTC))
    assert live.id == made.id


async def test_two_reads_at_once_show_the_token_to_one(app, client):
    c, _oid, pid, _token, plain = await _world(app)
    rid = await _approved(app, client, c, pid, plain, {"name": "Billing backend"})
    url = f"/v1/requests/{rid}?reveal=token"
    got = await asyncio.gather(*(client.get(url, headers=_auth(plain)) for _ in range(2)))
    results = sorted(str(r.json()["result"]) for r in got)
    assert sum("zlp_" in text for text in results) == 1, results
    assert "{'token_shown': True}" in results


async def test_approve_asks_for_a_token_that_also_answers_approvals(app, client):
    c, oid, pid, token, plain = await _world(app)
    body = {"name": "Billing backend", "approve": True}
    r = await client.post(_url(pid), headers=_auth(plain), json=body)
    req = r.json()["request"]
    name = await _name(app, oid, pid)
    assert req["summary"] == f"A token for Billing backend to use and approve for {name}"
    await c.post(DECIDE.format(req["id"]), json={"approve": True})
    made = await _made(app, token.id)
    assert made.permissions == ["use", "approve"] and made.project_ids == [pid]


async def test_the_owner_sees_a_use_token_requests_terms_before_answering(app, client):
    c, _oid, pid, _token, plain = await _world(app)
    body = {"name": "Billing backend", "daily_cap_usd": 2, "expires_in_days": 30, "approve": True}
    r = await client.post(_url(pid), headers=_auth(plain), json=body)
    rid = r.json()["request"]["id"]
    async with app.state.sessionmaker() as s:  # anything else in the payload is never shown
        row = await s.get(TokenRequest, rid)
        row.payload_json = {**row.payload_json, "extra": "ignore me"}
        await s.commit()
    [listed] = (await c.get("/api/token-requests")).json()["requests"]
    terms = {"name": "Billing backend", "daily_cap_usd": "2.00", "expires_in_days": 30}
    assert listed["use_token"] == {**terms, "approve": True}
    assert (await c.get(f"/api/token-requests/{rid}")).json()["use_token"] == listed["use_token"]
    assert listed["connection"] is None

    r = await client.post(_url(pid), headers=_auth(plain), json={"name": "Reports"})
    [newest] = [
        v for v in (await c.get("/api/token-requests")).json()["requests"] if v["id"] != rid
    ]
    assert newest["use_token"] == {
        "name": "Reports",
        "daily_cap_usd": "5.00",
        "expires_in_days": 90,
        "approve": False,
    }


async def test_cap_and_expiry_are_bounded(app, client):
    c, _oid, pid, token, plain = await _world(app)
    for cap in (6, "0.25", 0.49, "lots", True):
        r = await client.post(
            _url(pid), headers=_auth(plain), json={"name": "Billing", "daily_cap_usd": cap}
        )
        assert r.status_code == 422 and r.json() == BAD_CAP, (cap, r.text)
    for days in (7, 400, "90", 90.5, True):
        r = await client.post(
            _url(pid), headers=_auth(plain), json={"name": "Billing", "expires_in_days": days}
        )
        assert r.status_code == 422 and r.json() == BAD_EXPIRY, (days, r.text)
    for bad in ({}, {"name": ""}, {"name": "x" * 61}, {"name": 3}):
        r = await client.post(_url(pid), headers=_auth(plain), json=bad)
        assert r.status_code == 422, (bad, r.text)
    r = await client.post(_url(pid), headers=_auth(plain), json={"name": "B", "approve": "yes"})
    assert r.status_code == 422, r.text
    async with app.state.sessionmaker() as s:
        assert await s.scalar(select(TokenRequest)) is None

    body = {"name": "Billing", "daily_cap_usd": 2, "expires_in_days": 365}
    await _approved(app, client, c, pid, plain, body)
    made = await _made(app, token.id)
    assert made.daily_cap_usd == Decimal("2.00")
    assert 364 <= (made.expires_at - datetime.now(UTC)).days <= 365


async def test_revoking_the_build_token_leaves_the_use_token_live(app, client):
    c, _oid, pid, token, plain = await _world(app)
    rid = await _approved(app, client, c, pid, plain, {"name": "Billing backend"})
    url = f"/v1/requests/{rid}?reveal=token"
    shown = (await client.get(url, headers=_auth(plain))).json()["result"]
    rows = {t["name"]: t for t in (await c.get("/api/personal-tokens")).json()["tokens"]}
    assert rows["Billing backend"]["requested_by"] == "Claude Code"
    assert rows["Claude Code"]["requested_by"] is None

    r = await c.delete(f"/api/personal-tokens/{token.id}")
    assert r.status_code == 204, r.text
    async with app.state.sessionmaker() as s:
        live = await tokens.authenticate(s, shown["token"], datetime.now(UTC))
    assert live.revoked_at is None
    rows = {t["name"]: t for t in (await c.get("/api/personal-tokens")).json()["tokens"]}
    assert set(rows) == {"Billing backend"}
    assert rows["Billing backend"]["requested_by"] == "Claude Code"


async def test_a_build_token_revoked_before_the_answer_gets_nothing(app, client):
    c, _oid, pid, token, plain = await _world(app)
    r = await client.post(_url(pid), headers=_auth(plain), json={"name": "Billing"})
    rid = r.json()["request"]["id"]
    assert (await c.delete(f"/api/personal-tokens/{token.id}")).status_code == 204
    r = await c.post(DECIDE.format(rid), json={"approve": True})
    assert r.json()["status"] == "declined"
    assert await _made(app, token.id) is None


def _no_secret_key(app) -> None:
    update_ = {"zerolag_secret_key": SecretStr("")}
    app.state.settings = app.state.settings.model_copy(update=update_)


async def _use_tokens(app, oid: str) -> list[PersonalToken]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(PersonalToken).where(
                PersonalToken.owner_id == oid, PersonalToken.requested_by_id.is_not(None)
            )
        )
        return list(rows)


async def test_without_a_secret_key_a_use_token_is_refused_up_front(app, client):
    _c, oid, pid, _token, plain = await _world(app)
    _no_secret_key(app)
    r = await client.post(_url(pid), headers=_auth(plain), json={"name": "Billing"})
    assert (r.status_code, r.json()) == (503, {"detail": NO_SECRET_KEY})
    async with app.state.sessionmaker() as s:
        assert await s.scalar(select(TokenRequest)) is None
    assert await _use_tokens(app, oid) == []


async def test_a_seal_failure_at_approval_leaves_no_new_token(app, client, monkeypatch):
    c, oid, pid, _token, plain = await _world(app)
    asked = []
    for _ in range(2):
        r = await client.post(_url(pid), headers=_auth(plain), json={"name": "Billing"})
        assert r.status_code == 202, r.text
        asked.append(r.json()["request"]["id"])

    def broken(_value, _settings):
        raise RuntimeError("sealing failed")

    monkeypatch.setattr(routes_deploy, "seal", broken)
    r = await c.post(DECIDE.format(asked[0]), json={"approve": True})
    assert r.json()["status"] == "failed" and r.json()["error"] == requests.FAILED
    assert await _use_tokens(app, oid) == []  # rolled back with the failed seal
    monkeypatch.undo()

    _no_secret_key(app)  # the key removed after the request was made
    r = await c.post(DECIDE.format(asked[1]), json={"approve": True})
    assert (r.json()["status"], r.json()["error"]) == ("failed", NO_SECRET_KEY)
    assert await _use_tokens(app, oid) == []


async def test_a_requester_revoked_or_expired_during_approval_gets_nothing(app, client):
    c, oid, pid, token, plain = await _world(app)
    asked = []
    for _ in range(2):
        r = await client.post(_url(pid), headers=_auth(plain), json={"name": "Billing"})
        asked.append(r.json()["request"]["id"])
    # Revoked between the owner's yes and the token being made (no decline of its requests).
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(PersonalToken)
            .where(PersonalToken.id == token.id)
            .values(revoked_at=datetime.now(UTC))
        )
        await s.commit()
    r = await c.post(DECIDE.format(asked[0]), json={"approve": True})
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["error"]) == ("failed", REQUESTER_GONE)
    assert await _use_tokens(app, oid) == []

    async with app.state.sessionmaker() as s:
        await s.execute(
            update(PersonalToken)
            .where(PersonalToken.id == token.id)
            .values(revoked_at=None, expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        await s.commit()
    r = await c.post(DECIDE.format(asked[1]), json={"approve": True})
    assert (r.json()["status"], r.json()["error"]) == ("failed", REQUESTER_GONE)
    assert await _use_tokens(app, oid) == []


async def test_requesting_needs_deploy_and_reach(app, client):
    _c, oid, pid, _token, _plain = await _world(app)
    _t, builder = await _make(app, oid, permissions=["build", "use"])
    r = await client.post(_url(pid), headers=_auth(builder), json={"name": "Billing"})
    assert r.status_code == 403
    assert r.json() == {"detail": "This token needs the deploy permission for that."}
    _t, elsewhere = await _make(app, oid, permissions=["deploy"], all_agents=False)
    r = await client.post(_url(pid), headers=_auth(elsewhere), json={"name": "Billing"})
    assert r.status_code == 404 and r.json() == {"detail": "That agent wasn't found."}


async def test_request_use_token_over_mcp(running, client):
    app = running
    oid, _ = await _owner(app)
    pid = await _project(app, oid, status="ready")
    _token, plain = await _make(app, oid, permissions=["deploy"], daily_cap_usd=Decimal("5.00"))
    async with session(app, plain) as mcp:
        assert "request_use_token" in {t.name for t in (await mcp.list_tools()).tools}
        r = await mcp.call_tool(
            "request_use_token", {"agent_id": pid, "name": "Billing", "daily_cap_usd": 9}
        )
        assert _error(r).endswith(BAD_CAP["detail"])
        r = await mcp.call_tool("request_use_token", {"agent_id": pid, "name": "Billing"})
        assert not r.is_error, r.content
        req = r.structured_content["request"]
        assert req["call"] == "request_use_token"
        async with app.state.sessionmaker() as s:
            owner = await s.get(User, oid)
        done = await requests.decide(app, owner, req["id"], True)
        assert done.status == "approved", done.error
        for _ in range(2):  # MCP never shows a use token, nor uses up its one showing
            r = await mcp.call_tool("get_request", {"request_id": req["id"]})
            assert r.structured_content["result"] == {"token_ready": True}
            assert "save-use-token" in r.structured_content["note"]
            assert "zlp_" not in str(r.structured_content)
        r = await client.get(f"/v1/requests/{req['id']}?reveal=token", headers=_auth(plain))
        assert r.json()["result"]["token"].startswith("zlp_")
        r = await mcp.call_tool("get_request", {"request_id": req["id"]})
        assert r.structured_content["result"] == {"token_shown": True}
        assert "note" not in r.structured_content
    _t, reader = await _make(app, oid, permissions=["read"])
    async with session(app, reader) as mcp:
        assert "request_use_token" not in {t.name for t in (await mcp.list_tools()).tools}
