"""The commit gate through plan 2 approvals: the waiting loop, the screenshot route, and the
browser-only rules (no executor, no edits, no standing permissions, expiry at the deadline)."""

import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_approvals_routes import _http, _project, _user
from test_browser_loop import RESULTS, FakePage, Model, ctx_for

from zerolag.browser.gate import make_gate, wait_for_decision
from zerolag.browser.loop import DECLINED, OUT_OF_TIME, Action, Wait, run_loop
from zerolag.browser.snapshot import Element, Snapshot
from zerolag.connections import approvals as svc
from zerolag.connections.approvals import (
    MSG_BROWSER_NO_EDIT,
    MSG_BROWSER_NO_STANDING,
    ApprovalError,
    ItemIn,
)
from zerolag.connections.executor import run_approved
from zerolag.connections.models import Approval, ApprovalItem, StandingPermission

JPEG = b"\xff\xd8\xff\xe0" + b"J" * 500


@pytest.fixture(autouse=True)
def secret_key(app) -> None:
    key = SecretStr(Fernet.generate_key().decode())
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": key})


def _deadline(seconds: float = 600) -> datetime:
    return datetime.now(UTC) + timedelta(seconds=seconds)


def _gate(app, owner, agent=None, deadline=None):
    return make_gate(
        app.state.sessionmaker,
        owner_id=owner,
        agent_id=agent,
        token_id=None,
        deadline=deadline or _deadline(),
        settings=app.state.settings,
    )


async def _only_approval(app) -> tuple[Approval, ApprovalItem]:
    async with app.state.sessionmaker() as s:
        (a,) = (await s.scalars(select(Approval))).all()
        (item,) = a.items
        return a, item


async def _pending_id(app) -> str:
    for _ in range(200):
        async with app.state.sessionmaker() as s:
            found = await s.scalar(select(Approval.id).where(Approval.status == "pending"))
        if found:
            return found
        await asyncio.sleep(0.02)
    raise AssertionError("no approval was created")


async def _decide(app, owner, approval_id, approve: bool) -> None:
    async with app.state.sessionmaker() as s:
        await svc.decide(
            s, owner, approval_id, approve=approve, confirm_pay=True, settings=app.state.settings
        )
        await s.commit()


def _buy_ctx(app, owner, page, model, deadline, **kw):
    sm = app.state.sessionmaker
    return ctx_for(
        page,
        model,
        _gate(app, owner, deadline=deadline),
        wait_for_decision=partial(wait_for_decision, sm, owner, deadline=deadline, poll_s=0.05),
        **kw,
    )


async def test_gate_screenshots_first_then_creates_the_approval(app):
    c, owner = await _user(app)
    await c.aclose()
    deadline = _deadline(300)
    page = FakePage(RESULTS)
    ctx = ctx_for(page, Model())
    ctx.snapshot = Snapshot(text="", url="shop.example.com/results")
    seen_at_shot: list[int] = []

    async def shot(quality):
        async with app.state.sessionmaker() as s:
            seen_at_shot.append(len((await s.scalars(select(Approval))).all()))
        return JPEG

    page.screenshot = shot  # type: ignore[method-assign]
    buy = Element(ref=4, role="button", name="Buy now", type="submit", in_form=True)
    verdict = await _gate(app, owner, deadline=deadline)(ctx, Action(kind="click", ref=4), buy)

    assert isinstance(verdict, Wait)
    assert seen_at_shot == [0]  # the screenshot was taken before the approval existed
    a, item = await _only_approval(app)
    assert a.id == verdict.approval_id and a.status == "pending"
    assert abs((a.expires_at - deadline).total_seconds()) < 1  # the run's deadline, not 7 days
    assert (item.app, item.action, item.risk) == ("browser", "browser_commit", "pay")
    assert item.label == "click “Buy now” on shop.example.com"
    assert svc.item_args(item, app.state.settings) == {
        "host": "shop.example.com",
        "path": "/results",
        "element": "button “Buy now”",
        "kind": "click",
    }
    assert svc.item_screenshot(item, app.state.settings) == JPEG
    assert "JJJJ" not in item.screenshot_ciphertext  # encrypted at rest


async def test_a_non_commit_step_creates_nothing(app):
    c, owner = await _user(app)
    await c.aclose()
    ctx = ctx_for(FakePage(RESULTS), Model())
    ctx.snapshot = Snapshot(text="", url="shop.example.com/results")
    home = Element(ref=1, role="link", name="Home")
    verdict = await _gate(app, owner)(ctx, Action(kind="click", ref=1), home)
    assert type(verdict).__name__ == "Allow"
    async with app.state.sessionmaker() as s:
        assert (await s.scalars(select(Approval))).all() == []


async def test_approve_leads_to_the_action_performed(app):
    c, owner = await _user(app)
    await c.aclose()
    page = FakePage(RESULTS)
    model = Model(("act", {"ref": 4, "kind": "click"}), ("done", {"answer": "bought"}))
    ctx = _buy_ctx(app, owner, page, model, _deadline())

    async def approve():
        await _decide(app, owner, await _pending_id(app), True)

    result, _ = await asyncio.gather(run_loop(ctx), approve())
    assert result.status == "done"
    assert ("click", 4) in page.log
    a, item = await _only_approval(app)
    assert a.status == "done" and item.status == "ok"
    assert result.approval_ids == [a.id]


async def test_reject_tells_the_model_and_never_clicks(app):
    c, owner = await _user(app)
    await c.aclose()
    page = FakePage(RESULTS)
    model = Model(("act", {"ref": 4, "kind": "click"}), ("done", {"answer": "stopped"}))
    ctx = _buy_ctx(app, owner, page, model, _deadline())

    async def reject():
        await _decide(app, owner, await _pending_id(app), False)

    result, _ = await asyncio.gather(run_loop(ctx), reject())
    assert result.status == "done"
    assert ("click", 4) not in page.log
    assert DECLINED in model.last_user()
    a, _ = await _only_approval(app)
    assert a.status == "rejected"


async def test_the_run_ends_at_its_deadline_while_waiting(app):  # Review Focus 3
    c, owner = await _user(app)
    await c.aclose()
    minutes = 0.02  # 1.2 s
    deadline = _deadline(minutes * 60)
    page = FakePage(RESULTS)
    model = Model(("act", {"ref": 4, "kind": "click"}))
    ctx = _buy_ctx(app, owner, page, model, deadline, minutes=minutes)

    result = await asyncio.wait_for(run_loop(ctx), timeout=10)
    assert result.status == "out_of_time" and result.message == OUT_OF_TIME
    assert ("click", 4) not in page.log
    for _ in range(50):  # the poll may be cancelled by the loop's own timeout first
        a, _ = await _only_approval(app)
        if a.status != "pending" or a.expires_at <= datetime.now(UTC):
            break
        await asyncio.sleep(0.05)
    assert a.expires_at <= datetime.now(UTC)
    with pytest.raises(ApprovalError, match="expired"):  # too late to approve
        await _decide(app, owner, a.id, True)


async def test_wait_for_decision_expires_a_pending_step_at_the_deadline(app):
    c, owner = await _user(app)
    await c.aclose()
    async with app.state.sessionmaker() as s:
        a = await svc.create(
            s,
            owner_id=owner,
            agent_id=None,
            token_id=None,
            summary="s",
            items=[ItemIn("browser", "browser_commit", "write", {"host": "h"}, "l")],
            settings=app.state.settings,
            expires_at=_deadline(60),
        )
        await s.commit()
    past = datetime.now(UTC) - timedelta(seconds=1)
    assert await wait_for_decision(app.state.sessionmaker, owner, a.id, past) == "expired"
    a2, item = await _only_approval(app)
    assert a2.status == "expired" and item.status == "skipped"
    # another owner's id is never seen
    assert await wait_for_decision(app.state.sessionmaker, "usr_other", a.id, _deadline()) == (
        "expired"
    )


async def _browser_approval(app, owner, agent=None, risk="write", shot=JPEG) -> Approval:
    async with app.state.sessionmaker() as s:
        a = await svc.create(
            s,
            owner_id=owner,
            agent_id=agent,
            token_id=None,
            summary="Browser job",
            items=[
                ItemIn(
                    "browser",
                    "browser_commit",
                    risk,
                    {"host": "shop.example.com", "path": "/", "element": "b", "kind": "click"},
                    "click “Submit” on shop.example.com",
                    screenshot=shot,
                )
            ],
            settings=app.state.settings,
            expires_at=_deadline(),
        )
        await s.commit()
        return a


async def test_screenshot_route_is_owner_only_and_refuses_tokens(app):
    c, owner = await _user(app)
    other, _ = await _user(app, "b@example.com")
    a = await _browser_approval(app, owner)
    (item,) = a.items
    url = f"/api/approvals/{a.id}/items/{item.id}/screenshot"
    try:
        r = await c.get(url)
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
        assert "no-store" in r.headers["cache-control"]
        assert r.content == JPEG
        detail = (await c.get(f"/api/approvals/{a.id}")).json()
        assert detail["items"][0]["has_screenshot"] is True

        r = await other.get(url)
        assert r.status_code == 404
        assert r.json()["detail"] == "That approval wasn't found."
        for headers in ({"x-api-key": "zlm_x"}, {"Authorization": "Bearer zlm_x"}):
            r = await c.get(url, headers=headers)
            assert r.status_code == 403
            assert r.json()["detail"] == "Only you can answer approvals."
        async with _http(app) as anon:
            assert (await anon.get(url)).status_code == 401
        r = await c.get(f"/api/approvals/{a.id}/items/api_nope/screenshot")
        assert r.status_code == 404 and r.json()["detail"] == "That step has no screenshot."
    finally:
        await c.aclose()
        await other.aclose()


async def test_executor_skips_browser_items(app):
    c, owner = await _user(app)
    await c.aclose()
    a = await _browser_approval(app, owner)
    await _decide(app, owner, a.id, True)
    await run_approved(app, a.id)
    a2, item = await _only_approval(app)
    assert a2.status == "approved" and item.status == "pending"  # left for the browser run
    # the run's wait then closes it
    assert await wait_for_decision(app.state.sessionmaker, owner, a.id, _deadline()) == "approved"
    a3, item = await _only_approval(app)
    assert a3.status == "done" and item.status == "ok"


async def test_always_allow_is_refused_for_browser_steps(app):
    c, owner = await _user(app)
    agent = await _project(app, owner)
    a = await _browser_approval(app, owner, agent)
    (item,) = a.items
    try:
        r = await c.post(
            f"/api/approvals/{a.id}/decision", json={"approve": True, "always_allow": [item.id]}
        )
        assert r.status_code == 400
        assert r.json()["detail"] == MSG_BROWSER_NO_STANDING
        a2, _ = await _only_approval(app)
        assert a2.status == "pending"  # nothing half-applied
    finally:
        await c.aclose()
    async with app.state.sessionmaker() as s:
        assert (await s.scalars(select(StandingPermission))).all() == []
        # even a stray standing row never lets a browser step through
        s.add(
            StandingPermission(
                owner_id=owner,
                agent_id=agent,
                app="browser",
                action="browser_commit",
                created_at=datetime.now(UTC),
            )
        )
        await s.commit()
        assert not await svc.allowed_by_standing(
            s, owner, agent, "browser", "browser_commit", "write"
        )


async def test_edits_are_refused_for_browser_steps(app):
    c, owner = await _user(app)
    a = await _browser_approval(app, owner)
    (item,) = a.items
    try:
        r = await c.post(
            f"/api/approvals/{a.id}/decision",
            json={"approve": True, "edits": {item.id: {"host": "evil.example"}}},
        )
        assert r.status_code == 400 and r.json()["detail"] == MSG_BROWSER_NO_EDIT
    finally:
        await c.aclose()
    a2, _ = await _only_approval(app)
    assert a2.status == "pending"


async def test_identical_browser_steps_are_never_merged(app):
    c, owner = await _user(app)
    await c.aclose()
    first = await _browser_approval(app, owner)
    second = await _browser_approval(app, owner)
    assert first.id != second.id
