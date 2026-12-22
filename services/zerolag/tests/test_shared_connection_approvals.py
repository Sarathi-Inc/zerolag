"""Level 10 plan 4, Task 4: actions on a shared connection go to its approver.

Priya shares her Gmail with the organisation at `act`. When Rahul's AI employee sends with it,
the card is pinned to her connection and goes to the share's approver (the named one, else
Priya). Rahul waits and sees the result; he can't answer it, in Zerolag or with a token. No
"always allow", no decline-reason memory. The executor runs the pinned connection as Priya,
after reading the share again; a withdraw, a level drop or someone leaving stops it.
"""

# ruff: noqa: F401, F811  (fixtures shared with the Task 3 tests)

from decimal import Decimal

import pytest
from sqlalchemy import delete, select, update
from test_personal_tokens import _make
from test_shared_connections import (
    CREATE_DRAFT,
    DOESNT_ALLOW,
    FETCH,
    NOT_ALLOWED,
    SEND,
    _agent,
    _approvals,
    _calls,
    _client,
    _connect,
    _run,
    _share,
    _token,
    _tool,
    fake,
    people,
    settings,
    team,
)

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantJob, AssistantStep, AssistantThread
from zerolag.builder.models import Project
from zerolag.connections import approvals
from zerolag.connections.approvals import ApprovalError, ItemIn
from zerolag.connections.executor import run_approved
from zerolag.connections.models import Approval, StandingPermission
from zerolag.connections.service import NOT_CONNECTED
from zerolag.memory import store as memory_store
from zerolag.orgs import service as orgs
from zerolag.orgs import shares
from zerolag.orgs.models import Share
from zerolag.outside.models import FROM_OUTSIDE, EmployeeTask

SOMEONE_ELSE = "Someone else approves actions on this connection."
NO_ALWAYS = "Actions on a shared connection can't be always allowed."


async def _employee_token(app, person: str) -> tuple[str, str]:
    """(token, agent id): one of the person's own AI employees, allowed Gmail."""
    agent = await _agent(app, person, {"gmail": None})
    return await _token(app, person, "employee", agent_id=agent), agent


async def _join(app, admin_id: str, email: str, people) -> tuple:
    """Someone new in the admin's organisation: (their client, their id)."""
    c, uid = await people(email)
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, admin_id), await db.get(User, uid)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()
    return c, uid


async def _send(app, plain: str, to="a@b.test") -> str:
    out = await _run(app, plain, SEND, {"recipient_email": to, "body": "hi"})
    assert out["status"] == "approval_required", out
    return out["approval_id"]


async def _card(app, approval_id: str) -> Approval:
    async with app.state.sessionmaker() as db:
        return await db.get(Approval, approval_id)


async def _waiting_job(app, person: str, agent: str, approval_id: str) -> str:
    """A job of the person's waiting on the card (no workflow behind it)."""
    async with app.state.sessionmaker() as db:
        # a hand-off thread: one chat thread per person and agent may exist already
        thread = AssistantThread(owner_id=person, agent_id=agent, handoff=True)
        db.add(thread)
        await db.flush()
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=person,
            agent_id=agent,
            kind="employee",
            model="m",
            status="waiting",
            max_steps=5,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json="x",
        )
        db.add(job)
        await db.flush()
        db.add(
            AssistantStep(
                job_id=job.id, seq=1, kind="tool", name="app_run", approval_id=approval_id
            )
        )
        await db.commit()
        return job.id


async def test_card_goes_to_named_approver_else_owner(app, fake, team, people):
    priya_c, priya = team["priya"]
    rahul_c, rahul = team["rahul"]
    sam_c, _ = team["sam"]
    asha_c, asha = await _join(app, priya, "asha@x.io", people)
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    plain, _agent_id = await _employee_token(app, rahul)
    first = await _card(app, await _send(app, plain))
    assert (first.owner_id, first.connection_id, first.approver_id) == (rahul, conn.id, priya)
    # The share names Asha: the waiting card and the next one are hers to answer.
    await _share(app, priya, conn.id, "act", approver_id=asha)
    assert (await _card(app, first.id)).approver_id == asha
    second = await _card(app, await _send(app, plain, "c@d.test"))
    assert (second.connection_id, second.approver_id) == (conn.id, asha)
    # A draft on a shared connection asks Rahul himself (pinned, nobody else answers it).
    out = await _run(app, plain, CREATE_DRAFT, {"to": "a@b.test"})
    assert out["status"] == "approval_required"
    draft = await _card(app, out["approval_id"])
    assert (draft.connection_id, draft.approver_id) == (conn.id, None)
    assert fake.calls == []
    # Each sees what is theirs: the approver the card they answer, with who asked.
    assert (await priya_c.get("/api/approvals")).json()["approvals"] == []
    listed = (await asha_c.get("/api/approvals")).json()["approvals"]
    assert {a["id"] for a in listed} == {first.id, second.id}
    view = next(a for a in listed if a["id"] == first.id)
    assert view["can_decide"] is True
    assert view["shared_connection"] == {
        "app": "gmail",
        "label": "Gmail",
        "owner_email": "priya@x.io",
        "approver_email": "asha@x.io",
        "requester_email": "rahul@x.io",
    }
    # Rahul sees his three cards, waiting on someone else for two of them.
    mine = {a["id"]: a for a in (await rahul_c.get("/api/approvals")).json()["approvals"]}
    assert set(mine) == {first.id, second.id, draft.id}
    assert mine[first.id]["can_decide"] is False
    assert mine[second.id]["shared_connection"]["approver_email"] == "asha@x.io"
    assert mine[draft.id]["can_decide"] is True
    # The waiting line reaches the agent too.
    status = await _tool(app, plain, "approval_status", {"approval_id": second.id})
    assert status["result"]["message"] == "Waiting for asha@x.io to approve."
    # A stranger sees nothing.
    assert (await sam_c.get(f"/api/approvals/{first.id}")).status_code == 404
    assert (await sam_c.get("/api/approvals")).json()["approvals"] == []


async def test_requester_cannot_decide_shared_card_studio_or_token(app, fake, team):
    priya_c, priya = team["priya"]
    rahul_c, rahul = team["rahul"]
    sam_c, _ = team["sam"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    plain, _agent_id = await _employee_token(app, rahul)
    card_id = await _send(app, plain)
    r = await rahul_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code == 403 and r.json()["detail"] == SOMEONE_ELSE
    r = await sam_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code == 404
    # Rahul's personal token with `approve` can't answer it either.
    token, _ = await _make(app, rahul, permissions=["read", "use", "approve"])
    async with app.state.sessionmaker() as db:
        card = await db.get(Approval, card_id)
        await db.refresh(card, ["items"])
        assert await approvals.token_may_decide(db, card, token) == SOMEONE_ELSE
        with pytest.raises(ApprovalError) as err:
            await approvals.token_decide(
                db,
                token,
                card_id,
                approve=True,
                given_fingerprint=approvals.fingerprint(card),
                approver="Rahul",
            )
        assert str(err.value) == SOMEONE_ELSE
        await db.rollback()
    assert (await _card(app, card_id)).status == "pending" and fake.calls == []
    # Priya answers it.
    r = await priya_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code == 200, r.text
    assert fake.calls == [(priya, "gmail", SEND, {"recipient_email": "a@b.test", "body": "hi"})]


async def test_always_allow_refused_on_shared(app, fake, team):
    priya_c, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    plain, _agent_id = await _employee_token(app, rahul)
    card_id = await _send(app, plain)
    view = (await priya_c.get(f"/api/approvals/{card_id}")).json()
    (item,) = view["items"]
    assert item["always_allow_options"] == []
    assert item["args"] == {"recipient_email": "a@b.test", "body": "hi"}  # the approver sees
    r = await priya_c.post(
        f"/api/approvals/{card_id}/decision",
        json={"approve": True, "always_allow": [item["id"]]},
    )
    assert r.status_code == 400 and r.json()["detail"] == NO_ALWAYS
    assert (await _card(app, card_id)).status == "pending"
    # The service refuses too, for the requester as for anyone.
    async with app.state.sessionmaker() as db:
        with pytest.raises(ApprovalError) as err:
            await approvals.grant_rule(db, rahul, item["id"], settings=app.state.settings)
        assert str(err.value) == NO_ALWAYS
        assert (await db.scalars(select(StandingPermission))).all() == []
    assert fake.calls == []


async def test_approver_without_agent_reach_can_decide(app, fake, team, people):
    priya_c, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    # Rahul's own AI employee: Priya doesn't reach it, but sees its name on the card.
    plain, _agent_id = await _employee_token(app, rahul)
    card_id = await _send(app, plain)
    view = (await priya_c.get(f"/api/approvals/{card_id}")).json()
    assert view["agent_name"] == "Mail helper"
    r = await priya_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code == 200, r.text
    assert r.json()["agent_name"] == "Mail helper"
    assert len(fake.calls) == 1
    # The requester's reach is checked: a card from an AI employee Rahul no longer reaches
    # (Asha's, never shared with him) expires instead of running.
    _, asha = await _join(app, priya, "asha@x.io", people)
    async with app.state.sessionmaker() as db:
        p = Project(owner_id=asha, title="Asha's helper", prompt="", status="ready")
        db.add(p)
        await db.flush()
        card = await approvals.create(
            db,
            owner_id=rahul,
            agent_id=p.id,
            token_id=None,
            summary="Send",
            items=[ItemIn("gmail", SEND, "send", {"recipient_email": "z@z.test"}, "Send")],
            settings=app.state.settings,
            connection_id=conn.id,
            approver_id=priya,
        )
        await db.commit()
    r = await priya_c.post(f"/api/approvals/{card.id}/decision", json={"approve": True})
    assert r.status_code == 409
    assert (await _card(app, card.id)).status == "expired"
    assert len(fake.calls) == 1


async def test_executor_rechecks_share_and_runs_as_owner(app, fake, team):
    priya_c, priya = team["priya"]
    rahul_c, rahul = team["rahul"]
    conn = await _connect(app, priya)
    share_id = await _share(app, priya, conn.id, "act")
    fake.results[("gmail", SEND)] = {"sent": True, "id": "msg-77"}
    plain, agent = await _employee_token(app, rahul)
    card_id = await _send(app, plain)
    # Rahul connects his own Gmail meanwhile: the card still runs on the pinned connection.
    await _connect(app, rahul)
    r = await priya_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code == 200, r.text
    assert fake.calls == [(priya, "gmail", SEND, {"recipient_email": "a@b.test", "body": "hi"})]
    card = await _card(app, card_id)
    assert card.status == "done" and card.items[0].status == "ok"
    (call,) = [c for c in await _calls(app) if c.outcome == "ok"]
    assert (call.owner_id, call.connection_id, call.connection_owner_id) == (rahul, conn.id, priya)
    # Rahul's agent sees the result, and so does Rahul; the approver sees the arguments only.
    status = await _tool(app, plain, "approval_status", {"approval_id": card_id})
    assert status["result"]["items"][0]["status"] == "ok"
    mine = (await rahul_c.get(f"/api/approvals/{card_id}")).json()
    assert mine["items"][0]["result"] == {"sent": True, "id": "msg-77"}
    theirs = (await priya_c.get(f"/api/approvals/{card_id}")).json()
    assert "result" not in theirs["items"][0]
    assert theirs["items"][0]["args"] == {"recipient_email": "a@b.test", "body": "hi"}
    assert "msg-77" not in (await priya_c.get(f"/api/approvals/{card_id}")).text
    assert "msg-77" not in (await priya_c.get("/api/approvals?status=all")).text
    # The share gone (without the withdraw's clean-up): an approved card fails closed.
    async with app.state.sessionmaker() as db:
        other = await approvals.create(
            db,
            owner_id=rahul,
            agent_id=agent,
            token_id=None,
            summary="Send",
            items=[ItemIn("gmail", SEND, "send", {"recipient_email": "q@q.test"}, "Send")],
            settings=app.state.settings,
            connection_id=conn.id,
            approver_id=priya,
        )
        await db.execute(delete(Share).where(Share.id == share_id))
        await db.commit()
    r = await priya_c.post(f"/api/approvals/{other.id}/decision", json={"approve": True})
    assert r.status_code == 200, r.text
    item = (await _card(app, other.id)).items[0]
    assert (item.status, item.error) == ("error", NOT_CONNECTED)
    assert len(fake.calls) == 1


async def test_level_drop_after_card_refuses_run(app, fake, team):
    priya_c, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    plain, _agent_id = await _employee_token(app, rahul)
    card_id = await _send(app, plain)
    # The same share, now read only, without the share change's clean-up (which expires the
    # card): the run itself still refuses.
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(Share)
            .where(Share.kind == "connection", Share.thing_id == conn.id)
            .values(level="read")
        )
        await db.commit()
    r = await priya_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code == 200, r.text
    item = (await _card(app, card_id)).items[0]
    assert (item.status, item.error) == ("error", DOESNT_ALLOW)
    assert fake.calls == []


async def test_withdraw_expires_cards_and_stops_jobs(kdb, app, fake, team, people):
    priya_c, priya = team["priya"]
    _, rahul = team["rahul"]
    _, asha = await _join(app, priya, "asha@x.io", people)
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    plain, agent = await _employee_token(app, rahul)
    card_id = await _send(app, plain)
    job_id = await _waiting_job(app, rahul, agent, card_id)
    # A card of Rahul's on his own Slack is left alone.
    async with app.state.sessionmaker() as db:
        own = await approvals.create(
            db,
            owner_id=rahul,
            agent_id=agent,
            token_id=None,
            summary="Post",
            items=[ItemIn("slack", "SLACK_SEND_MESSAGE", "send", {"text": "hi"}, "Post")],
            settings=app.state.settings,
        )
        await db.commit()
    r = await priya_c.put(f"/api/connections/{conn.id}/shares", json={"audience": "only_me"})
    assert r.status_code == 200, r.text
    assert (await _card(app, card_id)).status == "expired"
    async with app.state.sessionmaker() as db:
        assert (await db.get(AssistantJob, job_id)).stop_requested is True
    assert (await _card(app, own.id)).status == "pending"
    # Rahul leaving the organisation does the same.
    await _share(app, priya, conn.id, "act")
    again = await _send(app, plain, "e@f.test")
    async with app.state.sessionmaker() as db:
        await orgs.remove_member(db, await db.get(User, priya), rahul)
        await db.commit()
    assert (await _card(app, again)).status == "expired"
    # The named approver leaving sends the cards to the owner.
    _, tom = await _join(app, priya, "tom@x.io", people)
    tom_plain, _ = await _employee_token(app, tom)
    await _share(app, priya, conn.id, "act", approver_id=asha)
    routed = await _send(app, tom_plain)
    assert (await _card(app, routed)).approver_id == asha
    async with app.state.sessionmaker() as db:
        await orgs.remove_member(db, await db.get(User, priya), asha)
        await db.commit()
    card = await _card(app, routed)
    assert (card.status, card.approver_id) == ("pending", priya)
    assert fake.calls == []


async def test_decline_writes_no_memory(app, fake, team, monkeypatch):
    priya_c, priya = team["priya"]
    rahul_c, rahul = team["rahul"]
    saved: list[str] = []

    async def save(db, app_, **kw):
        saved.append(kw["owner_id"])
        raise memory_store.Refused("test")

    monkeypatch.setattr(memory_store, "save", save)
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    plain, agent = await _employee_token(app, rahul)
    reason = {"approve": False, "reason": "Never email them."}
    # Priya declines Rahul's send with a reason: nobody's memory hears of it.
    card_id = await _send(app, plain)
    await _waiting_job(app, rahul, agent, card_id)
    r = await priya_c.post(f"/api/approvals/{card_id}/decision", json=reason)
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert r.json()["remembers"] is False
    # Rahul declining his own draft card on the shared connection: nothing either.
    out = await _run(app, plain, CREATE_DRAFT, {"to": "a@b.test"})
    await _waiting_job(app, rahul, agent, out["approval_id"])
    r = await rahul_c.post(f"/api/approvals/{out['approval_id']}/decision", json=reason)
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    async with app.state.sessionmaker() as db:
        for approval_id in (card_id, out["approval_id"]):
            got = await memory_store.propose_correction(
                db, app, owner_id=rahul, approval_id=approval_id, reason="x"
            )
            assert got is None
    assert saved == []
    # A card on his own connection still offers its reason (the hook above is reached).
    await _connect(app, rahul, "slack", "Slack")
    async with app.state.sessionmaker() as db:
        own = await approvals.create(
            db,
            owner_id=rahul,
            agent_id=agent,
            token_id=None,
            summary="Post",
            items=[ItemIn("slack", "SLACK_SEND_MESSAGE", "send", {"text": "hi"}, "Post")],
            settings=app.state.settings,
        )
        await db.commit()
    await _waiting_job(app, rahul, agent, own.id)
    r = await rahul_c.post(f"/api/approvals/{own.id}/decision", json=reason)
    assert r.status_code == 200
    assert saved == [rahul]


async def test_home_counts_for_approver(app, fake, team):
    priya_c, priya = team["priya"]
    rahul_c, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    plain, _agent_id = await _employee_token(app, rahul)
    await _send(app, plain)
    assert (await priya_c.get("/api/approvals/count")).json()["pending"] == 1
    assert (await rahul_c.get("/api/approvals/count")).json()["pending"] == 0
    needs = (await priya_c.get("/api/home")).json()["needs"]
    assert {"kind": "approvals", "count": 1, "agent_id": None, "agent_name": None} in needs
    rahul_home = (await rahul_c.get("/api/home")).json()
    assert not [n for n in rahul_home["needs"] if n["kind"] == "approvals"]


async def test_approver_never_sees_the_requesters_outside_source(app, fake, team):
    priya_c, priya = team["priya"]
    rahul_c, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    plain, agent = await _employee_token(app, rahul)
    card_id = await _send(app, plain)
    job_id = await _waiting_job(app, rahul, agent, card_id)
    token, _ = await _make(app, rahul, name="Rahul's laptop secret")
    async with app.state.sessionmaker() as db:
        db.add(EmployeeTask(owner_id=rahul, token_id=token.id, job_id=job_id, input_json="x"))
        await db.commit()
    mine = (await rahul_c.get(f"/api/approvals/{card_id}")).json()
    assert mine["source"] == FROM_OUTSIDE + "Rahul's laptop secret"
    for path in (f"/api/approvals/{card_id}", "/api/approvals"):
        text = (await priya_c.get(path)).text
        assert "laptop secret" not in text, path
    assert (await priya_c.get(f"/api/approvals/{card_id}")).json()["source"] is None


async def test_named_approver_never_answers_their_own_card(app, fake, team):
    priya_c, priya = team["priya"]
    rahul_c, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act", approver_id=rahul)
    plain, _agent_id = await _employee_token(app, rahul)
    card_id = await _send(app, plain)
    card = await _card(app, card_id)
    assert (card.connection_id, card.approver_id) == (conn.id, priya)
    status = await _tool(app, plain, "approval_status", {"approval_id": card_id})
    assert status["result"]["message"] == "Waiting for priya@x.io to approve."
    r = await rahul_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code == 403 and r.json()["detail"] == SOMEONE_ELSE
    token, _ = await _make(app, rahul, permissions=["read", "use", "approve"])
    async with app.state.sessionmaker() as db:
        card = await db.get(Approval, card_id)
        await db.refresh(card, ["items"])
        assert await approvals.token_may_decide(db, card, token) == SOMEONE_ELSE
    assert (await rahul_c.get("/api/approvals/count")).json()["pending"] == 0
    assert (await priya_c.get("/api/approvals/count")).json()["pending"] == 1
    assert fake.calls == []


async def test_changing_the_approver_reroutes_waiting_cards(app, fake, team, people):
    priya_c, priya = team["priya"]
    _, rahul = team["rahul"]
    asha_c, asha = await _join(app, priya, "asha@x.io", people)
    conn = await _connect(app, priya)
    body = {"audience": "organisation", "level": "act", "approver_id": asha}
    r = await priya_c.put(f"/api/connections/{conn.id}/shares", json=body)
    assert r.status_code == 200, r.text
    plain, _agent_id = await _employee_token(app, rahul)
    card_id = await _send(app, plain)
    assert (await _card(app, card_id)).approver_id == asha
    # Priya switches the approver to herself: the waiting card is hers now, not Asha's.
    body["approver_id"] = None
    r = await priya_c.put(f"/api/connections/{conn.id}/shares", json=body)
    assert r.status_code == 200, r.text
    assert (await _card(app, card_id)).approver_id == priya
    r = await asha_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code in (403, 404)
    assert (await asha_c.get("/api/approvals/count")).json()["pending"] == 0
    assert fake.calls == []
    # And back to Asha, through the share itself: the card follows.
    await _share(app, priya, conn.id, "act", approver_id=asha)
    assert (await _card(app, card_id)).approver_id == asha
    await _share(app, priya, conn.id, "act")
    r = await priya_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code == 200, r.text
    assert len(fake.calls) == 1


async def test_lowering_the_level_expires_cards_it_no_longer_allows(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    plain, agent = await _employee_token(app, rahul)
    send_id = await _send(app, plain)
    send_job = await _waiting_job(app, rahul, agent, send_id)
    out = await _run(app, plain, CREATE_DRAFT, {"to": "a@b.test"})
    draft_id = out["approval_id"]
    # Down to draft: the send waits no longer (and its job stops); the draft still may.
    await _share(app, priya, conn.id, "draft")
    assert (await _card(app, send_id)).status == "expired"
    async with app.state.sessionmaker() as db:
        assert (await db.get(AssistantJob, send_job)).stop_requested is True
    assert (await _card(app, draft_id)).status == "pending"
    # Down to read: the draft goes too.
    await _share(app, priya, conn.id, "read")
    assert (await _card(app, draft_id)).status == "expired"
    assert fake.calls == []


async def test_shared_employee_uses_a_third_colleagues_connection(app, fake, team, people):
    """Plan 2a meets plan 4: Rahul runs Priya's shared AI employee, and Gmail comes from
    Asha's connection shared with Rahul. The call needs the employee's own permission and the
    share's level; an act card goes to Asha's approver, never to Priya."""
    priya_c, priya = team["priya"]
    _, rahul = team["rahul"]
    asha_c, asha = await _join(app, priya, "asha@x.io", people)
    tom_c, tom = await _join(app, priya, "tom@x.io", people)
    agent = await _agent(app, priya, {"gmail": [FETCH, SEND]})
    async with app.state.sessionmaker() as db:
        org_id = (await orgs.membership(db, priya)).org_id
        await shares.share(db, await db.get(User, priya), "agent", agent, "organisation", org_id)
        await db.commit()
    conn = await _connect(app, asha)
    await _share(app, asha, conn.id, "read")
    plain = await _token(app, rahul, "employee", agent_id=agent)  # Rahul's run of it
    assert (await _run(app, plain))["ok"] is True
    assert [c[0] for c in fake.calls] == [asha]
    # The level refuses a send; the employee's permission refuses a draft at any level.
    out = await _run(app, plain, SEND, {"recipient_email": "a@b.test"})
    assert out["error"] == DOESNT_ALLOW
    await _share(app, asha, conn.id, "act", approver_id=tom)
    out = await _run(app, plain, CREATE_DRAFT, {"to": "a@b.test"})
    assert out["error"] == NOT_ALLOWED
    card_id = await _send(app, plain)
    card = await _card(app, card_id)
    assert (card.owner_id, card.connection_id, card.approver_id) == (rahul, conn.id, tom)
    assert (await priya_c.get("/api/approvals/count")).json()["pending"] == 0
    assert (await asha_c.get("/api/approvals/count")).json()["pending"] == 0
    r = await priya_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code == 404
    r = await tom_c.post(f"/api/approvals/{card_id}/decision", json={"approve": True})
    assert r.status_code == 200, r.text
    assert fake.calls[-1] == (asha, "gmail", SEND, {"recipient_email": "a@b.test", "body": "hi"})
