"""The approval service: create, dedupe, limits, the decision state machine, expiry,
standing permissions and encryption at rest."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from zerolag.accounts.models import User
from zerolag.config import Settings
from zerolag.connections import approvals as svc
from zerolag.connections.approvals import ApprovalError, ItemIn
from zerolag.connections.crypto import ConnectionsError
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import Approval, ApprovalItem
from zerolag.connections.provider import ActionInfo

OWNER = "usr_owner"
OTHER = "usr_other"
AGENT = "agt_1"

SEND_SCHEMA = {
    "type": "object",
    "properties": {"to": {"type": "string", "format": "email"}, "body": {"type": "string"}},
    "required": ["to", "body"],
    "additionalProperties": False,
}


@pytest.fixture
def cfg() -> Settings:
    return Settings(_env_file=None, zerolag_secret_key=Fernet.generate_key().decode())


@pytest_asyncio.fixture
async def sm(_engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    maker = async_sessionmaker(_engine, expire_on_commit=False)
    async with maker() as s:
        s.add_all(
            [
                User(id=OWNER, email="o@x.io", password_hash="x"),
                User(id=OTHER, email="p@x.io", password_hash="x"),
            ]
        )
        await s.commit()
    yield maker


def _send(to="a@b.co", body="hi") -> ItemIn:
    return ItemIn("gmail", "GMAIL_SEND_EMAIL", "send", {"to": to, "body": body}, "Email " + to)


def _mail(to="a@b.co") -> ItemIn:
    """An email with Composio's own recipient field, so "always allow" can scope it."""
    return ItemIn("gmail", "GMAIL_SEND_EMAIL", "send", {"recipient_email": to}, "Email " + to)


SEND_ARGS = {"recipient_email": "a@b.co"}


async def _create(sm, cfg, items, agent=AGENT, **kw) -> Approval:
    async with sm() as s:
        a = await svc.create(
            s,
            owner_id=OWNER,
            agent_id=agent,
            token_id="tok",
            summary="Do things",
            items=items,
            settings=cfg,
            **kw,
        )
        await s.commit()
        return a


async def _decide(sm, cfg, approval_id, owner=OWNER, **kw) -> Approval:
    async with sm() as s:
        a = await svc.decide(s, owner, approval_id, settings=cfg, **kw)
        await s.commit()
        return a


async def _load(sm, approval_id) -> Approval:
    async with sm() as s:
        a = await s.get(Approval, approval_id)
        assert a is not None
        return a


# --- create and dedupe -------------------------------------------------------------------


async def test_create_stores_pending_items_in_order(sm, cfg):
    a = await _create(sm, cfg, [_send("a@b.co"), _send("c@d.co")])
    assert a.id.startswith("apr_") and a.status == "pending" and a.edited is False
    assert a.decided_at is None
    assert a.expires_at - a.created_at == timedelta(hours=168)
    loaded = await _load(sm, a.id)
    assert [i.position for i in loaded.items] == [0, 1]
    assert all(i.id.startswith("api_") for i in loaded.items)
    assert [i.status for i in loaded.items] == ["pending", "pending"]
    assert svc.item_args(loaded.items[1], cfg) == {"to": "c@d.co", "body": "hi"}


async def test_ttl_comes_from_settings(sm, cfg):
    short = cfg.model_copy(update={"approval_ttl_hours": 2})
    a = await _create(sm, short, [_send()])
    assert a.expires_at - a.created_at == timedelta(hours=2)


def test_ttl_bounds():
    with pytest.raises(ValueError):
        Settings(_env_file=None, approval_ttl_hours=0)
    with pytest.raises(ValueError):
        Settings(_env_file=None, approval_ttl_hours=721)
    assert Settings(_env_file=None).approval_ttl_hours == 168


async def test_identical_pending_request_returns_the_same_approval(sm, cfg):
    a = await _create(sm, cfg, [_send("a@b.co"), _send("c@d.co")])
    # Same set in another order is still the same request.
    b = await _create(sm, cfg, [_send("c@d.co"), _send("a@b.co")])
    assert b.id == a.id
    # Different args, another agent, or a decided original make a new one.
    c = await _create(sm, cfg, [_send("a@b.co", body="other")])
    d = await _create(sm, cfg, [_send("a@b.co"), _send("c@d.co")], agent="agt_2")
    assert len({a.id, c.id, d.id}) == 3
    await _decide(sm, cfg, a.id, approve=False)
    e = await _create(sm, cfg, [_send("a@b.co"), _send("c@d.co")])
    assert e.id != a.id


async def test_concurrent_identical_creates_make_one_approval(sm, cfg):
    results = await asyncio.gather(*[_create(sm, cfg, [_send()]) for _ in range(5)])
    assert len({r.id for r in results}) == 1


async def test_expired_but_unswept_is_not_a_duplicate(sm, cfg):
    t0 = datetime.now(UTC) - timedelta(days=8)
    a = await _create(sm, cfg, [_send()], now=t0)
    b = await _create(sm, cfg, [_send()])
    assert b.id != a.id


# --- limits ------------------------------------------------------------------------------


async def test_at_most_50_items(sm, cfg):
    items = [_send(f"u{n}@b.co") for n in range(51)]
    with pytest.raises(ApprovalError, match="at most 50 actions"):
        await _create(sm, cfg, items)
    assert len((await _create(sm, cfg, items[:50])).items) == 50
    with pytest.raises(ApprovalError, match="at least one action"):
        await _create(sm, cfg, [])


async def test_at_most_20_pending_per_agent(sm, cfg):
    for n in range(20):
        await _create(sm, cfg, [_send(f"u{n}@b.co")])
    with pytest.raises(ApprovalError) as exc:
        await _create(sm, cfg, [_send("late@b.co")])
    assert str(exc.value) == "This agent has too many approvals waiting."
    # Another agent is unaffected; a duplicate still returns the existing one.
    await _create(sm, cfg, [_send("late@b.co")], agent="agt_2")
    await _create(sm, cfg, [_send("u3@b.co")])


async def test_unknown_risk_refused(sm, cfg):
    with pytest.raises(ApprovalError):
        await _create(sm, cfg, [ItemIn("gmail", "X", "nuke", {})])


# --- the decision state machine ----------------------------------------------------------


async def test_approve_all(sm, cfg):
    a = await _create(sm, cfg, [_send("a@b.co"), _send("c@d.co")])
    d = await _decide(sm, cfg, a.id, approve=True)
    assert d.status == "approved" and d.decided_at is not None and d.edited is False
    loaded = await _load(sm, a.id)
    assert [(i.selected, i.status) for i in loaded.items] == [(True, "pending")] * 2


async def test_partial_approval_skips_unticked(sm, cfg):
    a = await _create(sm, cfg, [_send(f"u{n}@b.co") for n in range(23)])
    ids = [i.id for i in (await _load(sm, a.id)).items]
    picked = set(ids) - {ids[4], ids[17]}
    d = await _decide(sm, cfg, a.id, approve=True, selected=picked)
    assert d.status == "partly_approved"
    loaded = await _load(sm, a.id)
    assert sum(i.selected and i.status == "pending" for i in loaded.items) == 21
    skipped = [i.id for i in loaded.items if i.status == "skipped"]
    assert skipped == [ids[4], ids[17]]


async def test_reject(sm, cfg):
    a = await _create(sm, cfg, [_send()])
    d = await _decide(sm, cfg, a.id, approve=False)
    assert d.status == "rejected" and d.decided_at is not None
    loaded = await _load(sm, a.id)
    assert [(i.selected, i.status) for i in loaded.items] == [(False, "skipped")]


async def test_second_decision_is_a_no_op(sm, cfg):
    a = await _create(sm, cfg, [_send("a@b.co"), _send("c@d.co")])
    first = await _decide(sm, cfg, a.id, approve=True)
    again = await _decide(sm, cfg, a.id, approve=False)
    assert again.status == "approved" and again.decided_at == first.decided_at
    loaded = await _load(sm, a.id)
    assert [i.status for i in loaded.items] == ["pending", "pending"]


async def test_concurrent_decisions_make_one_transition(sm, cfg):
    a = await _create(sm, cfg, [_send()])
    async with sm() as s1, sm() as s2:
        first = await svc.decide(s1, OWNER, a.id, approve=True, settings=cfg)
        # s2 blocks on the row lock until s1 commits, then sees the decided state.
        second = asyncio.create_task(svc.decide(s2, OWNER, a.id, approve=False, settings=cfg))
        await asyncio.sleep(0.3)
        assert not second.done()
        decided_at = first.decided_at
        await s1.commit()
        result = await asyncio.wait_for(second, 5)
        await s2.commit()
    assert result.status == "approved" and result.decided_at == decided_at
    assert (await _load(sm, a.id)).status == "approved"


async def test_other_owner_cannot_decide_or_see(sm, cfg):
    a = await _create(sm, cfg, [_send()])
    with pytest.raises(ApprovalError, match="wasn't found"):
        await _decide(sm, cfg, a.id, owner=OTHER, approve=True)
    async with sm() as s:
        assert await svc.get_for_owner(s, OTHER, a.id) is None
        assert (await svc.get_for_owner(s, OWNER, a.id)).id == a.id
        assert await svc.get_for_agent(s, OWNER, "agt_2", a.id) is None
        assert (await svc.get_for_agent(s, OWNER, AGENT, a.id)).id == a.id
    assert (await _load(sm, a.id)).status == "pending"


async def test_expired_refused(sm, cfg):
    t0 = datetime.now(UTC) - timedelta(days=8)
    a = await _create(sm, cfg, [_send()], now=t0)
    with pytest.raises(ApprovalError) as exc:
        await _decide(sm, cfg, a.id, approve=True)
    assert str(exc.value) == "That approval expired."
    assert (await _load(sm, a.id)).status == "pending"
    async with sm() as s:
        assert await svc.expire_due(s) == [a.id]
        await s.commit()
    loaded = await _load(sm, a.id)
    assert loaded.status == "expired" and [i.status for i in loaded.items] == ["skipped"]
    with pytest.raises(ApprovalError, match="That approval expired."):
        await _decide(sm, cfg, a.id, approve=False)


async def test_expire_due_leaves_live_and_decided_alone(sm, cfg):
    live = await _create(sm, cfg, [_send("a@b.co")])
    old = datetime.now(UTC) - timedelta(days=8)
    decided = await _create(sm, cfg, [_send("c@d.co")], now=old + timedelta(days=7.5))
    await _decide(sm, cfg, decided.id, approve=True, now=old + timedelta(days=7.6))
    async with sm() as s:
        assert await svc.expire_due(s) == []
        await s.commit()
    assert (await _load(sm, live.id)).status == "pending"
    assert (await _load(sm, decided.id)).status == "approved"


async def test_unknown_or_empty_selection_refused(sm, cfg):
    a = await _create(sm, cfg, [_send()])
    with pytest.raises(ApprovalError, match="aren't part of this approval"):
        await _decide(sm, cfg, a.id, approve=True, selected={"api_nope"})
    with pytest.raises(ApprovalError, match="Pick at least one"):
        await _decide(sm, cfg, a.id, approve=True, selected=set())
    assert (await _load(sm, a.id)).status == "pending"


# --- edits -------------------------------------------------------------------------------


@pytest.fixture
def lookup():
    f = FakeProvider()
    f.actions["gmail"] = [ActionInfo("GMAIL_SEND_EMAIL", "Send", SEND_SCHEMA)]
    return svc.schema_lookup(f, OWNER)


async def test_valid_edit_is_stored_and_flagged(sm, cfg, lookup):
    a = await _create(sm, cfg, [_send("a@b.co"), _send("c@d.co")])
    first, _ = (await _load(sm, a.id)).items
    old_hash = first.args_sha256
    new = {"to": "x@y.co", "body": "changed"}
    d = await _decide(sm, cfg, a.id, approve=True, edits={first.id: new}, schema_for=lookup)
    assert d.edited is True
    loaded = await _load(sm, a.id)
    f2, s2 = loaded.items
    assert svc.item_args(f2, cfg) == new and f2.edited is True and f2.args_sha256 != old_hash
    assert f2.args_sha256 == svc.args_hash(new)
    assert s2.edited is False


async def test_unchanged_edit_is_not_flagged(sm, cfg, lookup):
    a = await _create(sm, cfg, [_send("a@b.co")])
    (item,) = (await _load(sm, a.id)).items
    d = await _decide(
        sm,
        cfg,
        a.id,
        approve=True,
        edits={item.id: {"to": "a@b.co", "body": "hi"}},
        schema_for=lookup,
    )
    assert d.edited is False


async def test_invalid_edit_refused_and_nothing_changes(sm, cfg, lookup):
    a = await _create(sm, cfg, [_send("a@b.co")])
    (item,) = (await _load(sm, a.id)).items
    for bad in ({"to": 5, "body": "x"}, {"body": "x"}, []):
        with pytest.raises(ApprovalError) as exc:
            await _decide(sm, cfg, a.id, approve=True, edits={item.id: bad}, schema_for=lookup)
        assert "isn't valid" in str(exc.value) or "aren't valid" in str(exc.value)
    loaded = await _load(sm, a.id)
    assert loaded.status == "pending" and loaded.edited is False
    assert svc.item_args(loaded.items[0], cfg) == {"to": "a@b.co", "body": "hi"}


async def test_edit_needs_a_schema_and_a_selected_item(sm, cfg, lookup):
    a = await _create(sm, cfg, [_send("a@b.co"), _send("c@d.co")])
    first, second = (await _load(sm, a.id)).items
    new = {"to": "x@y.co", "body": "b"}
    with pytest.raises(ApprovalError, match="can't be checked"):
        await _decide(sm, cfg, a.id, approve=True, edits={first.id: new})
    with pytest.raises(ApprovalError, match="Only actions you approve"):
        await _decide(
            sm,
            cfg,
            a.id,
            approve=True,
            selected={second.id},
            edits={first.id: new},
            schema_for=lookup,
        )
    empty = svc.schema_lookup(FakeProvider(), OWNER)
    with pytest.raises(ApprovalError, match="can't be checked"):
        await _decide(sm, cfg, a.id, approve=True, edits={first.id: new}, schema_for=empty)


# --- pay ---------------------------------------------------------------------------------


async def test_pay_needs_confirmation(sm, cfg):
    pay = ItemIn("stripe", "STRIPE_CREATE_PAYMENT", "pay", {"amount": 100}, "Pay 1.00")
    a = await _create(sm, cfg, [pay, _send()])
    with pytest.raises(ApprovalError) as exc:
        await _decide(sm, cfg, a.id, approve=True)
    assert str(exc.value) == "Confirm the payment before approving it."
    assert (await _load(sm, a.id)).status == "pending"
    # Leaving the payment unticked needs no confirmation.
    b = await _create(sm, cfg, [pay, _send("z@z.co")])
    _, sb = [i.id for i in (await _load(sm, b.id)).items]
    assert (await _decide(sm, cfg, b.id, approve=True, selected={sb})).status == "partly_approved"
    d = await _decide(sm, cfg, a.id, approve=True, confirm_pay=True)
    assert d.status == "approved"


# --- standing permissions ----------------------------------------------------------------


async def _items(sm, cfg, items, agent=AGENT):
    a = await _create(sm, cfg, items, agent=agent)
    return [i.id for i in (await _load(sm, a.id)).items]


async def test_standing_permission_only_for_write_and_send(sm, cfg):
    risky = [
        ItemIn("stripe", "GMAIL_SEND_EMAIL", "pay", {"n": 1}),
        ItemIn("gmail", "GMAIL_SEND_EMAIL", "delete", {"n": 2}),
        ItemIn("gmail", "GMAIL_SEND_EMAIL", "read", {"n": 3}),
    ]
    pay_id, delete_id, read_id = await _items(sm, cfg, risky)
    (send_id,) = await _items(sm, cfg, [_mail()])
    async with sm() as s:
        for item_id in (pay_id, delete_id, read_id):
            with pytest.raises(ApprovalError, match="Only writes and sends"):
                await svc.grant_standing(s, OWNER, item_id, cfg)
        # Another owner can't grant from this owner's item.
        with pytest.raises(ApprovalError, match="aren't part of this approval"):
            await svc.grant_standing(s, OTHER, send_id, cfg)
        await svc.grant_standing(s, OWNER, send_id, cfg)
        await svc.grant_standing(s, OWNER, send_id, cfg)
        await s.commit()
    async with sm() as s:
        allowed = svc.allowed_by_standing
        assert await allowed(s, OWNER, AGENT, "gmail", "GMAIL_SEND_EMAIL", "send", SEND_ARGS)
        # A row can never cover pay or delete, even if one exists for that name.
        assert not await allowed(s, OWNER, AGENT, "gmail", "GMAIL_SEND_EMAIL", "pay")
        assert not await allowed(s, OWNER, AGENT, "gmail", "GMAIL_SEND_EMAIL", "delete")
        assert not await allowed(s, OWNER, "agt_2", "gmail", "GMAIL_SEND_EMAIL", "send", SEND_ARGS)
        assert not await allowed(s, OTHER, AGENT, "gmail", "GMAIL_SEND_EMAIL", "send", SEND_ARGS)
        assert not await allowed(s, OWNER, None, "gmail", "GMAIL_SEND_EMAIL", "send", SEND_ARGS)
        (rule,) = await svc.rules_for(s, OWNER, AGENT, "gmail", "GMAIL_SEND_EMAIL")
        assert (rule.scope_kind, rule.scope) == ("recipients", {"exact": "a@b.co"})
        assert not await allowed(
            s, OWNER, AGENT, "gmail", "GMAIL_SEND_EMAIL", "send", {"recipient_email": "z@b.co"}
        )
        assert await svc.revoke_rule(s, OWNER, AGENT, rule.id)
        await s.commit()
    async with sm() as s:
        assert not await svc.allowed_by_standing(
            s, OWNER, AGENT, "gmail", "GMAIL_SEND_EMAIL", "send", SEND_ARGS
        )


async def test_standing_permission_needs_an_agent(sm, cfg):
    (item_id,) = await _items(sm, cfg, [_mail()], agent=None)
    async with sm() as s:
        with pytest.raises(ApprovalError, match="Only an agent's actions"):
            await svc.grant_standing(s, OWNER, item_id, cfg)


async def test_knowledge_saves_cant_be_always_allowed(sm, cfg):
    knowledge = ItemIn(
        svc.KNOWLEDGE_APP,
        svc.KNOWLEDGE_WRITE_ACTION,
        "write",
        {"base": "Clients", "title": "Acme", "text": "x"},
        'Save "Acme" to Clients',
    )
    (item_id,) = await _items(sm, cfg, [knowledge])
    async with sm() as s:
        with pytest.raises(ApprovalError) as exc:
            await svc.grant_standing(s, OWNER, item_id, cfg)
    assert str(exc.value) == (
        "Knowledge saves from outside Zerolag can't be always allowed; each one needs your "
        "approval."
    )
    async with sm() as s:
        assert not await svc.allowed_by_standing(
            s, OWNER, AGENT, svc.KNOWLEDGE_APP, svc.KNOWLEDGE_WRITE_ACTION, "write"
        )


async def test_forget_agent(sm, cfg):
    (send_id,) = await _items(sm, cfg, [_mail()])
    other = await _create(sm, cfg, [_mail("x@y.co")], agent="agt_2")
    async with sm() as s:
        await svc.grant_standing(s, OWNER, send_id, cfg)
        await s.commit()
    async with sm() as s:
        item = await s.get(ApprovalItem, send_id)
        expired = await svc.forget_agent(s, OWNER, AGENT)
        await s.commit()
    assert expired == [item.approval_id]
    loaded = await _load(sm, item.approval_id)
    assert loaded.status == "expired" and [i.status for i in loaded.items] == ["skipped"]
    assert (await _load(sm, other.id)).status == "pending"
    async with sm() as s:
        assert not await svc.allowed_by_standing(
            s, OWNER, AGENT, "gmail", "GMAIL_SEND_EMAIL", "send", SEND_ARGS
        )


SQL = "SUPABASE_BETA_RUN_SQL_QUERY"


def _sql(q: str) -> ItemIn:
    return ItemIn("supabase", SQL, "write", {"ref": "p1", "query": q}, "Run SQL")


async def test_sql_rules_come_from_the_stored_query(sm, cfg):
    ins, bad = await _items(
        sm, cfg, [_sql("insert into leads (a) values (1)"), _sql("delete from leads where id = 1")]
    )
    async with sm() as s:
        ids = await svc.grant_rule(s, OWNER, ins, settings=cfg)
        assert ids == await svc.grant_rule(s, OWNER, ins, settings=cfg)  # no duplicate
        with pytest.raises(ApprovalError, match="Deletes rows."):
            await svc.grant_rule(
                s, OWNER, bad, settings=cfg
            )  # e.g. edited into a delete before approving
        await s.commit()
    async with sm() as s:
        (rule,) = await svc.rules_for(s, OWNER, AGENT, "supabase", SQL)
        assert rule.scope_kind == "sql"
        assert rule.scope == {"project": "p1", "statement": "insert", "table": "public.leads"}
        ok = {"ref": "p1", "query": "insert into leads (b) values (2)"}
        assert await svc.allowed_by_standing(s, OWNER, AGENT, "supabase", SQL, "write", ok)
        other = {"ref": "p2", "query": "insert into leads (b) values (2)"}
        assert not await svc.allowed_by_standing(s, OWNER, AGENT, "supabase", SQL, "write", other)


async def test_rule_choices(sm, cfg):
    acme, free = await _items(sm, cfg, [_mail("a@acme.com"), _mail("x@gmail.com")])
    async with sm() as s:
        await svc.grant_rule(s, OWNER, acme, "domain", cfg)
        with pytest.raises(ApprovalError, match="Only writes and sends"):
            await svc.grant_rule(s, OWNER, free, "domain", cfg)
        await s.commit()
    async with sm() as s:
        (rule,) = await svc.rules_for(s, OWNER, AGENT, "gmail", "GMAIL_SEND_EMAIL")
        assert rule.scope == {"domain": "acme.com"}
        args = {"recipient_email": "b@acme.com"}
        assert await svc.allowed_by_standing(
            s, OWNER, AGENT, "gmail", "GMAIL_SEND_EMAIL", "send", args
        )


# --- encryption at rest ------------------------------------------------------------------


async def test_args_and_results_encrypted_at_rest(sm, cfg):
    secret = "very-private-recipient@example.org"
    # Labels and summaries are plain text by design; arguments and results are not.
    item_in = ItemIn("gmail", "GMAIL_SEND_EMAIL", "send", {"to": secret, "body": "the secret body"})
    a = await _create(sm, cfg, [item_in])
    async with sm() as s:
        (item,) = (await s.get(Approval, a.id)).items
        svc.store_result(item, {"reply": "the secret reply"}, cfg)
        await s.commit()
    async with sm() as s:
        rows = (await s.execute(text("SELECT * FROM approval_items"))).all()
        dump = json.dumps([list(r) for r in rows], default=str)
        assert secret not in dump and "the secret body" not in dump
        assert "the secret reply" not in dump
        (item,) = (await s.scalars(select(ApprovalItem))).all()
        assert item.args_ciphertext != json.dumps({"to": secret, "body": "the secret body"})
        assert svc.item_args(item, cfg) == {"to": secret, "body": "the secret body"}
        assert svc.item_result(item, cfg) == {"reply": "the secret reply"}
        other = Settings(_env_file=None, zerolag_secret_key=Fernet.generate_key().decode())
        with pytest.raises(ConnectionsError):
            svc.item_args(item, other)


async def test_results_are_capped(sm, cfg):
    a = await _create(sm, cfg, [_send()])
    async with sm() as s:
        (item,) = (await s.get(Approval, a.id)).items
        svc.store_result(item, {"text": "x" * 80_000}, cfg)
        stored = svc.item_result(item, cfg)
    assert stored["truncated"] is True and len(stored["text"]) < 51_000


async def test_create_without_secret_key_refused(sm):
    no_key = Settings(_env_file=None, zerolag_secret_key="")
    with pytest.raises(ApprovalError, match="ZEROLAG_SECRET_KEY"):
        await _create(sm, no_key, [_send()])


# --- review fixes: described fields only, size caps -------------------------------------


async def test_edit_refused_without_described_fields(sm, cfg):
    a = await _create(sm, cfg, [_send()])
    (item,) = (await _load(sm, a.id)).items
    new = {"to": "x@y.co", "body": "b"}
    for schema in ({}, {"type": "object"}, {"type": "object", "properties": {}}):
        f = FakeProvider()
        f.actions["gmail"] = [ActionInfo("GMAIL_SEND_EMAIL", "Send", schema)]
        with pytest.raises(ApprovalError) as exc:
            await _decide(
                sm,
                cfg,
                a.id,
                approve=True,
                edits={item.id: new},
                schema_for=svc.schema_lookup(f, OWNER),
            )
        assert str(exc.value) == "This action can't be edited — approve or reject it as it is."
    assert (await _load(sm, a.id)).status == "pending"


async def test_edit_cannot_add_keys(sm, cfg):
    loose = {"type": "object", "properties": {"to": {"type": "string"}}}
    f = FakeProvider()
    f.actions["gmail"] = [ActionInfo("GMAIL_SEND_EMAIL", "Send", loose)]
    a = await _create(sm, cfg, [_send()])
    (item,) = (await _load(sm, a.id)).items
    with pytest.raises(ApprovalError, match="bcc for Email a@b.co isn't something"):
        await _decide(
            sm,
            cfg,
            a.id,
            approve=True,
            edits={item.id: {"to": "x@y.co", "bcc": "evil@z.co"}},
            schema_for=svc.schema_lookup(f, OWNER),
        )
    assert (await _load(sm, a.id)).status == "pending"


async def test_args_capped_at_50k_characters(sm, cfg, lookup):
    with pytest.raises(ApprovalError) as exc:
        await _create(sm, cfg, [_send(body="x" * 50_000)])
    assert str(exc.value) == "These details are too long to approve here."
    a = await _create(sm, cfg, [_send()])
    (item,) = (await _load(sm, a.id)).items
    with pytest.raises(ApprovalError, match="too long to approve here"):
        await _decide(
            sm,
            cfg,
            a.id,
            approve=True,
            edits={item.id: {"to": "a@b.co", "body": "y" * 50_000}},
            schema_for=lookup,
        )
    assert (await _load(sm, a.id)).status == "pending"
