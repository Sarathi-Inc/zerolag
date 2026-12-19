"""The gate (connections/gate.py) through the tool gateway: scoped rules, the floor, the daily
limit, a draft's recipients, and batches that never run ahead of a waiting call."""

# ruff: noqa: F811 - the shared fixtures are imported from test_approvals_gateway

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from test_approvals_gateway import (  # noqa: F401 - fixtures
    _agent,
    _calls,
    _connect,
    _items,
    _post,
    fake,
    settings,
)
from test_tools_gateway import _client

from zerolag.builder.models import Project
from zerolag.connections import gate
from zerolag.connections.approvals import scope_key
from zerolag.connections.models import AgentAppPermission, AppCall, Connection, StandingPermission
from zerolag.connections.provider import ActionInfo, AppInfo

SEND = "GMAIL_SEND_EMAIL"
DRAFT = "GMAIL_SEND_DRAFT"
LIST_DRAFTS = "GMAIL_LIST_DRAFTS"
SQL = "SUPABASE_BETA_RUN_SQL_QUERY"


def _mail(to: str) -> dict:
    return {"app": "gmail", "action": SEND, "args": {"recipient_email": to, "body": "hi"}}


async def _rule(app, owner_id, action, kind="any", scope=None, rapp="gmail", agent="agt_1"):
    scope = scope or {}
    async with app.state.sessionmaker() as s:
        s.add(
            StandingPermission(
                owner_id=owner_id,
                agent_id=agent,
                app=rapp,
                action=action,
                scope_kind=kind,
                scope=scope,
                scope_key=scope_key(scope),
            )
        )
        await s.commit()


async def _limit(app, owner_id, n, agent="agt_1"):
    async with app.state.sessionmaker() as s:
        s.add(Project(id=agent, owner_id=owner_id, title="Agent", prompt="x", auto_daily_limit=n))
        await s.commit()


async def _auto_calls(app, owner_id, n, ago=timedelta(minutes=1), agent="agt_1"):
    async with app.state.sessionmaker() as s:
        for _ in range(n):
            s.add(
                AppCall(
                    owner_id=owner_id,
                    agent_id=agent,
                    app="gmail",
                    action=SEND,
                    risk="send",
                    outcome="auto_approved",
                    duration_ms=0,
                    args_sha256="h",
                    created_at=datetime.now(UTC) - ago,
                )
            )
        await s.commit()


async def test_a_domain_rule_runs_only_for_that_domain(app, fake):
    plain, row = await _agent(app)
    await _connect(app, row.owner_id)
    await _rule(app, row.owner_id, SEND, "recipients", {"domain": "acme.com"})
    async with _client(app) as c:
        ok = await _post(c, plain, "app_run", _mail("a@acme.com"))
        other = await _post(c, plain, "app_run", _mail("a@evil.com"))
    assert ok["ok"] is True
    assert other["status"] == "approval_required"
    assert [x[2] for x in fake.calls] == [SEND]
    auto = [x for x in await _calls(app) if x.outcome == "auto_approved"]
    assert len(auto) == 1 and auto[0].rule_id is not None


async def test_the_daily_limit_turns_rules_back_into_cards(app, fake):
    plain, row = await _agent(app)
    await _connect(app, row.owner_id)
    await _rule(app, row.owner_id, SEND)  # an old broad rule counts too
    await _limit(app, row.owner_id, 2)
    await _auto_calls(app, row.owner_id, 1)
    await _auto_calls(app, row.owner_id, 5, ago=timedelta(hours=25))  # outside the window
    async with _client(app) as c:
        first = await _post(c, plain, "app_run", _mail("a@b.co"))
        second = await _post(c, plain, "app_run", _mail("b@b.co"))
    assert first["ok"] is True
    assert second["status"] == "approval_required"
    (item,) = await _items(app, second["approval_id"])
    assert item.note == "Daily limit of 2 automatic actions reached."


async def test_another_persons_automatic_actions_dont_use_up_the_daily_limit(app, fake):
    """On a shared AI employee each person has their own daily limit of automatic actions:
    someone else's always-allowed calls on the same agent don't count toward the owner's."""
    from zerolag.accounts.models import User

    plain, row = await _agent(app)
    await _connect(app, row.owner_id)
    await _rule(app, row.owner_id, SEND)
    await _limit(app, row.owner_id, 2)
    async with app.state.sessionmaker() as s:
        rahul = User(email="rahul-auto@example.com", password_hash="x")
        s.add(rahul)
        await s.commit()
    await _auto_calls(app, rahul.id, 5)  # Rahul's, on the same agent
    await _auto_calls(app, row.owner_id, 1)
    async with _client(app) as c:
        first = await _post(c, plain, "app_run", _mail("a@b.co"))
        second = await _post(c, plain, "app_run", _mail("b@b.co"))
    assert first["ok"] is True
    assert second["status"] == "approval_required"


async def test_a_zero_limit_always_asks(app, fake):
    plain, row = await _agent(app)
    await _connect(app, row.owner_id)
    await _rule(app, row.owner_id, SEND)
    await _limit(app, row.owner_id, 0)
    async with _client(app) as c:
        r = await _post(c, plain, "app_run", _mail("a@b.co"))
    assert r["status"] == "approval_required" and fake.calls == []


async def _supabase(app, fake, owner_id):
    fake.apps.append(AppInfo("supabase", "Supabase"))
    fake.actions["supabase"] = [
        ActionInfo(SQL, "Run SQL", {"type": "object"}, risk_hint="destructiveHint")
    ]
    async with app.state.sessionmaker() as s:
        s.add(Connection(owner_id=owner_id, provider="composio", app="supabase", status="active"))
        s.add(AgentAppPermission(agent_id="agt_1", app="supabase", actions=None))
        await s.commit()


def _sql(q: str, ref: str = "p1") -> dict:
    return {"app": "supabase", "action": SQL, "args": {"ref": ref, "query": q}}


async def test_sql_rules_cover_one_table_in_one_project(app, fake):
    plain, row = await _agent(app)
    await _supabase(app, fake, row.owner_id)
    scope = {"project": "p1", "statement": "insert", "table": "public.leads"}
    await _rule(app, row.owner_id, SQL, "sql", scope, rapp="supabase")
    async with _client(app) as c:
        ins = await _post(c, plain, "app_run", _sql("insert into leads (a) values (1)"))
        other = await _post(c, plain, "app_run", _sql("insert into leads (a) values (1)", "p2"))
        upd = await _post(c, plain, "app_run", _sql("update leads set a = 1 where id = 1"))
        read = await _post(c, plain, "app_run", _sql("select * from leads"))
    assert ins["ok"] is True and ins["risk"] == "write"
    assert other["status"] == upd["status"] == "approval_required"
    assert read["ok"] is True and read["risk"] == "read"


async def test_destructive_sql_asks_even_with_a_broad_rule(app, fake):
    plain, row = await _agent(app)
    await _supabase(app, fake, row.owner_id)
    await _rule(app, row.owner_id, SQL, rapp="supabase")  # can't exist after the migration
    async with _client(app) as c:
        r = await _post(c, plain, "app_run", _sql("delete from leads where id = 1"))
    assert r["status"] == "approval_required"
    (item,) = await _items(app, r["approval_id"])
    assert item.risk == "delete"
    assert fake.calls == []


async def test_a_draft_follows_the_email_rules(app, fake):
    plain, row = await _agent(app)
    await _connect(app, row.owner_id)
    fake.actions["gmail"] += [
        ActionInfo(DRAFT, "Send a draft", {"type": "object"}),
        ActionInfo(LIST_DRAFTS, "List drafts", {"type": "object"}, risk_hint="readOnlyHint"),
    ]
    fake.results[("gmail", LIST_DRAFTS)] = {
        "data": {
            "drafts": [
                {"id": "d1", "message": {"headers": [{"name": "To", "value": "Al <al@acme.com>"}]}},
                {"id": "d2", "to": "al@acme.com, z@evil.com"},
            ]
        }
    }
    await _rule(app, row.owner_id, SEND, "recipients", {"domain": "acme.com"})
    draft = {"app": "gmail", "action": DRAFT}
    async with _client(app) as c:
        ok = await _post(c, plain, "app_run", {**draft, "args": {"draft_id": "d1"}})
        evil = await _post(c, plain, "app_run", {**draft, "args": {"draft_id": "d2"}})
        gone = await _post(c, plain, "app_run", {**draft, "args": {"draft_id": "d9"}})
    assert ok["ok"] is True
    assert evil["status"] == gone["status"] == "approval_required"
    assert [x[2] for x in fake.calls].count(DRAFT) == 1


async def test_a_broad_email_rule_never_covers_a_draft(app, fake):
    plain, row = await _agent(app)
    await _connect(app, row.owner_id)
    fake.actions["gmail"] += [ActionInfo(DRAFT, "Send a draft", {"type": "object"})]
    fake.results[("gmail", LIST_DRAFTS)] = {"drafts": [{"id": "d1", "to": "x@y.co"}]}
    fake.actions["gmail"] += [ActionInfo(LIST_DRAFTS, "List", {"type": "object"})]
    await _rule(app, row.owner_id, SEND)
    async with _client(app) as c:
        r = await _post(
            c, plain, "app_run", {"app": "gmail", "action": DRAFT, "args": {"draft_id": "d1"}}
        )
    assert r["status"] == "approval_required"


async def test_a_batch_runs_allowed_sends_only_before_the_first_waiting_one(app, fake):
    plain, row = await _agent(app)
    await _connect(app, row.owner_id)
    await _rule(app, row.owner_id, SEND, "recipients", {"domain": "acme.com"})
    ok, bad = _mail("a@acme.com"), _mail("z@evil.com")
    async with _client(app) as c:
        first = await _post(c, plain, "app_propose", {"summary": "s", "actions": [ok, bad]})
        assert first["counts"] == {"read_ran": 0, "auto_ran": 1, "waiting": 1}
        second = await _post(
            c, plain, "app_propose", {"summary": "t", "actions": [bad, _mail("b@acme.com")]}
        )
    assert second["counts"] == {"read_ran": 0, "auto_ran": 0, "waiting": 2}
    assert [x[3]["recipient_email"] for x in fake.calls] == ["a@acme.com"]


def test_recipients_in_reads_fields_and_headers():
    draft = {
        "id": "d1",
        "message": {
            "payload": {
                "headers": [
                    {"name": "To", "value": "A <a@x.co>"},
                    {"name": "Subject", "value": "b@evil.com"},
                    {"name": "Bcc", "value": "c@x.co"},
                ]
            }
        },
        "cc": ["d@x.co"],
    }
    assert sorted(gate.recipients_in(draft)) == ["A <a@x.co>", "c@x.co", "d@x.co"]
    assert gate.find_item({"data": {"drafts": [draft]}}, "d1") is draft
    assert gate.next_page({"data": {"next_page_token": "n"}}) == "n"


async def test_rule_rows_listed_by_select(app, fake):
    """The rule table keeps working with plain selects (the migration's new id key)."""
    _, row = await _agent(app)
    await _rule(app, row.owner_id, SEND)
    async with app.state.sessionmaker() as s:
        (r,) = (await s.scalars(select(StandingPermission))).all()
    assert r.id.startswith("spr_") and r.scope_kind == "any"


async def test_app_actions_say_what_can_be_always_allowed(app, fake):
    plain, row = await _agent(app)
    await _connect(app, row.owner_id)
    fake.actions["gmail"] += [
        ActionInfo("GOOGLECALENDAR_QUICK_ADD", "Quick add", {"type": "object"}),
        ActionInfo("GMAIL_DELETE_MESSAGE", "Delete", {"type": "object"}),
    ]
    async with _client(app) as c:
        r = await _post(c, plain, "app_actions", {"app": "gmail"})
    view = {a["name"]: a for a in r["actions"]}
    assert view[SEND]["always_allowable"] is True and "prefer" not in view[SEND]
    assert view["GOOGLECALENDAR_QUICK_ADD"]["always_allowable"] is False
    assert view["GOOGLECALENDAR_QUICK_ADD"]["prefer"] == "GOOGLECALENDAR_CREATE_EVENT"
    assert view["GMAIL_DELETE_MESSAGE"]["always_allowable"] is False
