"""Build from your own AI tool, plan 3 task 5: approvals answered in the firm's own app. A use token
with `approve` answers the approval cards of the AI employee tasks it started, sending back the
card's fingerprint; pay, delete, browser and never-approved actions stay in Zerolag."""

# ruff: noqa: F401, F811

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select, update
from test_account_mcp import running, session
from test_assistant_brain import PLAN, Script, use
from test_employees import SEND, _connect_gmail, _employee, gmail
from test_memory_jobs import FINAL
from test_outside_keys import _signed_in, _user_id
from test_outside_routes import _auth
from test_outside_tasks import _task, _until, running_app, settings

from zerolag.assistant.models import AssistantJob, AssistantStep
from zerolag.autonomy import collect
from zerolag.connections import approvals as svc
from zerolag.connections.models import Approval, ApprovalItem
from zerolag.outside import intake, keys, tokens
from zerolag.outside import tasks as ot
from zerolag.outside.models import PersonalToken, TokenEvent

OWNER = "owner@example.com"
SENDS = {"app": "gmail", "action": SEND, "args": {"to": "asha@client.com", "body": "Overdue."}}
APPROVER = "asha@firm.com"
VIA = "Billing app · asha@firm.com"
IN_ZEROLAG = "This one is answered in Zerolag."
CHANGED = "This action changed. Show it again before deciding."
ALREADY = "This one was already answered."
NOT_FOUND = "That approval wasn't found."
NO_APPROVE = "This token needs the approve permission for that."


def _decision_url(approval_id: str) -> str:
    return f"/v1/approvals/{approval_id}/decision"


async def _token(app, owner: str, project_id: str, *, approve=True, name="Billing app"):
    async with app.state.sessionmaker() as db:
        token, plaintext = await tokens.create(
            db,
            owner,
            name=name,
            permissions=["use", "approve"] if approve else ["use"],
            all_agents=False,
            project_ids=[project_id],
            daily_cap_usd=Decimal("5.00"),
            confirm_risky=True,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        await db.commit()
    return token, plaintext


async def _approved_before(app, owner: str, agent_id: str, action: str = SEND) -> None:
    """An earlier card of this agent's for the same app action, approved in the Studio."""
    async with app.state.sessionmaker() as db:
        earlier = await svc.create(
            db,
            owner_id=owner,
            agent_id=agent_id,
            token_id=None,
            summary="Earlier",
            items=[svc.ItemIn("gmail", action, "send", {"to": "old@client.com"})],
            settings=app.state.settings,
        )
        await svc.decide(db, owner, earlier.id, approve=True, settings=app.state.settings)
        await db.commit()


async def _setup(app, *, before=True):
    """(studio client, owner id, employee, token, plaintext)."""
    c = await _signed_in(app, OWNER)
    owner = await _user_id(app, OWNER)
    await _connect_gmail(app, owner)
    employee = await _employee(app, owner)
    if before:
        await _approved_before(app, owner, employee.project_id)
    token, plaintext = await _token(app, owner, employee.project_id)
    return c, owner, employee, token, plaintext


async def _waiting(app, employee, token):
    """A task the token started, waiting on its send card: (task, its view)."""
    Script(app, [PLAN], [use("app_run", SENDS, 1)], [use("final_answer", {"text": "Sent."}, 2)])
    task = await intake.start(app, employee, token, {"input": "Remind Asha."}, None)
    task = await _until(app, task.id, "waiting")
    return task, await ot.view(app, task)


async def _approval(app, approval_id: str) -> Approval:
    async with app.state.sessionmaker() as db:
        found = await db.get(Approval, approval_id)
    assert found is not None
    return found


async def _may(app, approval_id: str, token: PersonalToken) -> str | None:
    async with app.state.sessionmaker() as db:
        approval = await db.get(Approval, approval_id)
        return await svc.token_may_decide(db, approval, token, settings=app.state.settings)


def _body(view: dict, approve: bool = True, **over) -> dict:
    card = view["approval"]
    return {"approve": approve, "fingerprint": card["fingerprint"], "approver": APPROVER, **over}


async def test_the_app_sees_the_card_and_approves_exactly_what_it_showed(
    running_app, client, gmail
):
    app = running_app
    c, _owner, employee, token, plaintext = await _setup(app)
    try:
        task, view = await _waiting(app, employee, token)
        # The agent can never approve: the call is none of its tools.
        model = app.state.assistant_model_caller.__self__
        assert model.tools and all("decide_approval" not in names for names in model.tools)
        card = view["approval"]
        approval = await _approval(app, card["id"])
        assert card["fingerprint"] == svc.fingerprint(approval)
        assert card["answerable"] is True and card["title"] == approval.summary
        (item,) = card["items"]
        assert (item["app"], item["action"], item["risk"]) == ("gmail", SEND, "send")
        assert item["args"] == {"untrusted": True, "data": SENDS["args"]}
        assert set(item) == {"id", "app", "action", "risk", "label", "args"}

        # Review Focus 3: a card changed after the app fetched it is refused; nothing runs.
        wrong = _body(view, fingerprint="0" * 64)
        r = await client.post(_decision_url(card["id"]), json=wrong, headers=_auth(plaintext))
        assert (r.status_code, r.json()["detail"]) == (409, CHANGED)
        assert (await _approval(app, card["id"])).status == "pending"
        assert [c_[2] for c_ in gmail.calls] == []
        # No edits and no "always allow" from a token.
        for extra in ({"edits": {}}, {"always_allow": [item["id"]]}, {"selected": []}):
            r = await client.post(
                _decision_url(card["id"]), json=_body(view, **extra), headers=_auth(plaintext)
            )
            assert r.status_code == 422, r.text
        for approver in ("", " ", "x" * 121, 5):
            r = await client.post(
                _decision_url(card["id"]),
                json=_body(view, approver=approver),
                headers=_auth(plaintext),
            )
            assert r.status_code == 422, r.text

        r = await client.post(_decision_url(card["id"]), json=_body(view), headers=_auth(plaintext))
        assert r.status_code == 200, r.text
        assert r.json()["status"] in ("approved", "done")
        assert r.json()["decided_via"] == {"untrusted": True, "data": VIA}
        done = await _until(app, task.id, "succeeded")
        assert [c_[2] for c_ in gmail.calls] == [SEND]
        decided = await _approval(app, card["id"])
        assert decided.decided_via == VIA and not decided.edited
        assert (await ot.view(app, done))["approval"] is None

        # First answer wins: the app again is a 409; the Studio's is today's no-op.
        r = await client.post(_decision_url(card["id"]), json=_body(view), headers=_auth(plaintext))
        assert (r.status_code, r.json()["detail"]) == (409, ALREADY)
        r = await c.post(f"/api/approvals/{card['id']}/decision", json={"approve": False})
        assert r.status_code == 200 and r.json()["status"] in ("approved", "done")
        shown = (await c.get(f"/api/approvals/{card['id']}")).json()
        assert shown["decided_via"] == VIA
        async with app.state.sessionmaker() as db:
            calls = (
                await db.scalars(
                    select(TokenEvent.outcome).where(
                        TokenEvent.token_id == token.id, TokenEvent.call == "decide_approval"
                    )
                )
            ).all()
        assert "done" in calls and "refused" in calls
    finally:
        await c.aclose()


async def test_pay_delete_browser_and_new_actions_stay_in_zerolag(running_app, client, gmail):
    app = running_app
    c, owner, employee, token, plaintext = await _setup(app, before=False)
    try:
        task, view = await _waiting(app, employee, token)
        card = view["approval"]
        # Never approved for this agent before: answered in Zerolag.
        assert card["answerable"] is False
        r = await client.post(_decision_url(card["id"]), json=_body(view), headers=_auth(plaintext))
        assert (r.status_code, r.json()["detail"]) == (403, IN_ZEROLAG)
        await _approved_before(app, owner, employee.project_id)
        assert await _may(app, card["id"], token) is None
        for change in ({"risk": "pay"}, {"risk": "delete"}, {"app": "browser"}):
            async with app.state.sessionmaker() as db:
                await db.execute(
                    update(ApprovalItem)
                    .where(ApprovalItem.approval_id == card["id"])
                    .values(**change)
                )
                await db.commit()
            assert await _may(app, card["id"], token) == IN_ZEROLAG, change
            again = await ot.view(app, await _task(app, task.id))
            assert again["approval"]["answerable"] is False
            r = await client.post(
                _decision_url(card["id"]),
                json=_body(again),
                headers=_auth(plaintext),
            )
            assert (r.status_code, r.json()["detail"]) == (403, IN_ZEROLAG), change
            async with app.state.sessionmaker() as db:
                await db.execute(
                    update(ApprovalItem)
                    .where(ApprovalItem.approval_id == card["id"])
                    .values(risk="send", app="gmail")
                )
                await db.commit()
        # The Studio answers first: the app hears it was already answered.
        r = await c.post(f"/api/approvals/{card['id']}/decision", json={"approve": False})
        assert r.status_code == 200 and r.json()["status"] == "rejected"
        assert r.json()["decided_via"] is None
        r = await client.post(_decision_url(card["id"]), json=_body(view), headers=_auth(plaintext))
        assert (r.status_code, r.json()["detail"]) == (409, ALREADY)
        assert (await _approval(app, card["id"])).decided_via is None
        await _until(app, task.id, "succeeded")
        assert gmail.calls == []
    finally:
        await c.aclose()


async def test_only_the_token_that_started_it_with_approve_answers(running_app, client, gmail):
    app = running_app
    c, owner, employee, token, plaintext = await _setup(app)
    try:
        task, view = await _waiting(app, employee, token)
        card = view["approval"]
        url = _decision_url(card["id"])
        other, other_plain = await _token(app, owner, employee.project_id, name="Other app")
        r = await client.post(url, json=_body(view), headers=_auth(other_plain))
        assert (r.status_code, r.json()["detail"]) == (404, NOT_FOUND)
        assert await _may(app, card["id"], other) == NOT_FOUND
        _u, use_only = await _token(app, owner, employee.project_id, approve=False)
        r = await client.post(url, json=_body(view), headers=_auth(use_only))
        assert (r.status_code, r.json()["detail"]) == (403, NO_APPROVE)
        assert await _may(app, card["id"], _u) == NO_APPROVE
        assert await _may(app, card["id"], token) is None
        # A card another job (a routine's) shares stays in Zerolag.
        async with app.state.sessionmaker() as db:
            job = await db.get(AssistantJob, (await _task(app, task.id)).job_id)
            columns = {c_.key: getattr(job, c_.key) for c_ in AssistantJob.__table__.columns}
            routine = AssistantJob(**{**columns, "id": "asj_routine", "outside": False})
            db.add(routine)
            await db.flush()
            shared = AssistantStep(
                job_id=routine.id, seq=1, kind="tool", name="app_run", approval_id=card["id"]
            )
            db.add(shared)
            await db.commit()
        assert await _may(app, card["id"], token) == NOT_FOUND
        async with app.state.sessionmaker() as db:
            await db.delete(await db.get(AssistantStep, shared.id))
            await db.delete(await db.get(AssistantJob, "asj_routine"))
            await db.commit()
        assert await _may(app, card["id"], token) is None
        # Revoking the token returns the card to the Approvals page at once.
        async with app.state.sessionmaker() as db:
            await tokens.revoke(db, app.state.settings, owner, token.id)
            await db.commit()
        assert await _may(app, card["id"], token) is not None
        assert (await ot.view(app, await _task(app, task.id)))["approval"]["answerable"] is False
        r = await client.post(url, json=_body(view), headers=_auth(plaintext))
        assert r.status_code == 401
        listed = (await c.get("/api/approvals")).json()["approvals"]
        assert [a["id"] for a in listed] == [card["id"]]
        r = await c.post(f"/api/approvals/{card['id']}/decision", json={"approve": False})
        assert r.status_code == 200 and r.json()["status"] == "rejected"
    finally:
        await c.aclose()


async def test_the_employee_address_takes_a_decline_and_level_8_counts_it(
    running_app, client, gmail
):
    app = running_app
    c, owner, employee, token, plaintext = await _setup(app)
    try:
        async with app.state.sessionmaker() as db:
            await keys.enable(db, owner, employee.project_id, app.state.settings)
            employee = await keys.owned_employee(db, owner, employee.project_id)
            await db.commit()
        base = f"/employees/{employee.slug}"
        task, view = await _waiting(app, employee, token)
        got = (await client.get(f"{base}/v1/tasks/{task.id}", headers=_auth(plaintext))).json()
        assert got["approval"] == view["approval"] and got["approval"]["answerable"] is True
        url = f"{base}/v1/approvals/{view['approval']['id']}/decision"
        r = await client.post(url, json=_body(view, edits={}), headers=_auth(plaintext))
        assert r.status_code == 422
        r = await client.post(url, json=_body(view, approve=False), headers=_auth(plaintext))
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "rejected"
        done = await _until(app, task.id, "succeeded")
        decided = await _approval(app, view["approval"]["id"])
        assert decided.decided_via == VIA
        async with app.state.sessionmaker() as db:
            job = await db.get(AssistantJob, done.job_id)
            assert await collect.refused_in(db, job) == 1  # a decline is a bad sign, as today
            calls = (
                await db.scalars(
                    select(TokenEvent.call).where(
                        TokenEvent.token_id == token.id, TokenEvent.outcome == "done"
                    )
                )
            ).all()
        assert "decide_approval" in calls
        assert gmail.calls == []
    finally:
        await c.aclose()


async def test_the_mcp_tool_answers_for_a_token_with_approve(running, gmail):
    app = running
    c, owner, employee, token, plaintext = await _setup(app)
    try:
        _u, use_only = await _token(app, owner, employee.project_id, approve=False)
        async with session(app, use_only) as mcp:
            names = {t.name for t in (await mcp.list_tools()).tools}
            assert "decide_approval" not in names
        task, _view = await _waiting(app, employee, token)
        async with session(app, plaintext) as mcp:
            names = {t.name for t in (await mcp.list_tools()).tools}
            assert "decide_approval" in names
            got = await mcp.call_tool("get_task", {"task_id": task.id})
            card = got.structured_content["approval"]
            assert card["answerable"] is True
            r = await mcp.call_tool(
                "decide_approval",
                {
                    "approval_id": card["id"],
                    "approve": True,
                    "fingerprint": card["fingerprint"],
                    "approver": APPROVER,
                },
            )
            assert not r.is_error, r.content
        await _until(app, task.id, "succeeded")
        loop = asyncio.get_running_loop()
        end = loop.time() + 10
        while [c_[2] for c_ in gmail.calls] != [SEND]:
            assert loop.time() < end, gmail.calls
            await asyncio.sleep(0.05)
        assert (await _approval(app, card["id"])).decided_via == VIA
    finally:
        await c.aclose()


def test_fingerprint_covers_each_item_in_order():
    def item(i: str, n: int, digest: str) -> ApprovalItem:
        return ApprovalItem(id=i, position=n, app="gmail", action=SEND, args_sha256=digest)

    one = Approval(id="apr_1")
    one.items = [item("a", 0, "h1"), item("b", 1, "h2")]
    same = Approval(id="apr_1")
    same.items = [item("b", 1, "h2"), item("a", 0, "h1")]
    other = Approval(id="apr_1")
    other.items = [item("a", 0, "h1"), item("b", 1, "h3")]
    assert svc.fingerprint(one) == svc.fingerprint(same)
    assert svc.fingerprint(one) != svc.fingerprint(other)
    assert len(svc.fingerprint(one)) == 64
