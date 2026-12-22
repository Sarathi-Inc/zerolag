"""Level 10 plan 4, Task 3: a colleague's shared app connection in runs, within its level.

Priya shares her Gmail with the organisation. Rahul's runs use his own Gmail when he has one;
otherwise hers, called as her account at the provider, and only as far as the share's level
allows: `read` runs reads, `draft` also allows the listed non-publishing drafts (each one asks
Rahul, as on his own Gmail), `act` every other write (each asks the share's approver; Task 4),
never with "always allow" or the auto-limit, and delete and pay never run. Only Rahul's
Delegate and AI employees use it. Composites need your own connection. Every call is logged with
both people, and shared views never show secrets, provider ids or config.
"""

from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_builder_loop import PW
from test_tools_gateway import _auth

from zerolag.accounts.models import User
from zerolag.assistant.identity import ensure_identity
from zerolag.builder.models import Project
from zerolag.config import Settings
from zerolag.connections import crypto, service
from zerolag.connections.approvals import scope_key
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import (
    AgentAppPermission,
    AppCall,
    Approval,
    Connection,
    StandingPermission,
)
from zerolag.connections.provider import ActionInfo, AppInfo
from zerolag.connections.service import NOT_CONNECTED
from zerolag.orgs import service as orgs
from zerolag.orgs import shares
from zerolag.proxy.tokens import issue_token

FETCH = "GMAIL_FETCH_EMAILS"
SEND = "GMAIL_SEND_EMAIL"
CREATE_DRAFT = "GMAIL_CREATE_EMAIL_DRAFT"
SEND_DRAFT = "GMAIL_SEND_DRAFT"
TRASH = "GMAIL_MOVE_TO_TRASH"
LABEL = "GMAIL_ADD_LABEL_TO_EMAIL"  # a write, not a draft
FILING = "ZEROLAG_DRIVE_FILE_ATTACHMENT"
APP_TOOLS = ["apps_list", "app_actions", "app_run", "app_propose", "approval_status"]
DOESNT_ALLOW = "That shared Gmail connection doesn't allow this."
NEEDS_OWN_DRIVE = "This action needs your own Google Drive connection."
NOT_ALLOWED = "This agent isn't allowed to use that app."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


class RecordingProvider(FakeProvider):
    """Also records whose account each action listing was asked for."""

    def __init__(self) -> None:
        super().__init__()
        self.listed_for: list[str] = []

    async def list_actions(self, owner_id: str, app: str) -> list[ActionInfo]:
        self.listed_for.append(owner_id)
        return await super().list_actions(owner_id, app)


@pytest.fixture
def fake(app) -> RecordingProvider:
    f = RecordingProvider()
    f.apps = [AppInfo("gmail", "Gmail"), AppInfo("googledrive", "Google Drive")]
    f.actions["gmail"] = [
        ActionInfo(FETCH, "Fetch emails", {"type": "object"}),
        ActionInfo(SEND, "Send an email"),
        ActionInfo(CREATE_DRAFT, "Create a draft"),
        ActionInfo(SEND_DRAFT, "Send a draft"),
        ActionInfo(TRASH, "Move to trash"),
        ActionInfo(LABEL, "Add a label"),
    ]
    f.results[("gmail", FETCH)] = {"emails": ["hi"]}
    f.results[("gmail", CREATE_DRAFT)] = {"draft_id": "d1"}
    app.state.connection_providers = {"composio": f}
    return f


@pytest_asyncio.fixture
async def people(app) -> AsyncIterator:
    """`person(email)` signs someone up: (their client, their id)."""
    clients: list[httpx.AsyncClient] = []

    async def person(email: str) -> tuple[httpx.AsyncClient, str]:
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        clients.append(c)
        r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
        assert r.status_code == 201, r.text
        return c, r.json()["id"]

    yield person
    for c in clients:
        await c.aclose()


@pytest_asyncio.fixture
async def team(app, people):
    """Priya and Rahul in Priya's organisation; Sam signed up elsewhere."""
    priya_c, priya = await people("priya@x.io")
    rahul_c, rahul = await people("rahul@x.io")
    sam_c, sam = await people("sam@x.io")
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, priya), await db.get(User, rahul)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()
    return {"priya": (priya_c, priya), "rahul": (rahul_c, rahul), "sam": (sam_c, sam)}


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _connect(app, owner_id: str, slug="gmail", label="Gmail", **kw) -> Connection:
    async with app.state.sessionmaker() as db:
        c = Connection(
            owner_id=owner_id,
            provider=kw.pop("provider", "composio"),
            app=slug,
            label=label,
            status=kw.pop("status", "active"),
            **kw,
        )
        db.add(c)
        await db.commit()
        return c


async def _share(app, owner_id: str, conn_id: str, level: str, approver_id=None) -> str:
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, owner_id)
        org_id = (await orgs.membership(db, owner_id)).org_id
        row = await shares.share(
            db, owner, "connection", conn_id, "organisation", org_id, level, approver_id
        )
        await db.commit()
        return row.id


async def _token(app, owner_id: str, purpose="dev", agent_id=None) -> str:
    async with app.state.sessionmaker() as db:
        plain, _row = await issue_token(
            db, owner_id, purpose, "t", agent_id=agent_id, tools=APP_TOOLS
        )
        await db.commit()
        return plain


async def _agent(app, owner_id: str, perms: dict[str, list[str] | None]) -> str:
    """One of the person's own agents, with these app permissions (app: actions, None: all)."""
    async with app.state.sessionmaker() as db:
        p = Project(owner_id=owner_id, title="Mail helper", prompt="", status="ready")
        db.add(p)
        await db.flush()
        for slug, actions in perms.items():
            db.add(AgentAppPermission(agent_id=p.id, app=slug, actions=actions))
        await db.commit()
        return p.id


async def _staff(app, person: str, apps=("gmail", "googledrive", "slack")) -> str:
    """A token of one of the person's own AI employees, allowed these apps (every action):
    only Delegate and AI employees use a colleague's shared connection."""
    agent = await _agent(app, person, {a: None for a in apps})
    return await _token(app, person, "employee", agent_id=agent)


async def _run(app, plain: str, action=FETCH, args=None, slug="gmail") -> dict:
    async with _client(app) as c:
        r = await c.post(
            "/tools/app_run",
            json={"app": slug, "action": action, "args": args or {}},
            headers=_auth(plain),
        )
    assert r.status_code == 200, r.text
    return r.json()["result"]


async def _tool(app, plain: str, name: str, body: dict) -> dict:
    async with _client(app) as c:
        r = await c.post(f"/tools/{name}", json=body, headers=_auth(plain))
    assert r.status_code == 200, r.text
    return r.json()


async def _approvals(app) -> list[Approval]:
    async with app.state.sessionmaker() as db:
        return list((await db.scalars(select(Approval))).all())


async def _calls(app) -> list[AppCall]:
    async with app.state.sessionmaker() as db:
        return list((await db.scalars(select(AppCall).order_by(AppCall.created_at))).all())


# --- which connection a run uses --------------------------------------------------------------


async def test_own_connection_wins_over_shared(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    theirs = await _connect(app, priya)
    await _share(app, priya, theirs.id, "act")
    mine = await _connect(app, rahul)
    async with app.state.sessionmaker() as db:
        conn, share = await service.connection_for_run(db, rahul, "gmail")
    assert (conn.id, share) == (mine.id, None)
    plain = await _token(app, rahul)
    out = await _run(app, plain)
    assert out["ok"] is True
    assert [c[0] for c in fake.calls] == [rahul]
    # Even an own connection that needs reconnecting wins: the shared one is never used.
    async with app.state.sessionmaker() as db:
        (await db.get(Connection, mine.id)).status = "expired"
        await db.commit()
    out = await _run(app, plain)
    assert out["ok"] is False and out["error"] == "That app needs reconnecting."
    assert [c[0] for c in fake.calls] == [rahul]


async def test_oldest_share_wins_between_colleagues(app, fake, team, people):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    _, asha = await people("asha@x.io")
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, priya), await db.get(User, asha)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()
    first = await _connect(app, asha)
    await _share(app, asha, first.id, "read")
    second = await _connect(app, priya)
    await _share(app, priya, second.id, "act")
    async with app.state.sessionmaker() as db:
        conn, share = await service.connection_for_run(db, rahul, "gmail")
    assert conn.id == first.id and share.level == "read"


async def test_shared_read_runs_as_owner_account(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "read")
    plain = await _staff(app, rahul)
    out = await _run(app, plain, args={"q": "x"})
    assert out["ok"] is True and out["result"] == {"emails": ["hi"]}
    assert fake.calls == [(priya, "gmail", FETCH, {"q": "x"})]
    # The action listing is Priya's account's, and so is its cache entry.
    assert set(fake.listed_for) == {priya}
    assert all(k[0] == priya for k in app.state.app_actions_cache)
    listed = await _tool(app, plain, "app_actions", {"app": "gmail"})
    names = [a["name"] for a in listed["result"]["actions"]]
    assert names == [FETCH]  # only what the level allows
    assert all(a["always_allowable"] is False for a in listed["result"]["actions"])
    # The person sees the shared app as connected.
    apps = (await _tool(app, plain, "apps_list", {}))["result"]["apps"]
    gmail = next(a for a in apps if a["app"] == "gmail")
    assert gmail["connected"] is True
    assert gmail["shared_by"] == "priya@x.io" and gmail["level"] == "read"


# --- levels -------------------------------------------------------------------------------


async def test_read_share_refuses_write(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "read")
    plain = await _staff(app, rahul)
    for action in (SEND, CREATE_DRAFT, SEND_DRAFT, LABEL, TRASH):
        out = await _run(app, plain, action, {"recipient_email": "a@b.test"})
        assert out["ok"] is False and out["error"] == DOESNT_ALLOW, action
    # a batch can't do what a single call can't
    body = {
        "summary": "Tidy",
        "actions": [
            {"app": "gmail", "action": FETCH},
            {"app": "gmail", "action": SEND, "args": {"recipient_email": "a@b.test"}},
        ],
    }
    out = (await _tool(app, plain, "app_propose", body))["result"]
    assert out["ok"] is False and out["error"] == DOESNT_ALLOW and out["failed_action"] == 2
    assert fake.calls == [] and await _approvals(app) == []


async def test_draft_share_asks_the_person_for_drafts_refuses_send(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "draft")
    plain = await _staff(app, rahul)
    # A draft asks Rahul himself, as on his own Gmail (never a rule or the auto-limit): the
    # card is pinned to Priya's connection and nobody else answers it.
    out = await _run(app, plain, CREATE_DRAFT, {"to": "a@b.test", "body": "hi"})
    assert out["status"] == "approval_required"
    (card,) = await _approvals(app)
    assert (card.owner_id, card.connection_id, card.approver_id) == (rahul, conn.id, None)
    for action in (SEND, SEND_DRAFT, LABEL, TRASH):
        out = await _run(app, plain, action, {"draft_id": "d1"})
        assert out["ok"] is False and out["error"] == DOESNT_ALLOW, action
    assert fake.calls == [] and len(await _approvals(app)) == 1
    # In a batch too: the read runs, the draft waits.
    body = {
        "summary": "Draft a reply",
        "actions": [
            {"app": "gmail", "action": FETCH},
            {"app": "gmail", "action": CREATE_DRAFT, "args": {"to": "c@d.test"}},
        ],
    }
    out = (await _tool(app, plain, "app_propose", body))["result"]
    assert out["status"] == "approval_required" and out["counts"] == {
        "read_ran": 1,
        "auto_ran": 0,
        "waiting": 1,
    }
    assert [(c[0], c[2]) for c in fake.calls] == [(priya, FETCH)]
    batch = next(a for a in await _approvals(app) if a.id == out["approval_id"])
    assert (batch.connection_id, batch.approver_id) == (conn.id, None)
    # the draft is logged as Rahul's, in Priya's name
    drafts = [c for c in await _calls(app) if c.action == CREATE_DRAFT]
    assert len(drafts) == 2 and {c.outcome for c in drafts} == {"pending"}
    assert {(c.owner_id, c.connection_owner_id) for c in drafts} == {(rahul, priya)}


async def test_a_batch_on_a_shared_connection_stands_alone(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    await _connect(app, rahul, "slack", "Slack")
    fake.actions["slack"] = [ActionInfo("SLACK_SEND_MESSAGE", "Post a message")]
    plain = await _staff(app, rahul)
    body = {
        "summary": "Tell everyone",
        "actions": [
            {"app": "slack", "action": "SLACK_SEND_MESSAGE", "args": {"text": "hi"}},
            {"app": "gmail", "action": SEND, "args": {"recipient_email": "x@y.test"}},
        ],
    }
    out = (await _tool(app, plain, "app_propose", body))["result"]
    assert out["ok"] is False
    assert out["error"] == "Ask for actions on a shared connection on their own."
    assert fake.calls == [] and await _approvals(app) == []


async def test_act_share_asks_approval_never_standing_rule_or_auto_limit(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    agent = await _agent(app, rahul, {"gmail": None})
    async with app.state.sessionmaker() as db:
        # Rahul's agent has an "always allow" for any send, and a generous auto-limit.
        db.add(
            StandingPermission(
                owner_id=rahul,
                agent_id=agent,
                app="gmail",
                action=SEND,
                scope_kind="any",
                scope={},
                scope_key=scope_key({}),
            )
        )
        db.add(
            StandingPermission(
                owner_id=rahul,
                agent_id=agent,
                app="gmail",
                action=LABEL,
                scope_kind="any",
                scope={},
                scope_key=scope_key({}),
            )
        )
        await db.commit()
    plain = await _token(app, rahul, "employee", agent_id=agent)
    out = await _run(app, plain, SEND, {"recipient_email": "a@b.test", "body": "hi"})
    assert out["status"] == "approval_required"
    out = await _run(app, plain, LABEL, {"message_id": "m1"})
    assert out["status"] == "approval_required"
    assert fake.calls == []
    assert len(await _approvals(app)) == 2
    assert not [c for c in await _calls(app) if c.outcome == "auto_approved"]
    # delete and pay never run on a shared connection, not even with approval
    out = await _run(app, plain, TRASH, {"message_id": "m1"})
    assert out["ok"] is False and out["error"] == DOESNT_ALLOW
    assert len(await _approvals(app)) == 2
    # drafts are covered by act: they ask the person, not the approver
    out = await _run(app, plain, CREATE_DRAFT, {"to": "a@b.test"})
    assert out["status"] == "approval_required"
    cards = {a.id: a for a in await _approvals(app)}
    assert cards[out["approval_id"]].approver_id is None
    assert {a.approver_id for i, a in cards.items() if i != out["approval_id"]} == {priya}
    assert fake.calls == []
    # a batch's writes all wait, rules or not
    body = {
        "summary": "Send two",
        "actions": [
            {"app": "gmail", "action": SEND, "args": {"recipient_email": "x@y.test"}},
            {"app": "gmail", "action": LABEL, "args": {"message_id": "m2"}},
        ],
    }
    out = (await _tool(app, plain, "app_propose", body))["result"]
    assert out["status"] == "approval_required" and out["counts"]["waiting"] == 2
    assert fake.calls == []
    assert not [c for c in await _calls(app) if c.outcome == "auto_approved"]


async def test_composite_refused_on_shared(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    drive = await _connect(app, priya, "googledrive", "Google Drive")
    await _share(app, priya, drive.id, "act")
    await _connect(app, rahul)  # his own Gmail doesn't make Priya's Drive his
    plain = await _staff(app, rahul)
    out = await _run(app, plain, FILING, {"message_id": "m1"}, slug="googledrive")
    assert out["ok"] is False and out["error"] == NEEDS_OWN_DRIVE
    assert fake.calls == [] and fake.uploads == [] and await _approvals(app) == []


# --- logging, withdraw and views --------------------------------------------------------------


async def test_appcall_logs_both_people(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    plain = await _staff(app, rahul)
    await _run(app, plain)
    await _run(app, plain, SEND, {"recipient_email": "a@b.test"})
    await _run(app, plain, TRASH, {"message_id": "m1"})
    calls = await _calls(app)
    assert [(c.action, c.outcome) for c in calls] == [
        (FETCH, "ok"),
        (SEND, "pending"),
        (TRASH, "refused"),
    ]
    for c in calls:
        assert (c.owner_id, c.connection_id, c.connection_owner_id) == (rahul, conn.id, priya)
    # A call on his own connection names him as both.
    mine = await _connect(app, rahul, "slack", "Slack")
    fake.actions["slack"] = [ActionInfo("SLACK_LIST_ALL_CHANNELS", "List channels")]
    await _run(app, plain, "SLACK_LIST_ALL_CHANNELS", slug="slack")
    last = (await _calls(app))[-1]
    assert (last.owner_id, last.connection_id, last.connection_owner_id) == (rahul, mine.id, rahul)


async def test_withdraw_refuses_next_call(kdb, app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    share_id = await _share(app, priya, conn.id, "act")
    plain = await _staff(app, rahul)
    assert (await _run(app, plain))["ok"] is True
    async with app.state.sessionmaker() as db:
        await shares.withdraw(db, await db.get(User, priya), share_id)
        await db.commit()
    out = await _run(app, plain)
    assert out["ok"] is False and out["error"] == NOT_CONNECTED
    assert len(fake.calls) == 1
    # A level drop takes effect on the next call too (never the 5-minute action cache).
    share_id = await _share(app, priya, conn.id, "draft")
    out = await _run(app, plain, CREATE_DRAFT, {"to": "a@b.test"})
    assert out["status"] == "approval_required"
    await _share(app, priya, conn.id, "read")
    out = await _run(app, plain, CREATE_DRAFT, {"to": "a@b.test"})
    assert out["error"] == DOESNT_ALLOW
    # Rahul leaving the organisation ends it.
    async with app.state.sessionmaker() as db:
        await orgs.remove_member(db, await db.get(User, priya), rahul)
        await db.commit()
    out = await _run(app, plain)
    assert out["ok"] is False and out["error"] == NOT_CONNECTED
    assert len(fake.calls) == 1


async def test_shared_view_has_no_secret_or_config(app, fake, team):
    priya_c, priya = team["priya"]
    rahul_c, rahul = team["rahul"]
    sam_c, _sam = team["sam"]
    conn = await _connect(
        app,
        priya,
        "crm",
        "Team CRM",
        provider="http",
        provider_ref="ref_secret_1",
        config={"base_url": "https://crm.internal.example", "auth_header": "X-Key"},
        secret_ciphertext=crypto.encrypt("sk_live_abc", app.state.settings),
    )
    # Only the owner reads and sets its shares.
    for c in (rahul_c, sam_c):
        assert (await c.get(f"/api/connections/{conn.id}/shares")).status_code == 404
        r = await c.put(
            f"/api/connections/{conn.id}/shares",
            json={"audience": "organisation", "level": "act"},
        )
        assert r.status_code == 404
    r = await priya_c.put(
        f"/api/connections/{conn.id}/shares",
        json={"audience": "organisation", "level": "draft", "approver_id": rahul},
    )
    assert r.status_code == 200, r.text
    view = r.json()
    (s,) = view["shares"]
    assert (s["audience_kind"], s["level"], s["approver_id"]) == ("organisation", "draft", rahul)
    assert s["approver_email"] == "rahul@x.io"
    # A bad level is refused.
    r = await priya_c.put(
        f"/api/connections/{conn.id}/shares", json={"audience": "organisation", "level": "use"}
    )
    assert r.status_code == 400
    # An approver outside the organisation is refused.
    r = await priya_c.put(
        f"/api/connections/{conn.id}/shares",
        json={"audience": "organisation", "level": "act", "approver_id": _sam},
    )
    assert (
        r.status_code == 422 and r.json()["detail"] == "The approver must be in your organisation."
    )
    # Rahul sees the app, its label, who shared it, the level and the approver; nothing else.
    shared = (await rahul_c.get("/api/connections/shared")).json()["shared"]
    assert shared == [
        {
            "id": s["id"],
            "app": "crm",
            "label": "Team CRM",
            "shared_by": "priya@x.io",
            "level": "draft",
            "approver": "rahul@x.io",
        }
    ]
    assert (await sam_c.get("/api/connections/shared")).json()["shared"] == []
    # His own list stays his own.
    assert (await rahul_c.get("/api/connections")).json()["connections"] == []
    for c in (priya_c, rahul_c):
        for path in ("/api/connections/shared", f"/api/connections/{conn.id}/shares"):
            text = (await c.get(path)).text
            for leaked in (
                "ref_secret_1",
                "crm.internal.example",
                "X-Key",
                "sk_live",
                "has_secret",
            ):
                assert leaked not in text, (path, leaked)
    # Only me withdraws it.
    r = await priya_c.put(f"/api/connections/{conn.id}/shares", json={"audience": "only_me"})
    assert r.status_code == 200 and r.json()["shares"] == []
    assert (await rahul_c.get("/api/connections/shared")).json()["shared"] == []


async def test_owner_sees_calls_through_shared_connection(app, fake, team):
    priya_c, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "read")
    plain = await _staff(app, rahul)
    await _run(app, plain, args={"q": "secret words"})
    view = (await priya_c.get(f"/api/connections/{conn.id}/shares")).json()
    (call,) = view["calls"]
    assert (call["by"], call["action"], call["outcome"]) == ("rahul@x.io", FETCH, "ok")
    assert "secret words" not in str(view) and "args" not in call


# --- Delegate and AI employees ----------------------------------------------------------------


async def test_delegate_uses_shared_within_level(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "draft")
    async with app.state.sessionmaker() as db:
        identity = await ensure_identity(db, rahul)
        await db.commit()
    plain = await _token(app, rahul, "assistant", agent_id=identity.agent_id)
    assert (await _run(app, plain))["ok"] is True
    out = await _run(app, plain, CREATE_DRAFT, {"to": "a@b.test"})
    assert out["status"] == "approval_required"
    out = await _run(app, plain, SEND, {"recipient_email": "a@b.test"})
    assert out["error"] == DOESNT_ALLOW
    assert [c[0] for c in fake.calls] == [priya]
    apps = (await _tool(app, plain, "apps_list", {}))["result"]["apps"]
    assert next(a for a in apps if a["app"] == "gmail")["level"] == "draft"
    # Computed at call time: no permission row is ever stored for the shared app.
    async with app.state.sessionmaker() as db:
        await ensure_identity(db, rahul)
        await db.commit()
        rows = (
            await db.scalars(
                select(AgentAppPermission).where(AgentAppPermission.agent_id == identity.agent_id)
            )
        ).all()
    assert rows == []
    # Someone else's Delegate gets nothing from it: Sam isn't in the organisation.
    _, sam = team["sam"]
    async with app.state.sessionmaker() as db:
        sams = await ensure_identity(db, sam)
        await db.commit()
    sam_plain = await _token(app, sam, "assistant", agent_id=sams.agent_id)
    out = await _run(app, sam_plain)
    assert out["ok"] is False and out["error"] == NOT_ALLOWED
    assert len(fake.calls) == 1


async def test_dev_preview_and_helper_tokens_never_use_shared(app, fake, team, people):
    """Only Delegate and AI employees use a colleague's shared connection: never a developer
    token, a preview or deployed agent's token, or a collaborator's test."""
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    _, helper = await people("helper@elsewhere.io")
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    agent = await _agent(app, rahul, {"gmail": None})
    async with app.state.sessionmaker() as db:
        test_plain, _row = await issue_token(
            db, rahul, "employee", "t", agent_id=agent, tools=APP_TOOLS, actor_user_id=helper
        )
        await db.commit()
    for plain in (
        await _token(app, rahul),
        await _token(app, rahul, "preview", agent_id=agent),
        await _token(app, rahul, "agent", agent_id=agent),
        test_plain,
    ):
        out = await _run(app, plain)
        assert out["ok"] is False and out["error"] == NOT_CONNECTED
        out = await _run(app, plain, SEND, {"recipient_email": "a@b.test"})
        assert out["ok"] is False and out["error"] == NOT_CONNECTED
        listed = await _tool(app, plain, "app_actions", {"app": "gmail"})
        assert listed["ok"] is False
        apps = (await _tool(app, plain, "apps_list", {}))["result"]["apps"]
        assert not [a for a in apps if a.get("shared_by")]
    assert fake.calls == [] and await _approvals(app) == []


async def test_employee_needs_agent_permission_too(app, fake, team):
    _, priya = team["priya"]
    _, rahul = team["rahul"]
    conn = await _connect(app, priya)
    await _share(app, priya, conn.id, "act")
    # An agent of Rahul's with no Gmail permission: the share alone isn't enough.
    bare = await _agent(app, rahul, {})
    plain = await _token(app, rahul, "employee", agent_id=bare)
    assert (await _run(app, plain))["error"] == NOT_ALLOWED
    listed = await _tool(app, plain, "app_actions", {"app": "gmail"})
    assert listed["ok"] is False
    apps = (await _tool(app, plain, "apps_list", {}))["result"]["apps"]
    assert "gmail" not in [a["app"] for a in apps]
    # Allowed only to fetch: a send is refused by the agent's own permission first.
    fetcher = await _agent(app, rahul, {"gmail": [FETCH]})
    plain = await _token(app, rahul, "employee", agent_id=fetcher)
    assert (await _run(app, plain))["ok"] is True
    out = await _run(app, plain, SEND, {"recipient_email": "a@b.test"})
    assert out["error"] == NOT_ALLOWED
    assert [c[0] for c in fake.calls] == [priya] and await _approvals(app) == []
