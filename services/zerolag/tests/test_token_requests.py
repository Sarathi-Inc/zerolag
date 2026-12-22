"""Build from your own AI tool, plan 2 task 3: confirmation requests. A token's call that would
change what is live becomes a request the signed-in owner answers in Zerolag."""

# ruff: noqa: F401

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from starlette.requests import Request
from test_generate_build import _login, _project
from test_outside_routes import _auth
from test_personal_tokens import _make

from zerolag.accounts.models import User
from zerolag.builder import turns
from zerolag.builder.models import BuilderTurn, Project
from zerolag.outside import account_mcp, tokens
from zerolag.outside.guard import CALLER, TokenCaller
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import PersonalToken, TokenEvent, TokenRequest
from zerolag.public_api import core, requests

URL = "/api/token-requests"
CALL = "test_change"
VIEW_FIELDS = {
    "id", "call", "agent", "summary", "status", "created_at", "decided_at", "result", "error",
}  # fmt: skip
OWNER_FIELDS = VIEW_FIELDS | {"token", "stale", "changes", "connection", "use_token"}
FAILED = "Something went wrong. Try again in a minute."


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict, dict]] = []
        self.stale_seen: list[tuple[dict, dict]] = []
        self.stale = False
        self.raises: Exception | None = None
        self.changes: list[str] | None = None

    async def executor(self, app, owner: User, project: Project, pin: dict, payload: dict):
        assert app is not None
        self.calls.append((owner.id, project.id, pin, payload))
        await asyncio.sleep(0.05)  # long enough for a second click to arrive
        if self.raises is not None:
            raise self.raises
        return {"done": True, "version": pin.get("version")}

    async def is_stale(self, db, project: Project, pin: dict, payload: dict) -> bool:
        assert db is not None
        self.stale_seen.append((pin, payload))
        return self.stale

    async def changed(self, db, project: Project, pin: dict, payload: dict):
        return self.changes


@pytest.fixture
def rec():
    r = Recorder()
    requests.register(CALL, r.executor, r.is_stale, changes=r.changed)
    yield r
    requests.EXECUTORS.pop(CALL, None)
    requests._STALE.pop(CALL, None)
    requests._CHANGES.pop(CALL, None)


async def _world(app, email: str | None = None):
    """(signed-in client, owner id, agent id, token row, plaintext)."""
    c, oid = await _login(app, email)
    pid = await _project(app, oid, status="ready")
    token, plain = await _make(app, oid, permissions=["build"], all_agents=True)
    return c, oid, pid, token, plain


async def _request(
    app, token: PersonalToken, pid: str, *, age: timedelta | None = None, payload=None
) -> str:
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, pid)
        r = await requests.create(
            db,
            token,
            CALL,
            project,
            "Revert the bot to version 2",
            {"version": 2},
            payload if payload is not None else {"note": "plain"},
        )
        if age is not None:
            r.created_at = datetime.now(UTC) - age
        await db.commit()
        return r.id


async def _row(app, rid: str) -> TokenRequest:
    async with app.state.sessionmaker() as db:
        return await db.get(TokenRequest, rid)


async def test_owner_lists_and_approves_as_the_owner(app, rec):
    c, oid, pid, token, _plain = await _world(app)
    rec.changes = ["instructions"]
    rid = await _request(app, token, pid)
    row = await _row(app, rid)
    assert rid.startswith("trq_")
    assert (row.token_id, row.owner_id, row.project_id, row.call) == (token.id, oid, pid, CALL)
    assert (row.pin_json, row.payload_json, row.status) == (
        {"version": 2},
        {"note": "plain"},
        "pending",
    )

    r = await c.get(URL)
    assert r.status_code == 200, r.text
    [listed] = r.json()["requests"]
    assert set(listed) == OWNER_FIELDS
    assert listed["id"] == rid and listed["call"] == CALL and listed["status"] == "pending"
    assert set(listed["agent"]) == {"id", "name"} and listed["agent"]["id"] == pid
    assert listed["agent"]["name"]
    assert listed["summary"] == "Revert the bot to version 2"
    assert listed["token"] == "Laptop" and listed["stale"] is False
    assert listed["changes"] == ["instructions"]
    assert listed["connection"] is None  # only a connection request says what it connects
    assert listed["use_token"] is None  # only a use-token request shows its terms
    r = await c.get(f"{URL}/{rid}")  # one request, as listed
    assert r.status_code == 200, r.text
    assert r.json() == listed
    assert listed["decided_at"] is None and listed["result"] is None and listed["error"] is None

    r = await c.post(f"{URL}/{rid}/decision", json={"approve": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == VIEW_FIELDS
    assert body["status"] == "approved" and body["result"] == {"done": True, "version": 2}
    assert body["decided_at"] is not None and body["error"] is None
    # the executor ran as the owner, on the agent, with the pin and the payload
    assert rec.calls == [(oid, pid, {"version": 2}, {"note": "plain"})]

    # a second click changes nothing and runs nothing
    r = await c.post(f"{URL}/{rid}/decision", json={"approve": False})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert len(rec.calls) == 1
    # pending only by default; all shows it
    assert (await c.get(URL)).json()["requests"] == []
    assert [x["status"] for x in (await c.get(f"{URL}?status=all")).json()["requests"]] == [
        "approved"
    ]
    await c.aclose()


async def test_two_clicks_at_once_run_the_executor_once(app, rec):
    _c, oid, pid, token, _plain = await _world(app)
    rid = await _request(app, token, pid)
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, oid)
    a, b = await asyncio.gather(
        requests.decide(app, owner, rid, True), requests.decide(app, owner, rid, True)
    )
    # one ran it; the other found it approving (or already approved) and ran nothing
    assert sorted([a.status, b.status]) in (["approved", "approving"], ["approved", "approved"])
    assert len(rec.calls) == 1
    assert (await _row(app, rid)).status == "approved"
    await _c.aclose()


async def test_decline(app, rec):
    c, _oid, pid, token, _plain = await _world(app)
    rid = await _request(app, token, pid)
    r = await c.post(f"{URL}/{rid}/decision", json={"approve": False})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "declined" and r.json()["decided_at"]
    assert rec.calls == []
    await c.aclose()


async def test_stale_is_refused_and_not_run(app, rec):
    c, _oid, pid, token, _plain = await _world(app)
    rid = await _request(app, token, pid)
    rec.stale = True
    [listed] = (await c.get(URL)).json()["requests"]
    assert listed["stale"] is True and listed["status"] == "pending"
    r = await c.post(f"{URL}/{rid}/decision", json={"approve": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "stale" and r.json()["error"] == requests.OUT_OF_DATE
    assert rec.calls == []
    assert requests.OUT_OF_DATE == (
        "This agent has changed since the request was made. Decline it and ask again."
    )
    # a stale request can still be declined
    rid2 = await _request(app, token, pid)
    r = await c.post(f"{URL}/{rid2}/decision", json={"approve": False})
    assert r.json()["status"] == "declined"
    await c.aclose()


async def test_expires_after_seven_days(app, rec):
    c, _oid, pid, token, _plain = await _world(app)
    old = await _request(app, token, pid, age=timedelta(days=7, minutes=1))
    young = await _request(app, token, pid, age=timedelta(days=6))
    assert (await c.get("/api/approvals/count")).json() == {"pending": 1}
    listed = (await c.get(URL)).json()["requests"]
    assert [x["id"] for x in listed] == [young]
    every = {x["id"]: x["status"] for x in (await c.get(f"{URL}?status=all")).json()["requests"]}
    assert every == {old: "expired", young: "pending"}
    assert (await _row(app, old)).decided_at is not None
    r = await c.post(f"{URL}/{old}/decision", json={"approve": True})
    assert r.json()["status"] == "expired" and rec.calls == []
    await c.aclose()


async def test_open_lists_pending_and_approving_and_decided_rows_skip_the_hooks(app, rec):
    c, _oid, pid, token, _plain = await _world(app)
    rec.changes = ["instructions"]
    pending = await _request(app, token, pid)
    approving = await _request(app, token, pid)
    declined = await _request(app, token, pid)
    async with app.state.sessionmaker() as db:
        (await db.get(TokenRequest, approving)).status = "approving"
        (await db.get(TokenRequest, declined)).status = "declined"
        await db.commit()
    rec.stale_seen.clear()
    listed = (await c.get(f"{URL}?status=open")).json()["requests"]
    assert {x["id"] for x in listed} == {pending, approving}
    assert len(rec.stale_seen) == 1  # only the pending row is checked for staleness
    rec.stale_seen.clear()
    every = {x["id"]: x for x in (await c.get(f"{URL}?status=all")).json()["requests"]}
    assert len(rec.stale_seen) == 1
    assert every[declined]["changes"] is None and every[declined]["stale"] is False
    assert every[pending]["changes"] == ["instructions"]
    await c.aclose()


async def test_expired_at_decision_time(app, rec):
    c, oid, pid, token, _plain = await _world(app)
    rid = await _request(app, token, pid, age=timedelta(days=8))
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, oid)
    r = await requests.decide(app, owner, rid, True)
    assert r.status == "expired" and rec.calls == []
    await c.aclose()


async def test_executor_failures_are_plain(app, rec):
    c, _oid, pid, token, _plain = await _world(app)
    rec.raises = OutsideRefused(409, "The builder is busy with this agent.")
    rid = await _request(app, token, pid)
    r = await c.post(f"{URL}/{rid}/decision", json={"approve": True})
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == "The builder is busy with this agent."
    rec.raises = RuntimeError("postgres://secret@host leaked")
    rid = await _request(app, token, pid)
    r = await c.post(f"{URL}/{rid}/decision", json={"approve": True})
    assert r.json()["status"] == "failed" and r.json()["error"] == FAILED
    assert "secret" not in r.text
    await c.aclose()


async def test_a_token_cant_decide(app, client, rec):
    c, _oid, pid, token, plain = await _world(app)
    rid = await _request(app, token, pid)
    # no /v1 path answers a request
    r = await client.post(
        f"/v1/requests/{rid}/decision", json={"approve": True}, headers=_auth(plain)
    )
    assert r.status_code == 404
    # (asking for a use token, `POST …/tokens/requests`, makes a request; it answers none)
    assert not [k for k in core.CALLS if k[0] != "GET" and k[1].startswith("/v1/requests")]
    # the one decision a token makes is an approval card's in its own app (`approve`), never
    # a request's
    decisions = [k for k in core.CALLS if "decision" in k[1]]
    assert decisions == [("POST", "/v1/approvals/{approval_id}/decision")]
    assert core.CALLS[decisions[0]].permission == "approve"
    answers = [t for t in account_mcp.TOOL_PERMISSIONS if "decide" in t or "answer" in t]
    assert answers == ["decide_approval"]
    # the owner route refuses a bearer, even beside a session
    for headers in (_auth(plain), {"x-api-key": "zle_x"}):
        r = await c.post(f"{URL}/{rid}/decision", json={"approve": True}, headers=headers)
        assert r.status_code == 403, r.text
        assert r.json() == {"detail": "Answer requests in Zerolag, signed in."}
        r = await c.get(URL, headers=headers)
        assert r.status_code == 403
        r = await c.get(f"{URL}/{rid}", headers=headers)
        assert r.status_code == 403
    r = await client.post(f"{URL}/{rid}/decision", json={"approve": True}, headers=_auth(plain))
    assert r.status_code == 403
    assert (await _row(app, rid)).status == "pending" and rec.calls == []
    await c.aclose()


async def test_another_owners_request_is_not_found(app, rec):
    c, _oid, pid, token, _plain = await _world(app)
    rid = await _request(app, token, pid)
    other, *_ = await _world(app)
    r = await other.post(f"{URL}/{rid}/decision", json={"approve": True})
    assert r.status_code == 404 and r.json() == {"detail": requests.NOT_FOUND}
    assert requests.NOT_FOUND == "That request wasn't found."
    assert (await other.get(f"{URL}?status=all")).json()["requests"] == []
    r = await other.get(f"{URL}/{rid}")
    assert r.status_code == 404 and r.json() == {"detail": requests.NOT_FOUND}
    assert (await other.get("/api/approvals/count")).json() == {"pending": 0}
    assert (await _row(app, rid)).status == "pending" and rec.calls == []
    await c.aclose()
    await other.aclose()


async def test_v1_lists_and_gets_this_tokens_requests(app, client, rec):
    c, oid, pid, token, plain = await _world(app)
    first = await _request(app, token, pid)
    second = await _request(app, token, pid)
    other_token, other_plain = await _make(app, oid, permissions=["read"], name="Other")
    theirs = await _request(app, other_token, pid)

    r = await client.get("/v1/requests", headers=_auth(plain))
    assert r.status_code == 200, r.text
    listed = r.json()["requests"]
    assert [x["id"] for x in listed] == [second, first]  # newest first
    assert all(set(x) == VIEW_FIELDS for x in listed)
    r = await client.get(f"/v1/requests/{first}", headers=_auth(plain))
    assert r.status_code == 200 and r.json()["id"] == first and r.json()["status"] == "pending"
    r = await client.get(f"/v1/requests/{theirs}", headers=_auth(plain))
    assert r.status_code == 404 and r.json() == {"detail": requests.NOT_FOUND}
    # any live token may read its own
    r = await client.get("/v1/requests", headers=_auth(other_plain))
    assert [x["id"] for x in r.json()["requests"]] == [theirs]
    assert core.CALLS[("GET", "/v1/requests")] == core.Call("list_requests", "any")
    assert core.CALLS[("GET", "/v1/requests/{request_id}")] == core.Call("get_request", "any")
    assert account_mcp.TOOL_PERMISSIONS["list_requests"] == "any"
    assert account_mcp.TOOL_PERMISSIONS["get_request"] == "any"
    await c.aclose()


def _scope_request(app, plain: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/v1/requests",
            "headers": [(b"authorization", f"Bearer {plain}".encode())],
            "app": app,
        }
    )


async def test_requested_answers_202_and_audits(app, rec):
    c, _oid, pid, token, plain = await _world(app)
    made: list[str] = []

    async def handler(ctx: core.Ctx):
        access = await core.agent(ctx, pid, "owner")
        r = await requests.create(
            ctx.db, ctx.token, CALL, access.project, "Do the thing", {"version": 1}, {}
        )
        made.append(r.id)
        raise core.Requested(r)

    answer = await core._run(_scope_request(app, plain), ("GET", "/v1/requests"), handler, {})
    assert answer.status_code == 202
    import json

    body = json.loads(answer.body)
    assert set(body) == {"request"} and set(body["request"]) == VIEW_FIELDS
    assert body["request"]["id"] == made[0] and body["request"]["status"] == "pending"
    assert (await _row(app, made[0])) is not None  # committed with the event
    async with app.state.sessionmaker() as db:
        events = list(await db.scalars(select(TokenEvent).where(TokenEvent.token_id == token.id)))
    assert [(e.call, e.outcome, e.status, e.project_id) for e in events] == [
        ("list_requests", "requested", 202, pid)
    ]
    await c.aclose()


async def test_mcp_view_answers_a_request(app, rec):
    c, oid, pid, token, _plain = await _world(app)

    async def view(ctx: core.Ctx) -> dict:
        access = await core.agent(ctx, pid, "owner")
        r = await requests.create(
            ctx.db, ctx.token, CALL, access.project, "Do the thing", {"version": 1}, {}
        )
        raise core.Requested(r)

    reset = CALLER.set(TokenCaller(token=token, owner_id=oid))
    try:
        got = await account_mcp._view(app, "list_requests", view)
    finally:
        CALLER.reset(reset)
    assert set(got) == {"request"} and got["request"]["status"] == "pending"
    assert (await _row(app, got["request"]["id"])) is not None
    async with app.state.sessionmaker() as db:
        events = list(await db.scalars(select(TokenEvent).where(TokenEvent.token_id == token.id)))
    assert [(e.call, e.outcome, e.status, e.project_id) for e in events] == [
        ("list_requests", "requested", 202, pid)
    ]
    await c.aclose()


async def test_revoke_declines_requests_and_stops_queued_turns(app, rec):
    c, oid, pid, token, _plain = await _world(app)
    keep_token, _ = await _make(app, oid, permissions=["build"], name="Keep")
    pending = await _request(app, token, pid)
    theirs = await _request(app, keep_token, pid)
    async with app.state.sessionmaker() as db:
        rows = {}
        for name, tid, status in (
            ("queued", token.id, "queued"),
            ("running", token.id, "running"),
            ("other", keep_token.id, "queued"),
        ):
            t = BuilderTurn(
                project_id=pid,
                owner_id=oid,
                token_id=tid,
                status=status,
                input_json="x",
                messages_before=0,
            )
            db.add(t)
            rows[name] = t
        await db.commit()
    r = await c.delete(f"/api/personal-tokens/{token.id}")
    assert r.status_code == 204, r.text
    assert (await _row(app, pending)).status == "declined"
    assert (await _row(app, pending)).decided_at is not None
    assert (await _row(app, theirs)).status == "pending"
    async with app.state.sessionmaker() as db:
        got = {n: await db.get(BuilderTurn, t.id) for n, t in rows.items()}
    assert (got["queued"].status, got["queued"].error) == ("failed", turns.STOPPED)
    assert got["queued"].ended_at is not None
    assert got["running"].status == "running" and got["other"].status == "queued"
    await c.aclose()


async def test_bell_counts_pending_requests(app, rec):
    c, _oid, pid, token, _plain = await _world(app)
    assert (await c.get("/api/approvals/count")).json() == {"pending": 0}
    rid = await _request(app, token, pid)
    await _request(app, token, pid)
    assert (await c.get("/api/approvals/count")).json() == {"pending": 2}
    await c.post(f"{URL}/{rid}/decision", json={"approve": False})
    assert (await c.get("/api/approvals/count")).json() == {"pending": 1}
    await c.aclose()


async def test_the_payload_cant_stand_in_for_the_pin(app, rec):
    c, oid, pid, token, _plain = await _world(app)
    rid = await _request(app, token, pid, payload={"version": 9, "note": "x"})
    [listed] = (await c.get(URL)).json()["requests"]
    assert listed["id"] == rid
    r = await c.post(f"{URL}/{rid}/decision", json={"approve": True})
    assert r.json()["status"] == "approved" and r.json()["result"]["version"] == 2
    assert all(pin == {"version": 2} for pin, _payload in rec.stale_seen)
    assert rec.stale_seen[-1] == ({"version": 2}, {"version": 9, "note": "x"})
    assert rec.calls == [(oid, pid, {"version": 2}, {"version": 9, "note": "x"})]
    await c.aclose()


async def test_approving_is_committed_before_the_executor_runs(app, rec):
    c, oid, pid, token, _plain = await _world(app)
    rid = await _request(app, token, pid)
    seen: list[str] = []

    async def peek(app_, owner, project, pin, payload):
        seen.append((await _row(app, rid)).status)  # another session sees it, unlocked
        async with app.state.sessionmaker() as db:
            again = await requests.decide(app, await db.get(User, oid), rid, True)
        seen.append(again.status)  # a second answer meanwhile gets it back unchanged
        return {"ok": True}

    requests.register(CALL, peek, rec.is_stale)
    r = await c.post(f"{URL}/{rid}/decision", json={"approve": True})
    assert r.json()["status"] == "approved" and r.json()["result"] == {"ok": True}
    assert seen == ["approving", "approving"]
    await c.aclose()


async def test_an_interrupted_approval_ends_failed_and_never_runs(app, rec):
    c, oid, pid, token, _plain = await _world(app)
    stuck = await _request(app, token, pid)
    recent = await _request(app, token, pid)
    async with app.state.sessionmaker() as db:
        for rid, ago in ((stuck, timedelta(minutes=16)), (recent, timedelta(minutes=1))):
            row = await db.get(TokenRequest, rid)
            row.status, row.decided_at = "approving", datetime.now(UTC) - ago
        await db.commit()
    every = {x["id"]: x for x in (await c.get(f"{URL}?status=all")).json()["requests"]}
    assert every[stuck]["status"] == "failed"
    assert every[stuck]["error"] == "This request was interrupted. Ask again."
    assert every[recent]["status"] == "approving"
    r = await c.post(f"{URL}/{stuck}/decision", json={"approve": True})
    assert r.json()["status"] == "failed"
    r = await c.post(f"{URL}/{recent}/decision", json={"approve": True})
    assert r.json()["status"] == "approving"
    # on decide alone, too
    async with app.state.sessionmaker() as db:
        row = await db.get(TokenRequest, recent)
        row.decided_at = datetime.now(UTC) - timedelta(minutes=20)
        await db.commit()
        owner = await db.get(User, oid)
    assert (await requests.decide(app, owner, recent, True)).status == "failed"
    assert rec.calls == []
    await c.aclose()


async def test_an_executor_that_raises_after_committing_leaves_failed(app, rec):
    c, _oid, pid, token, _plain = await _world(app)
    rid = await _request(app, token, pid)

    async def half(app_, owner, project, pin, payload):
        async with app.state.sessionmaker() as db:
            row = await db.get(Project, project.id)
            row.title = "Changed by the executor"
            await db.commit()
        raise RuntimeError("after its commit")

    requests.register(CALL, half, rec.is_stale)
    r = await c.post(f"{URL}/{rid}/decision", json={"approve": True})
    assert r.json()["status"] == "failed" and r.json()["error"] == FAILED
    assert (await _row(app, rid)).status == "failed"
    await c.aclose()


async def test_a_request_whose_agent_isnt_the_owners_is_not_found(app, rec):
    c, _oid, pid, token, _plain = await _world(app)
    _other, _other_id, other_pid, *_ = await _world(app)
    rid = await _request(app, token, pid)
    async with app.state.sessionmaker() as db:
        row = await db.get(TokenRequest, rid)
        row.project_id = other_pid  # never made this way; decide must not trust it
        await db.commit()
    r = await c.post(f"{URL}/{rid}/decision", json={"approve": True})
    assert r.status_code == 404 and r.json() == {"detail": requests.NOT_FOUND}
    assert rec.calls == [] and (await _row(app, rid)).status == "pending"
    await c.aclose()
    await _other.aclose()
