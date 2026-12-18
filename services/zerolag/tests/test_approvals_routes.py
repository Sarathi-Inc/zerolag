"""The /api/approvals routes, standing permissions and the expiry sweep."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_builder_loop import PW
from test_commit_before_response import ProbeOnResponse, _as, _signed_up

from zerolag.builder.models import Project
from zerolag.connections import approvals as svc
from zerolag.connections.approval_routes import MSG_STOPPED, sweep
from zerolag.connections.approvals import ItemIn
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import (
    AgentAppPermission,
    Approval,
    ApprovalItem,
    Connection,
    StandingPermission,
)
from zerolag.connections.provider import ActionInfo, AppInfo

SEND = "GMAIL_SEND_EMAIL"
SCHEMA = {
    "type": "object",
    "properties": {"to": {"type": "string", "format": "email"}, "body": {"type": "string"}},
    "required": ["to", "body"],
    "additionalProperties": False,
}


@pytest.fixture
def fake(app) -> FakeProvider:
    f = FakeProvider()
    f.apps = [AppInfo("gmail", "Gmail")]
    f.actions["gmail"] = [ActionInfo(SEND, "Send an email", SCHEMA)]
    f.results[("gmail", SEND)] = {"sent": True}
    app.state.connection_providers = {"composio": f}
    return f


@pytest.fixture(autouse=True)
def secret_key(app) -> None:
    key = SecretStr(Fernet.generate_key().decode())
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": key})


def _http(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _user(app, email="a@example.com") -> tuple[httpx.AsyncClient, str]:
    c = _http(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c, r.json()["id"]


async def _project(app, owner_id, title="Mailer") -> str:
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner_id, title=title, prompt="x")
        s.add(p)
        await s.commit()
        return p.id


async def _connect(app, owner_id, agent_id=None):
    async with app.state.sessionmaker() as s:
        s.add(Connection(owner_id=owner_id, provider="composio", app="gmail", status="active"))
        if agent_id:
            s.add(AgentAppPermission(agent_id=agent_id, app="gmail", actions=None))
        await s.commit()


async def _make(app, owner_id, agent_id, *, risk="send", to="a@b.co", n=1, args=None) -> Approval:
    items = [
        ItemIn(
            "gmail",
            SEND,
            risk,
            args or {"to": to if i == 0 else f"{i}{to}", "body": "hi"},
            f"Mail {i}",
        )
        for i in range(n)
    ]
    async with app.state.sessionmaker() as s:
        a = await svc.create(
            s,
            owner_id=owner_id,
            agent_id=agent_id,
            token_id=None,
            summary="Send mail",
            items=items,
            settings=app.state.settings,
        )
        await s.commit()
        return a


async def _approval(app, approval_id) -> Approval:
    async with app.state.sessionmaker() as s:
        return await s.get(Approval, approval_id)


async def _items(app, approval_id) -> list[ApprovalItem]:
    async with app.state.sessionmaker() as s:
        stmt = select(ApprovalItem).where(ApprovalItem.approval_id == approval_id)
        return list((await s.scalars(stmt.order_by(ApprovalItem.position))).all())


async def _settled(app, approval_id, status="done"):
    for _ in range(100):
        if (await _approval(app, approval_id)).status == status:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("approval never reached " + status)


async def test_model_tokens_cannot_answer_even_with_a_session(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner)
    a = await _make(app, owner, agent)
    try:
        for headers in ({"x-api-key": "zlm_x"}, {"Authorization": "Bearer zlm_x"}):
            for method, url in (
                ("GET", "/api/approvals"),
                ("GET", "/api/approvals/count"),
                ("GET", f"/api/approvals/{a.id}"),
                ("POST", f"/api/approvals/{a.id}/decision"),
                ("GET", f"/api/agents/{agent}/permissions"),
            ):
                r = await c.request(method, url, json={"approve": True}, headers=headers)
                assert r.status_code == 403, (method, url, headers)
                assert r.json()["detail"] == "Only you can answer approvals."
        assert (await _approval(app, a.id)).status == "pending"
        async with _http(app) as raw:  # a token alone, no cookie, is simply not signed in
            r = await raw.get("/api/approvals", headers={"Authorization": "Bearer zlm_x"})
            assert r.status_code == 403
    finally:
        await c.aclose()


async def test_list_count_detail_and_names(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner, "Mailer")
    named = await _make(app, owner, agent)
    dev = await _make(app, owner, None, to="z@b.co")
    try:
        assert (await c.get("/api/approvals/count")).json() == {"pending": 2}
        listed = (await c.get("/api/approvals")).json()["approvals"]
        names = {a["id"]: a["agent_name"] for a in listed}
        assert names == {named.id: "Mailer", dev.id: "Developer token"}
        row = next(a for a in listed if a["id"] == named.id)
        assert row["item_count"] == 1 and row["risk_counts"] == {"send": 1}
        assert "args" not in row["items"][0]
        d = (await c.get(f"/api/approvals/{named.id}")).json()
        assert d["items"][0]["args"] == {"to": "a@b.co", "body": "hi"}
        assert d["expires_at"] and d["created_at"]
        await c.post(f"/api/approvals/{named.id}/decision", json={"approve": False})
        assert (await c.get("/api/approvals/count")).json() == {"pending": 1}
        assert len((await c.get("/api/approvals?status=all")).json()["approvals"]) == 2
        assert len((await c.get("/api/approvals")).json()["approvals"]) == 1
    finally:
        await c.aclose()


async def test_owner_scoping(app, fake):
    a_client, a_owner = await _user(app, "a@example.com")
    b_client, _ = await _user(app, "b@example.com")
    agent = await _project(app, a_owner)
    a = await _make(app, a_owner, agent)
    try:
        assert (await b_client.get("/api/approvals")).json() == {"approvals": []}
        assert (await b_client.get("/api/approvals/count")).json() == {"pending": 0}
        assert (await b_client.get(f"/api/approvals/{a.id}")).status_code == 404
        r = await b_client.post(f"/api/approvals/{a.id}/decision", json={"approve": True})
        assert r.status_code == 404
        assert (await b_client.get(f"/api/agents/{agent}/permissions")).status_code == 404
        assert (await _approval(app, a.id)).status == "pending"
    finally:
        await a_client.aclose()
        await b_client.aclose()


async def test_approve_runs_once_even_when_posted_twice(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner)
    await _connect(app, owner, agent)
    a = await _make(app, owner, agent)
    try:
        url = f"/api/approvals/{a.id}/decision"
        r1, r2 = await asyncio.gather(
            c.post(url, json={"approve": True}), c.post(url, json={"approve": True})
        )
        assert r1.status_code == r2.status_code == 200
        assert r1.json()["status"] in ("approved", "done")
        await _settled(app, a.id)
        assert len(fake.calls) == 1
        again = await c.post(url, json={"approve": True})
        assert again.status_code == 200
        await asyncio.sleep(0.2)
        assert len(fake.calls) == 1
        (item,) = await _items(app, a.id)
        assert item.status == "ok"
    finally:
        await c.aclose()


async def test_reject_runs_nothing(app, fake):
    c, owner = await _user(app)
    a = await _make(app, owner, await _project(app, owner))
    try:
        r = await c.post(f"/api/approvals/{a.id}/decision", json={"approve": False})
        assert r.json()["status"] == "rejected"
        assert r.json()["items"][0]["status"] == "skipped"
        await asyncio.sleep(0.1)
        assert fake.calls == []
    finally:
        await c.aclose()


async def test_edited_send_is_validated_and_flagged(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner)
    await _connect(app, owner, agent)
    a = await _make(app, owner, agent)
    (item,) = await _items(app, a.id)
    url = f"/api/approvals/{a.id}/decision"
    try:
        bad = await c.post(url, json={"approve": True, "edits": {item.id: {"to": "nope"}}})
        assert bad.status_code == 400 and "valid" in bad.json()["detail"]
        extra = await c.post(
            url,
            json={"approve": True, "edits": {item.id: {"to": "a@b.co", "body": "x", "bcc": "e"}}},
        )
        assert extra.status_code == 400
        assert (await _approval(app, a.id)).status == "pending"
        ok = await c.post(
            url, json={"approve": True, "edits": {item.id: {"to": "new@b.co", "body": "hey"}}}
        )
        assert ok.status_code == 200 and ok.json()["edited"] is True
        assert ok.json()["items"][0]["edited"] is True
        await _settled(app, a.id)
        assert fake.calls[0][3] == {"to": "new@b.co", "body": "hey"}
    finally:
        await c.aclose()


async def test_always_allow_only_write_and_send(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner)
    await _connect(app, owner, agent)
    try:
        for risk in ("delete", "pay"):
            a = await _make(app, owner, agent, risk=risk, to=f"{risk}@b.co")
            (item,) = await _items(app, a.id)
            r = await c.post(
                f"/api/approvals/{a.id}/decision",
                json={"approve": True, "confirm_pay": True, "always_allow": [item.id]},
            )
            assert r.status_code == 400
            assert r.json()["detail"] == "Only writes and sends can be always allowed."
            assert (await _approval(app, a.id)).status == "pending"  # nothing half-applied
        pay = await _make(app, owner, agent, risk="pay", to="p@b.co")
        r = await c.post(f"/api/approvals/{pay.id}/decision", json={"approve": True})
        assert r.status_code == 400 and "Confirm the payment" in r.json()["detail"]

        # A send Zerolag can't tell the recipients of is never always allowed.
        blind = await _make(app, owner, agent)
        (item,) = await _items(app, blind.id)
        r = await c.post(
            f"/api/approvals/{blind.id}/decision",
            json={"approve": True, "always_allow": [item.id]},
        )
        assert r.status_code == 400
        assert r.json()["detail"] == (
            "This can't be always allowed, because Zerolag can't tell who it reaches."
        )

        a = await _make(app, owner, agent, args={"recipient_email": "a@acme.com"})
        (item,) = await _items(app, a.id)
        detail = (await c.get(f"/api/approvals/{a.id}")).json()
        assert detail["items"][0]["always_allow_options"] == [
            {"choice": "exact", "sentence": "Always allow emails to a@acme.com"},
            {"choice": "domain", "sentence": "Always allow emails to anyone at acme.com"},
        ]
        r = await c.post(
            f"/api/approvals/{a.id}/decision",
            json={"approve": True, "always_allow": [{"item_id": item.id, "choice": "domain"}]},
        )
        assert r.status_code == 200
        listed = (await c.get(f"/api/agents/{agent}/permissions")).json()["permissions"]
        assert [(p["app"], p["action"], p["sentence"], p["runs_7d"]) for p in listed] == [
            ("gmail", SEND, "Emails to anyone at acme.com", 0)
        ]
        rule_id = listed[0]["id"]
        gone = await c.delete(f"/api/agents/{agent}/permissions/{rule_id}")
        assert gone.status_code == 204
        assert (await c.get(f"/api/agents/{agent}/permissions")).json() == {"permissions": []}
        assert (await c.delete(f"/api/agents/{agent}/permissions/{rule_id}")).status_code == 404
        async with app.state.sessionmaker() as s:
            assert (await s.scalars(select(StandingPermission))).all() == []
    finally:
        await c.aclose()


async def test_always_allow_for_an_unselected_item_is_refused(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner)
    await _connect(app, owner, agent)
    a = await _make(app, owner, agent, n=2)
    first, second = await _items(app, a.id)
    try:
        r = await c.post(
            f"/api/approvals/{a.id}/decision",
            json={"approve": True, "selected": [first.id], "always_allow": [second.id]},
        )
        assert r.status_code == 400
        assert (await _approval(app, a.id)).status == "pending"
    finally:
        await c.aclose()


async def test_expired_is_refused_and_read_time_expires(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner)
    a = await _make(app, owner, agent)
    async with app.state.sessionmaker() as s:
        row = await s.get(Approval, a.id)
        row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await s.commit()
    try:
        assert (await c.get("/api/approvals/count")).json() == {"pending": 0}
        d = (await c.get(f"/api/approvals/{a.id}")).json()
        assert d["status"] == "expired" and d["items"][0]["status"] == "skipped"
        r = await c.post(f"/api/approvals/{a.id}/decision", json={"approve": True})
        assert r.status_code == 409 and r.json()["detail"] == "That approval expired."
    finally:
        await c.aclose()


async def test_sweep_expires_and_fails_stuck_running_items(app, fake):
    _, owner = await _user(app)
    agent = await _project(app, owner)
    stale = await _make(app, owner, agent, to="s@b.co")
    stuck = await _make(app, owner, agent, to="k@b.co")
    fresh = await _make(app, owner, agent, to="f@b.co")
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as s:
        (await s.get(Approval, stale.id)).expires_at = now - timedelta(seconds=1)
        for approval, age in ((stuck, 20), (fresh, 5)):
            row = await s.get(Approval, approval.id)
            # Decided long ago (a long batch): only the item's own start time counts.
            row.status, row.decided_at = "approved", now - timedelta(hours=2)
            await s.execute(
                ApprovalItem.__table__.update()
                .where(ApprovalItem.approval_id == approval.id)
                .values(status="running", started_at=now - timedelta(minutes=age))
            )
        await s.commit()
    await sweep(app.state.sessionmaker)
    assert (await _approval(app, stale.id)).status == "expired"
    (item,) = await _items(app, stuck.id)
    assert (item.status, item.error) == ("error", MSG_STOPPED)
    assert (await _approval(app, stuck.id)).status == "done"
    (item,) = await _items(app, fresh.id)
    assert item.status == "running"
    assert (await _approval(app, fresh.id)).status == "approved"
    assert fake.calls == []  # never re-run


async def test_decision_is_committed_before_the_response(app, fake):
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)
    owner = (await c.get("/api/auth/me")).json()["id"]
    a = await _make(app, owner, await _project(app, owner))

    async def status(_: bytes) -> str:
        async with _as(app, c) as raw:
            return (await raw.get(f"/api/approvals/{a.id}")).json()["status"]

    try:
        probed.arm("POST", f"/api/approvals/{a.id}/decision", status)
        r = await c.post(f"/api/approvals/{a.id}/decision", json={"approve": False})
        assert r.status_code == 200
        assert probed.result == "rejected"
    finally:
        await c.aclose()


async def test_executor_never_flips_a_swept_item_back(app, fake, monkeypatch):
    from zerolag.connections import executor
    from zerolag.connections import tools as app_tools

    _, owner = await _user(app)
    agent = await _project(app, owner)
    await _connect(app, owner, agent)
    a = await _make(app, owner, agent)
    async with app.state.sessionmaker() as s:
        (await s.get(Approval, a.id)).status = "approved"
        await s.commit()
    real = app_tools.execute

    async def slow(*args, **kw):
        # The sweep fails the item while the action is still in flight.
        async with app.state.sessionmaker() as s:
            await s.execute(
                ApprovalItem.__table__.update()
                .where(ApprovalItem.approval_id == a.id)
                .values(started_at=datetime.now(UTC) - timedelta(minutes=30))
            )
            await s.commit()
        await sweep(app.state.sessionmaker)
        return await real(*args, **kw)

    monkeypatch.setattr(app_tools, "execute", slow)
    await executor.run_approved(app, a.id)
    (item,) = await _items(app, a.id)
    assert (item.status, item.error) == ("error", MSG_STOPPED)
    assert item.result_json is None
    assert item.started_at is not None


# --- Delegate's OKs and the one "Always allowed" list --------------------------------------------


async def _assistant(app, owner_id) -> str:
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner_id, kind="assistant", title="Assistant", prompt="")
        s.add(p)
        await s.commit()
        return p.id


async def test_list_and_count_skip_delegate_approvals(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner, "Mailer")
    delegate = await _assistant(app, owner)
    named = await _make(app, owner, agent)
    dev = await _make(app, owner, None, to="z@b.co")
    theirs = await _make(app, owner, delegate, to="d@b.co")
    try:
        assert (await c.get("/api/approvals/count")).json() == {"pending": 2}
        for url in ("/api/approvals", "/api/approvals?status=all"):
            listed = (await c.get(url)).json()["approvals"]
            assert {a["id"] for a in listed} == {named.id, dev.id}
        # Delegate's chat still opens its own approval card.
        assert (await c.get(f"/api/approvals/{theirs.id}")).status_code == 200
    finally:
        await c.aclose()


async def _allow(app, owner_id, agent_id, action, created=None) -> None:
    async with app.state.sessionmaker() as s:
        row = StandingPermission(owner_id=owner_id, agent_id=agent_id, app="gmail", action=action)
        if created:
            row.created_at = created
        s.add(row)
        await s.commit()


async def test_permissions_lists_every_agent_including_delegate(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner, "Mailer")
    delegate = await _assistant(app, owner)
    await _allow(app, owner, agent, SEND)
    await _allow(app, owner, delegate, SEND)
    await _allow(app, owner, "prj_gone", SEND)  # its agent was deleted: not listed
    try:
        r = await c.get("/api/permissions")
        assert r.status_code == 200
        listed = r.json()["permissions"]
        assert sorted((p["agent_id"], p["agent_name"], p["app"], p["action"]) for p in listed) == (
            sorted([(agent, "Mailer", "gmail", SEND), (delegate, "Delegate", "gmail", SEND)])
        )
        assert all(p["created_at"] for p in listed)
        # revoking keeps using the per-agent route
        gone = await c.delete(f"/api/agents/{delegate}/permissions/gmail/{SEND}")
        assert gone.status_code == 204
        left = (await c.get("/api/permissions")).json()["permissions"]
        assert [p["agent_id"] for p in left] == [agent]
    finally:
        await c.aclose()


async def test_permissions_sort_by_the_shown_name(app, fake):
    c, owner = await _user(app)
    mailer = await _project(app, owner, "Mailer")
    beacon = await _project(app, owner, "Beacon")
    delegate = await _assistant(app, owner)  # stored as "Assistant", shown as "Delegate"
    for agent in (mailer, beacon, delegate):
        await _allow(app, owner, agent, SEND)
    try:
        listed = (await c.get("/api/permissions")).json()["permissions"]
        assert [p["agent_name"] for p in listed] == ["Beacon", "Delegate", "Mailer"]
    finally:
        await c.aclose()


async def test_permissions_owner_scoped(app, fake):
    a_client, a_owner = await _user(app, "a@example.com")
    b_client, _ = await _user(app, "b@example.com")
    agent = await _project(app, a_owner)
    await _allow(app, a_owner, agent, SEND)
    try:
        assert (await b_client.get("/api/permissions")).json() == {"permissions": []}
        assert len((await a_client.get("/api/permissions")).json()["permissions"]) == 1
        r = await a_client.get("/api/permissions", headers={"x-api-key": "zlm_x"})
        assert r.status_code == 403
    finally:
        await a_client.aclose()
        await b_client.aclose()


async def test_an_outside_tasks_approval_names_the_key(app, fake):
    from decimal import Decimal

    from test_employees import _employee

    from zerolag.assistant.models import AssistantJob, AssistantStep
    from zerolag.outside import keys
    from zerolag.outside.models import EmployeeTask

    c, owner = await _user(app)
    emp = await _employee(app, owner)
    outside = await _make(app, owner, emp.project_id)
    plain = await _make(app, owner, emp.project_id, to="p@b.co")
    async with app.state.sessionmaker() as s:
        key, _ = await keys.create_key(s, owner, emp.project_id, "Zapier")
        job = AssistantJob(
            thread_id=emp.chat_thread_id,
            owner_id=owner,
            agent_id=emp.project_id,
            kind="employee",
            model="m",
            status="waiting",
            max_steps=10,
            max_usd=Decimal(1),
            max_seconds=600,
            input_json="x",
        )
        s.add(job)
        await s.flush()
        s.add(
            AssistantStep(
                job_id=job.id,
                seq=1,
                kind="tool",
                name="x",
                tool_use_id="t1",
                status="done",
                approval_id=outside.id,
            )
        )
        s.add(
            EmployeeTask(
                employee_id=emp.id,
                owner_id=owner,
                key_id=key.id,
                job_id=job.id,
                input_json="x",
                limits_json={},
            )
        )
        await s.commit()
    try:
        listed = {a["id"]: a for a in (await c.get("/api/approvals")).json()["approvals"]}
        assert listed[outside.id]["source"] == "From outside · Zapier"
        assert listed[plain.id]["source"] is None
        one = (await c.get(f"/api/approvals/{outside.id}")).json()
        assert one["source"] == "From outside · Zapier"
    finally:
        await c.aclose()


async def test_auto_limit(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner)
    try:
        assert (await c.get(f"/api/agents/{agent}/auto-limit")).json() == {"limit": 200}
        bad = await c.put(f"/api/agents/{agent}/auto-limit", json={"limit": 2001})
        assert bad.status_code == 422
        assert bad.json()["detail"] == "Choose a number from 0 to 2,000."
        ok = await c.put(f"/api/agents/{agent}/auto-limit", json={"limit": 50})
        assert ok.json() == {"limit": 50}
        assert (await c.get(f"/api/agents/{agent}/auto-limit")).json() == {"limit": 50}
        assert (await c.get("/api/agents/prj_nope/auto-limit")).status_code == 404
    finally:
        await c.aclose()


async def test_old_studio_always_allow_list_of_ids_still_works(app, fake):
    c, owner = await _user(app)
    agent = await _project(app, owner)
    await _connect(app, owner, agent)
    a = await _make(app, owner, agent, args={"recipient_email": "a@acme.com"})
    (item,) = await _items(app, a.id)
    try:
        r = await c.post(
            f"/api/approvals/{a.id}/decision", json={"approve": True, "always_allow": [item.id]}
        )
        assert r.status_code == 200
        listed = (await c.get(f"/api/agents/{agent}/permissions")).json()["permissions"]
        assert [p["sentence"] for p in listed] == ["Emails to a@acme.com"]
    finally:
        await c.aclose()
