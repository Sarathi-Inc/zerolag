"""Helper mode, Task 4: a collaborator's app actions always wait for the owner.

When the calling token carries a collaborator (`actor_user_id`), app_run and app_propose run
nothing at once: not reads, and not writes the owner always allows. Every action becomes an
approval marked with who asked (`requested_by`); the helper's chat shows "Waiting for the owner
to approve.". The owner's own runs are unchanged, and only the owner sees or answers approvals.
"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import PLAN, Script, _last_results, use
from test_employees import _until
from test_helper_threads import _helper_thread, _job_on, _plan, _row, _shared

from zerolag.assistant import runtime as jobs
from zerolag.assistant.identity import AgentIdentity
from zerolag.assistant.models import AssistantThread
from zerolag.config import Settings
from zerolag.connections import approvals as svc
from zerolag.connections import composite
from zerolag.connections import tools as app_tools
from zerolag.connections.approvals import rules_for
from zerolag.connections.executor import run_approved
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import Approval, ApprovalItem, Connection, StandingPermission
from zerolag.connections.provider import ActionInfo, AppInfo
from zerolag.employees import spec as employee_spec
from zerolag.employees import tools as et
from zerolag.proxy.tokens import issue_token

DBOS_DB = side_db("zerolag_dbos_test_helper_approvals")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
OWNER_WAIT = "Waiting for the owner to approve."
FETCH = "GMAIL_FETCH_EMAILS"
SEND = "GMAIL_SEND_EMAIL"
TOOLS = ["app_run", "app_propose", "approval_status"]


@pytest.fixture(scope="module", autouse=True)
def _fresh_dbos_database():
    async def drop() -> None:
        admin = make_url(TEST_DB_URL).set(database="postgres")
        engine = create_async_engine(admin, isolation_level="AUTOCOMMIT")
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{DBOS_DB}" WITH (FORCE)'))
        await engine.dispose()

    asyncio.run(drop())


@pytest.fixture
def settings(settings: Settings, tmp_path) -> Settings:
    return settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "dbos_database_url": DBOS_URL.render_as_string(hide_password=False),
            "knowledge_dir": tmp_path / "k",
        }
    )


@pytest_asyncio.fixture
async def mapp(app):
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    return app


@pytest_asyncio.fixture
async def running(mapp) -> AsyncIterator:
    await jobs.launch(mapp, **FAST)
    yield mapp
    await jobs.shutdown()


@pytest.fixture
def gmail(app) -> FakeProvider:
    f = FakeProvider()
    f.apps = [AppInfo("gmail", "Gmail"), AppInfo("googledrive", "Google Drive")]
    f.actions["gmail"] = [
        ActionInfo(FETCH, "Fetch emails", {"type": "object"}),
        ActionInfo(SEND, "Send an email", {"type": "object"}),
        ActionInfo(et.GET_PROFILE, "Profile", {"type": "object"}),
    ]
    f.actions["googledrive"] = []
    f.results[("gmail", FETCH)] = {"emails": ["hi"]}
    f.results[("gmail", SEND)] = {"sent": True}
    app.state.connection_providers = {"composio": f}
    return f


APPS = [{"app": "gmail", "actions": None}, {"app": "googledrive", "actions": None}]


async def _setup(app) -> dict:
    s = await _shared(app, _plan(apps=APPS))
    async with app.state.sessionmaker() as db:
        for slug in ("gmail", "googledrive"):
            db.add(Connection(owner_id=s["oid"], provider="composio", app=slug, status="active"))
        await db.commit()
    return s


async def _token(app, s: dict, actor: str | None) -> str:
    async with app.state.sessionmaker() as db:
        plaintext, _ = await issue_token(
            db,
            s["oid"],
            "employee",
            "Employee job",
            agent_id=s["pid"],
            tools=TOOLS,
            max_tool_calls=150,
            long_running=True,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            actor_user_id=actor,
        )
        await db.commit()
    return plaintext


async def _call(app, s: dict, plaintext: str, name: str, data: dict) -> dict:
    identity = AgentIdentity(s["oid"], s["pid"], plaintext)
    body = await jobs.call_tool(app, identity, name, data)
    assert body["ok"] is True, body
    return body["result"]


def _run(action: str, **args) -> dict:
    return {"app": "gmail", "action": action, "args": args}


async def _approvals(app) -> list[Approval]:
    async with app.state.sessionmaker() as db:
        return list((await db.scalars(select(Approval).order_by(Approval.created_at))).all())


async def _items(app, approval_id: str) -> list[ApprovalItem]:
    async with app.state.sessionmaker() as db:
        return list(
            (
                await db.scalars(
                    select(ApprovalItem)
                    .where(ApprovalItem.approval_id == approval_id)
                    .order_by(ApprovalItem.position)
                )
            ).all()
        )


# --- the gateway -------------------------------------------------------------------------------


async def test_a_helpers_read_waits_for_the_owner(mapp, gmail):
    s = await _setup(mapp)
    helper = await _token(mapp, s, s["hid"])
    r = await _call(mapp, s, helper, "app_run", _run(FETCH, q="x"))
    assert r["status"] == "approval_required" and r["ok"] is False
    assert r["message"] == OWNER_WAIT
    assert gmail.calls == []  # nothing read
    approval = await _row(mapp, Approval, r["approval_id"])
    assert (approval.owner_id, approval.agent_id, approval.requested_by) == (
        s["oid"],
        s["pid"],
        s["hid"],
    )
    (item,) = await _items(mapp, approval.id)
    assert (item.app, item.action, item.risk) == ("gmail", FETCH, "read")


async def test_the_owners_read_runs_at_once(mapp, gmail):
    s = await _setup(mapp)
    owner = await _token(mapp, s, None)
    r = await _call(mapp, s, owner, "app_run", _run(FETCH, q="x"))
    assert r["ok"] is True and r["result"] == {"emails": ["hi"]}
    assert [c[2] for c in gmail.calls] == [FETCH]
    assert await _approvals(mapp) == []


async def test_a_standing_permission_never_covers_a_helper(mapp, gmail):
    s = await _setup(mapp)
    async with mapp.state.sessionmaker() as db:
        db.add(StandingPermission(owner_id=s["oid"], agent_id=s["pid"], app="gmail", action=SEND))
        await db.commit()
    helper = await _token(mapp, s, s["hid"])
    r = await _call(mapp, s, helper, "app_run", _run(SEND, to="a@b.co"))
    assert r["status"] == "approval_required" and r["message"] == OWNER_WAIT
    assert gmail.calls == []
    assert (await _row(mapp, Approval, r["approval_id"])).requested_by == s["hid"]
    # control: the owner's own run of the same send goes under the permission
    owner = await _token(mapp, s, None)
    mine = await _call(mapp, s, owner, "app_run", _run(SEND, to="a@b.co"))
    assert mine["ok"] is True and mine["result"] == {"sent": True}


async def test_a_helpers_batch_runs_no_reads_and_asks_for_everything(mapp, gmail):
    s = await _setup(mapp)
    helper = await _token(mapp, s, s["hid"])
    actions = [
        {**_run(FETCH, q="1"), "label": "Read inbox"},
        {**_run(SEND, to="a@b.co"), "label": "Email Ann"},
        {
            "app": composite.DRIVE,
            "action": composite.DRIVE_FILING,
            "args": {"folder_path": "Docs", "name": "a.pdf"},
            "label": "File a.pdf",
        },
    ]
    r = await _call(mapp, s, helper, "app_propose", {"summary": "Weekly", "actions": actions})
    assert r["status"] == "approval_required" and r["message"] == OWNER_WAIT
    assert r["counts"] == {"read_ran": 0, "auto_ran": 0, "waiting": 3} and r["reads"] == []
    assert gmail.calls == []
    approval = await _row(mapp, Approval, r["approval_id"])
    assert approval.requested_by == s["hid"]
    assert [(i.action, i.risk) for i in await _items(mapp, approval.id)] == [
        (FETCH, "read"),
        (SEND, "send"),
        (composite.DRIVE_FILING, "write"),
    ]


async def test_a_helpers_card_is_never_merged_with_the_owners(mapp, gmail):
    s = await _setup(mapp)
    owner = await _token(mapp, s, None)
    helper = await _token(mapp, s, s["hid"])
    mine = await _call(mapp, s, owner, "app_run", _run(SEND, to="a@b.co"))
    theirs = await _call(mapp, s, helper, "app_run", _run(SEND, to="a@b.co"))
    again = await _call(mapp, s, helper, "app_run", _run(SEND, to="a@b.co"))
    assert mine["approval_id"] != theirs["approval_id"]
    assert again["approval_id"] == theirs["approval_id"]  # a helper's repeat still dedupes
    assert (await _row(mapp, Approval, mine["approval_id"])).requested_by is None
    assert mine["message"] == svc.MSG_WAITING  # the owner's sentence is unchanged


async def test_always_allow_on_a_helper_card_still_asks_next_time(mapp, gmail):
    s = await _setup(mapp)
    helper = await _token(mapp, s, s["hid"])
    r = await _call(mapp, s, helper, "app_run", _run(SEND, recipient_email="a@b.co"))
    (item,) = await _items(mapp, r["approval_id"])
    d = await s["owner"].post(
        f"/api/approvals/{r['approval_id']}/decision",
        json={"approve": True, "always_allow": [item.id]},
    )
    assert d.status_code == 200, d.text
    assert d.json()["requestedByEmail"] is not None
    await run_approved(mapp, r["approval_id"])
    assert [c[2] for c in gmail.calls] == [SEND]  # the approved send ran once
    async with mapp.state.sessionmaker() as db:
        granted = await rules_for(db, s["oid"], s["pid"], "gmail", SEND)
    assert granted
    nxt = await _call(mapp, s, helper, "app_run", _run(SEND, recipient_email="a@b.co"))
    assert nxt["status"] == "approval_required"
    assert [c[2] for c in gmail.calls] == [SEND]


async def test_helper_threads_skip_the_bulk_reading_tools(mapp):
    """people_rank, attachment_text and the two filing tools read the owner's mailbox from
    code; a collaborator's test never gets them (the owner's chat does: the control)."""
    assert set(employee_spec.HELPER_NOT_OFFERED) == {
        et.PEOPLE_RANK,
        et.ATTACHMENT_TEXT,
        et.DRIVE_FILE_ATTACHMENT,
        et.SAVE_ATTACHMENTS,
    }
    s = await _shared(mapp)
    helper_thread = await _row(mapp, AssistantThread, await _helper_thread(s))
    owner_thread = await _row(mapp, AssistantThread, s["employee"].chat_thread_id)

    async def names(thread: AssistantThread) -> set[str]:
        ctx = jobs.JobContext(mapp, "asj_none", s["oid"], thread.id, s["pid"], "employee")
        return {t.name for t in (await employee_spec.build(ctx)).tools}

    assert set(employee_spec.HELPER_NOT_OFFERED) <= await names(owner_thread)
    theirs = await names(helper_thread)
    assert not set(employee_spec.HELPER_NOT_OFFERED) & theirs
    assert {"app_run", "app_propose", et.KNOWLEDGE_WRITE} <= theirs


async def test_the_owners_in_process_tool_failure_is_unchanged(mapp, gmail):
    """Owner jobs keep their behaviour: an in-process read that fails comes back as the
    plain failure, never as a wait."""
    s = await _setup(mapp)
    thread = await _row(mapp, AssistantThread, s["employee"].chat_thread_id)
    job_id = await _job_on(mapp, thread)
    ctx = _Ctx(mapp, job_id, s["oid"], thread.id, s["pid"], await _token(mapp, s, None))
    out, error = await et._app(ctx, "gmail", SEND, {"to": "a@b.co"})
    assert out is None and error == et.FAILED  # the send asked; the tool doesn't wait on it


@dataclass
class _Ctx:
    app: Any
    job_id: str
    owner_id: str
    thread_id: str
    agent_id: str
    token: str
    kind: str = "employee"

    @property
    def settings(self) -> Any:
        return self.app.state.settings

    async def call_tool(self, name: str, data: dict) -> dict:
        identity = AgentIdentity(self.owner_id, self.agent_id, self.token)
        return await jobs.call_tool(self.app, identity, name, data, run_id=self.job_id)


async def _card(app, s: dict, n: int, requested_by: str | None) -> Approval:
    async with app.state.sessionmaker() as db:
        approval = await svc.create(
            db,
            owner_id=s["oid"],
            agent_id=s["pid"],
            token_id=None,
            summary="Send",
            items=[svc.ItemIn("gmail", SEND, "send", {"to": f"p{n}@b.co"})],
            settings=app.state.settings,
            requested_by=requested_by,
        )
        await db.commit()
        return approval


async def test_collaborators_cards_have_their_own_queue(mapp):
    s = await _shared(mapp)
    for n in range(svc.MAX_HELPER_PENDING_PER_AGENT):
        await _card(mapp, s, n, s["hid"])
    with pytest.raises(svc.ApprovalError) as full:
        await _card(mapp, s, 99, s["hid"])
    assert str(full.value) == (
        "Collaborators have 10 actions waiting for the owner. Try again later."
    )
    # the owner's 20 places are all still theirs
    for n in range(100, 100 + svc.MAX_PENDING_PER_AGENT):
        await _card(mapp, s, n, None)
    with pytest.raises(svc.ApprovalError) as owners_full:
        await _card(mapp, s, 999, None)
    assert str(owners_full.value) == svc.MSG_TOO_MANY_PENDING


async def test_a_full_owner_queue_leaves_collaborators_room(mapp):
    s = await _shared(mapp)
    for n in range(svc.MAX_PENDING_PER_AGENT):
        await _card(mapp, s, n, None)
    assert (await _card(mapp, s, 500, s["hid"])).requested_by == s["hid"]


async def test_a_collaborator_sees_only_the_employees_apps(mapp, gmail):
    s = await _setup(mapp)  # gmail and googledrive in the plan
    async with mapp.state.sessionmaker() as db:
        db.add(Connection(owner_id=s["oid"], provider="composio", app="slack", status="active"))
        await db.commit()
    gmail.apps.append(AppInfo("slack", "Slack"))
    gmail.actions["slack"] = [ActionInfo("SLACK_SEND", "Send", {"type": "object"})]
    tools = [*TOOLS, "apps_list", "app_actions"]
    async with mapp.state.sessionmaker() as db:
        plaintext, _ = await issue_token(
            db,
            s["oid"],
            "employee",
            "Employee job",
            agent_id=s["pid"],
            tools=tools,
            actor_user_id=s["hid"],
        )
        await db.commit()
    helper = plaintext
    listed = await _call(mapp, s, helper, "apps_list", {"query": ""})
    assert {a["app"] for a in listed["apps"]} == {"gmail", "googledrive"}
    identity = AgentIdentity(s["oid"], s["pid"], helper)
    slack = await jobs.call_tool(mapp, identity, "app_actions", {"app": "slack"})
    assert slack["ok"] is False and slack["error"] == app_tools.NOT_ALLOWED
    # no agent on a collaborator's token: nothing at all (fails closed)
    bare = SimpleNamespace(owner_id=s["oid"], agent_id=None, actor_user_id=s["hid"])
    caller = SimpleNamespace(app=mapp)
    assert await app_tools.apps_list(caller, bare, "") == {"apps": []}
    assert (await app_tools.app_actions(caller, bare, "gmail")).ok is False
    ran = await app_tools.app_run(caller, bare, _run(FETCH))
    assert ran.result["ok"] is False and gmail.calls == []


async def test_approval_status_follows_only_the_collaborators_own_cards(mapp, gmail):
    s = await _setup(mapp)
    owner = await _token(mapp, s, None)
    helper = await _token(mapp, s, s["hid"])
    mine = await _call(mapp, s, owner, "app_run", _run(SEND, to="a@b.co"))
    theirs = await _call(mapp, s, helper, "app_run", _run(SEND, to="z@b.co"))
    hidden = await _call(mapp, s, helper, "approval_status", {"approval_id": mine["approval_id"]})
    assert hidden["ok"] is False and hidden["error"] == svc.MSG_NOT_FOUND
    seen = await _call(mapp, s, helper, "approval_status", {"approval_id": theirs["approval_id"]})
    assert seen["status"] == "pending" and seen["message"] == OWNER_WAIT
    # the owner's token still reads both, with the owner's wording
    own = await _call(mapp, s, owner, "approval_status", {"approval_id": theirs["approval_id"]})
    assert own["status"] == "pending" and own["message"] == svc.MSG_WAITING


@pytest.mark.parametrize("ending", ["declined", "expired"])
async def test_a_declined_or_expired_helper_card_runs_nothing(mapp, gmail, ending):
    s = await _setup(mapp)
    helper = await _token(mapp, s, s["hid"])
    r = await _call(mapp, s, helper, "app_run", _run(SEND, to="a@b.co"))
    aid = r["approval_id"]
    if ending == "declined":
        d = await s["owner"].post(f"/api/approvals/{aid}/decision", json={"approve": False})
        assert d.status_code == 200, d.text
    else:
        async with mapp.state.sessionmaker() as db:
            await db.execute(
                update(Approval)
                .where(Approval.id == aid)
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
            await db.commit()
        d = await s["owner"].post(f"/api/approvals/{aid}/decision", json={"approve": True})
        assert d.status_code != 200
    await run_approved(mapp, aid)
    assert gmail.calls == []
    status = await _call(mapp, s, helper, "approval_status", {"approval_id": aid})
    assert status["status"] == ("rejected" if ending == "declined" else "expired")


async def test_a_helpers_knowledge_write_names_who_asked(mapp, kdb):
    s = await _shared(mapp, _plan(knowledgeBases=["Clients"]))
    thread = await _row(mapp, AssistantThread, await _helper_thread(s))
    job_id = await _job_on(mapp, thread, actor=s["hid"])
    ctx = jobs.JobContext(mapp, job_id, s["oid"], thread.id, s["pid"], "employee")
    out = await et.knowledge_write(ctx, {"base": "Clients", "title": "Acme", "text": "Fabric."})
    result = out.result["result"]
    assert result["message"] == OWNER_WAIT
    assert (await _row(mapp, Approval, result["approval_id"])).requested_by == s["hid"]


# --- a whole helper job -------------------------------------------------------------------------


async def test_the_owner_approves_and_the_helper_job_carries_on(running, gmail):
    app = running
    s = await _setup(app)
    model = Script(
        app,
        [PLAN],
        [use("app_run", _run(FETCH, q="invoices"), 1)],
        [use("final_answer", {"text": "Read them."}, 2)],
    )
    tid = await _helper_thread(s)
    r = await s["helper"].post(f"/api/assistant/threads/{tid}/messages", json={"message": "Go"})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    await _until(app, job_id, "waiting")
    assert gmail.calls == []
    # the helper's chat shows the owner's wait, never the owner's own sentence
    seen = (await s["helper"].get(f"/api/assistant/threads/{tid}")).json()
    (card,) = [m for m in seen["messages"] if m["kind"] == "approval"]
    assert card["body"]["text"] == OWNER_WAIT
    approval_id = card["body"]["approval_id"]
    assert (await _row(app, Approval, approval_id)).requested_by == s["hid"]
    # the collaborator can't see or answer it; the owner can
    for path in (f"/api/approvals/{approval_id}", "/api/approvals"):
        got = await s["helper"].get(path)
        assert got.status_code == 404 or got.json()["approvals"] == [], got.text
    no = await s["helper"].post(f"/api/approvals/{approval_id}/decision", json={"approve": True})
    assert no.status_code == 404
    assert (await s["helper"].get("/api/approvals/count")).json() == {"pending": 0}
    listed = (await s["owner"].get("/api/approvals")).json()["approvals"]
    (mine,) = [a for a in listed if a["id"] == approval_id]
    helper_email = (await s["helper"].get("/api/auth/me")).json()["email"]
    assert mine["requestedByEmail"] == helper_email
    got = (await s["owner"].get(f"/api/approvals/{approval_id}")).json()
    assert got["requestedByEmail"] == helper_email
    ok = await s["owner"].post(f"/api/approvals/{approval_id}/decision", json={"approve": True})
    assert ok.status_code == 200, ok.text
    await run_approved(app, approval_id)
    job = await _until(app, job_id, "done", "error", "stopped")
    assert job.status == "done", job.error
    assert [c[2] for c in gmail.calls] == [FETCH]
    (outcome,) = _last_results(model.seen[2])
    assert '"emails"' in outcome and "hi" in outcome


async def test_the_owners_own_approvals_have_no_requester(mapp, gmail):
    s = await _setup(mapp)
    owner = await _token(mapp, s, None)
    r = await _call(mapp, s, owner, "app_run", _run(SEND, to="a@b.co"))
    got = (await s["owner"].get(f"/api/approvals/{r['approval_id']}")).json()
    assert got["requestedByEmail"] is None
