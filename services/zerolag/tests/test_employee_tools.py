"""AI employees' own tools (Level 5 plan 5, Task 2): people ranking, attachment text,
knowledge writes and Drive filing.

App actions run against a scripted fake provider shaped like Composio's answers
(tests/fixtures/composio_actions.json). The tools run as an employee's job identity through
the tool gateway; the Drive filing test runs a whole employee job on the job runtime.
"""

import asyncio
import json
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from conftest import TEST_DB_URL
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import PLAN, Script, _last_results, use
from test_employees import _employee, _messages, _owner, _plan, _until

from zerolag.assistant import runtime as jobs
from zerolag.assistant.identity import AgentIdentity
from zerolag.assistant.models import AssistantJob, AssistantStep
from zerolag.config import Settings
from zerolag.connections import approvals as svc
from zerolag.connections import composite
from zerolag.connections.executor import run_approved
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import Approval, ApprovalItem, Connection
from zerolag.connections.provider import ActionInfo, AppInfo
from zerolag.employees import spec as employee_spec
from zerolag.employees import tools as et
from zerolag.employees.models import EmployeeScanPage
from zerolag.proxy.tokens import issue_token

DBOS_DB = "zerolag_dbos_test_employee_tools"
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
FIXTURES = Path(__file__).parent / "fixtures"
PDF = (FIXTURES / "attachment.pdf").read_bytes()
FILES = "https://files.fake.test"
ME = "me@home.test"
NOW = datetime.now(UTC)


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
async def running(app) -> AsyncIterator:
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()


# --- a provider shaped like Composio's Gmail and Drive -------------------------------------------


def _msg(
    mid: str,
    sender: str,
    to: str,
    days_ago: float,
    *,
    sent: bool = False,
    headers: dict[str, str] | None = None,
) -> dict:
    return {
        "messageId": mid,
        "sender": sender,
        "to": to,
        "subject": f"About {mid}",
        "labelIds": ["SENT"] if sent else ["INBOX"],
        "messageTimestamp": (NOW - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z"),
        "payload": {"headers": [{"name": k, "value": v} for k, v in (headers or {}).items()]},
    }


class Apps(FakeProvider):
    """Gmail pages by page token, messages by id, attachments as file references; Drive
    folders found or created, with their ids."""

    def __init__(self) -> None:
        super().__init__()
        self.apps = [AppInfo("gmail", "Gmail"), AppInfo("googledrive", "Google Drive")]
        gmail = (
            et.FETCH_EMAILS,
            et.FETCH_MESSAGE,
            et.GET_PROFILE,
            composite.GET_ATTACHMENT,
            "GMAIL_SEND_EMAIL",
        )
        drive = (composite.FIND_FILE, composite.CREATE_FOLDER, composite.UPLOAD_FILE)
        self.actions["gmail"] = [ActionInfo(a, a, {"type": "object"}) for a in gmail]
        self.actions["googledrive"] = [ActionInfo(a, a, {"type": "object"}) for a in drive]
        self.pages: dict[str, dict] = {}
        self.fail_once: set[str] = set()
        self.messages: dict[str, dict] = {}
        self.folders: dict[tuple[str, str], str] = {}  # (parent, name) -> id

    async def execute(self, owner_id, connection, action, args):
        self.calls.append((owner_id, connection.app, action, args))
        if action == et.FETCH_EMAILS:
            token = args.get("page_token") or ""
            if token in self.fail_once:
                self.fail_once.discard(token)
                raise RuntimeError("provider down")
            return self.pages[token]
        if action == et.GET_PROFILE:
            return {"response_data": {"emailAddress": ME, "messagesTotal": 9}}
        if action == et.FETCH_MESSAGE:
            return self.messages[args["message_id"]]
        if action == composite.GET_ATTACHMENT:
            return {
                "file": {
                    "name": args["file_name"],
                    "mimetype": "application/pdf",
                    "s3url": f"{FILES}/{args['attachment_id']}",
                }
            }
        if action == composite.FIND_FILE:
            q = args["q"]
            for (parent, name), fid in self.folders.items():
                if f"name='{name}'" in q and f"'{parent}' in parents" in q:
                    return {"files": [{"id": fid, "name": name}]}
            return {"files": []}
        if action == composite.CREATE_FOLDER:
            fid = f"fld{len(self.folders) + 1}"
            self.folders[(args.get("parent_id") or "root", args["folder_name"])] = fid
            return {"id": fid, "name": args["folder_name"]}
        if action == composite.UPLOAD_FILE:
            return {"id": "file_1", "name": args["file_to_upload"]["name"]}
        return {"ok": True}

    def actions_called(self, action: str) -> list[dict]:
        return [c[3] for c in self.calls if c[2] == action]


@pytest.fixture
def apps(app) -> Apps:
    provider = Apps()
    app.state.connection_providers = {"composio": provider}
    return provider


@pytest.fixture
def files(app) -> dict[str, bytes]:
    """The provider's file storage behind its download URLs."""
    stored: dict[str, bytes] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = stored.get(request.url.path.lstrip("/"))
        return httpx.Response(404) if body is None else httpx.Response(200, content=body)

    app.state.file_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return stored


@pytest.fixture
def pypdf_only(monkeypatch):
    """Read PDFs with the parser's pypdf path: Docling's models are slow to load in tests."""
    from zerolag_knowledge.ingest import parse as parse_mod

    def no_docling(path):
        raise RuntimeError("docling not loaded in tests")

    monkeypatch.setattr(parse_mod, "_parse_docling", no_docling)


# --- an employee job's identity, without the runtime ------------------------------------------------


@dataclass
class Ctx:
    """What a tool sees of its job (`JobContext`), calling the gateway as the employee."""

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

    async def post(self, kind: str, body: dict) -> str:
        raise AssertionError("these tools post nothing")


APPS_PLAN = [{"app": "gmail", "actions": None}, {"app": "googledrive", "actions": None}]


async def _connect(app, owner: str, *slugs: str) -> None:
    async with app.state.sessionmaker() as db:
        for slug in slugs:
            db.add(Connection(owner_id=owner, provider="composio", app=slug, status="active"))
        await db.commit()


async def _ctx(app, *, gmail_actions: list[str] | None = None) -> Ctx:
    owner = await _owner(app)
    await _connect(app, owner, "gmail", "googledrive")
    apps_plan = [{"app": "gmail", "actions": gmail_actions}, APPS_PLAN[1]]
    employee = await _employee(app, owner, _plan(apps=apps_plan))
    async with app.state.sessionmaker() as db:
        job = AssistantJob(
            thread_id=employee.chat_thread_id,
            owner_id=owner,
            agent_id=employee.project_id,
            kind="employee",
            model="test",
            max_steps=150,
            max_usd=Decimal(3),
            max_seconds=3600,
            input_json=jobs.seal([], app.state.settings),
        )
        db.add(job)
        await db.flush()
        plaintext, _ = await issue_token(
            db,
            owner,
            "employee",
            "Employee job",
            agent_id=employee.project_id,
            tools=["app_run", "app_propose", "approval_status"],
            max_tool_calls=150,
            long_running=True,
            expires_at=NOW + timedelta(hours=1),
        )
        await db.commit()
        return Ctx(app, job.id, owner, employee.chat_thread_id, employee.project_id, plaintext)


# --- people_rank ------------------------------------------------------------------------------------


def _mailbox() -> dict[str, dict]:
    carol, alice, bob = "Carol Chen <carol@friends.test>", "Alice <alice@old.test>", "bob@x.test"
    return {
        "": {
            "messages": [
                _msg("m1", carol, ME, 2),
                _msg("m2", f"Me <{ME}>", "Carol Chen <carol@friends.test>", 1, sent=True),
                _msg("m3", alice, ME, 300),
                _msg("m4", f"Me <{ME}>", "alice@old.test, me-too@home.test", 290, sent=True),
            ],
            "nextPageToken": "p2",
        },
        "p2": {
            "messages": [
                _msg("m5", bob, ME, 3),
                _msg("m6", bob, ME, 4),
                _msg("m7", bob, ME, 5),
                _msg(
                    "m8",
                    "Weekly News <news@letters.test>",
                    ME,
                    1,
                    headers={"List-Unsubscribe": "<mailto:u@letters.test>"},
                ),
                _msg("m9", "Shop <noreply@shop.test>", ME, 1),
                _msg("m10", "Lists <team@lists.test>", ME, 1, headers={"Precedence": "bulk"}),
            ],
            "nextPageToken": "p3",
        },
        "p3": {
            "messages": [
                _msg("m11", f"Me <{ME}>", "Carol Chen <carol@friends.test>", 6, sent=True),
                _msg("m12", f"Me again <{ME}>", f"{ME}", 6, sent=True),  # a note to self
            ],
        },
    }


async def test_people_are_ranked_by_both_directions_and_recency(app, apps):
    apps.pages = _mailbox()
    ctx = await _ctx(app)
    out = await et.people_rank(ctx, {"months": 12, "top": 10})
    assert out.result["ok"] and out.result["messages_scanned"] == 12
    people = out.result["people"]
    assert [p["email"] for p in people] == [
        "carol@friends.test",  # both ways, recent
        "alice@old.test",  # both ways, long ago
        "bob@x.test",  # only heard from, however recent
        "me-too@home.test",  # only written to
    ]
    carol = people[0]
    assert (carol["name"], carol["sent"], carol["received"]) == ("Carol Chen", 2, 1)
    assert carol["last"] == (NOW - timedelta(days=1)).date().isoformat()
    assert (people[2]["sent"], people[2]["received"]) == (0, 3)
    # newsletters, no-reply and bulk senders and the owner never appear
    emails = {p["email"] for p in people}
    assert not emails & {"news@letters.test", "noreply@shop.test", "team@lists.test", ME}
    # headers were read in code: one metadata page at a time, large pages, through the gateway
    fetched = apps.actions_called(et.FETCH_EMAILS)
    assert [a.get("page_token") for a in fetched] == [None, "p2", "p3"]
    assert all(a["max_results"] == et.PAGE_SIZE and a["verbose"] is False for a in fetched)
    assert "newer_than:12m" in fetched[0]["query"]
    async with app.state.sessionmaker() as db:
        events = await db.scalar(
            text("SELECT count(*) FROM tool_events WHERE run_id = :r AND tool = 'app_run'"),
            {"r": ctx.job_id},
        )
    assert events == 4  # three pages and the profile


async def test_without_the_profile_the_owner_is_who_sends_the_mail(app, apps):
    apps.pages = _mailbox()
    ctx = await _ctx(app, gmail_actions=[et.FETCH_EMAILS])  # no GMAIL_GET_PROFILE
    out = await et.people_rank(ctx, {"top": 3})
    assert ME not in {p["email"] for p in out.result["people"]}
    assert [p["email"] for p in out.result["people"]] == [
        "carol@friends.test",
        "alice@old.test",
        "bob@x.test",
    ]
    assert et.GET_PROFILE not in [c[2] for c in apps.calls]


async def test_a_scan_cut_off_resumes_from_its_checkpointed_pages(app, apps):
    """Review Focus 3 style: the run fails after page 2; run again, it fetches page 3 only."""
    apps.pages = _mailbox()
    apps.fail_once = {"p3"}
    ctx = await _ctx(app)
    first = await et.people_rank(ctx, {"months": 6})
    assert first.result == {"ok": False, "error": "That app didn't answer. Try again."}
    assert [a.get("page_token") for a in apps.actions_called(et.FETCH_EMAILS)] == [
        None,
        "p2",
        "p3",
    ]
    async with app.state.sessionmaker() as db:
        kept = (
            await db.scalars(
                select(EmployeeScanPage).where(EmployeeScanPage.agent_id == ctx.agent_id)
            )
        ).all()
    assert sorted(p.page_token for p in kept) == ["", "p2"]
    assert all("carol" not in p.data and "bob@" not in p.data for p in kept)  # sealed
    apps.calls.clear()
    again = await et.people_rank(ctx, {"months": 6})
    assert again.result["ok"] and again.result["messages_scanned"] == 12
    assert [a.get("page_token") for a in apps.actions_called(et.FETCH_EMAILS)] == ["p3"]
    # another run scans afresh
    other = Ctx(app, "asj_other", ctx.owner_id, ctx.thread_id, ctx.agent_id, ctx.token)
    apps.calls.clear()
    await et.people_rank(other, {"months": 6})
    assert len(apps.actions_called(et.FETCH_EMAILS)) == 3


async def test_people_rank_needs_gmail_in_the_plan(app, apps):
    owner = await _owner(app)
    await _connect(app, owner, "gmail")
    employee = await _employee(app, owner, _plan(apps=[APPS_PLAN[1]]))
    async with app.state.sessionmaker() as db:
        plaintext, _ = await issue_token(
            db, owner, "employee", "t", agent_id=employee.project_id, tools=["app_run"]
        )
        await db.commit()
    ctx = Ctx(app, "asj_x", owner, employee.chat_thread_id, employee.project_id, plaintext)
    out = await et.people_rank(ctx, {})
    assert out.result == {"ok": False, "error": "This agent isn't allowed to use that app."}
    assert apps.calls == []


# --- attachment_text ---------------------------------------------------------------------------------


def _with_attachment(mid: str, name: str, att: str, size: int = len(PDF)) -> dict:
    message = _msg(mid, "Insurer <policies@insurer.test>", ME, 1)
    message["subject"] = "Your car insurance renewal"
    message["attachmentList"] = [
        {"attachmentId": att, "filename": name, "mimeType": "application/pdf", "size": size}
    ]
    return message


async def test_attachment_text_reads_a_pdf(app, apps, files, pypdf_only, monkeypatch):
    apps.messages["m1"] = _with_attachment("m1", "renewal.pdf", "att1")
    files["att1"] = PDF
    ctx = await _ctx(app)
    made: list[str] = []
    real = tempfile.TemporaryDirectory

    def tracked(*a, **kw):
        d = real(*a, **kw)
        made.append(d.name)
        return d

    monkeypatch.setattr(et.tempfile, "TemporaryDirectory", tracked)
    out = await et.attachment_text(ctx, {"message_id": "m1", "attachment_id": "att1"})
    assert out.result["ok"] and out.result["name"] == "renewal.pdf"
    assert "policy ZL-4417 renews on 1 March 2027" in out.result["text"]
    assert out.result["truncated"] is False
    assert FILES not in json.dumps(out.result)  # the download URL never comes back
    assert made and not any(Path(d).exists() for d in made)  # the temp file is gone
    (asked,) = apps.actions_called(composite.GET_ATTACHMENT)
    assert asked == {"message_id": "m1", "attachment_id": "att1", "file_name": "renewal.pdf"}
    # as the model sees it: untrusted data
    wrapped = employee_spec.brain.wrap_result(et.ATTACHMENT_TEXT, out.result)
    assert "<untrusted_data>" in wrapped
    # capped at 30,000 characters (here, 20)
    monkeypatch.setattr(et, "TEXT_CAP", 20)
    out = await et.attachment_text(
        ctx, {"message_id": "m1", "attachment_id": "att1", "file_name": "renewal.pdf"}
    )
    assert out.result["truncated"] and out.result["text"].startswith("Car insurance: polic")
    assert out.result["text"].endswith(et.TEXT_CUT)


async def test_attachment_text_refuses_big_or_unknown_files(app, apps, files, monkeypatch):
    apps.messages["m1"] = _with_attachment("m1", "huge.pdf", "att1", size=21 * composite.MB)
    ctx = await _ctx(app)
    out = await et.attachment_text(ctx, {"message_id": "m1", "attachment_id": "att1"})
    assert out.result == {"ok": False, "error": "This file is over 20 MB, so it can't be read."}
    out = await et.attachment_text(
        ctx, {"message_id": "m1", "attachment_id": "att1", "file_name": "tool.exe"}
    )
    assert out.result == {"ok": False, "error": et.WRONG_KIND}
    # the size the download turns out to have counts too
    monkeypatch.setattr(composite, "MAX_FILE_BYTES", 100)
    files["att1"] = PDF
    out = await et.attachment_text(
        ctx, {"message_id": "m1", "attachment_id": "att1", "file_name": "huge.pdf"}
    )
    assert out.result == {"ok": False, "error": "This file is over 20 MB, so it can't be read."}


# --- knowledge_write -----------------------------------------------------------------------------------


@pytest_asyncio.fixture
async def kapp(app, kdb):
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder
    from zerolag_knowledge.retrieve.rerank import PassThroughReranker

    rt = ingest.runtime(app)
    rt.embedder, rt.reranker = FakeEmbedder(), PassThroughReranker()
    yield app
    await ingest.stop_jobs(app)


async def _ingested(app) -> None:
    from zerolag.knowledge import jobs as ingest
    from zerolag.knowledge.models import IngestJob

    for _ in range(300):
        async with app.state.sessionmaker() as db:
            rows = (await db.scalars(select(IngestJob.status))).all()
        if rows and all(r in ("done", "failed") for r in rows) and not ingest.runtime(app).running:
            assert set(rows) == {"done"}
            return
        await asyncio.sleep(0.05)
    raise AssertionError("ingest jobs did not finish")


async def test_knowledge_write_creates_the_base_and_replaces_by_title(kapp, apps):
    from zerolag.knowledge.models import AgentConnection
    from zerolag_knowledge.models import Chunk, Document, KnowledgeBase

    app = kapp
    ctx = await _ctx(app)
    first = await et.knowledge_write(
        ctx, {"title": "Carol Chen", "text": "Carol is the owner's accountant."}
    )
    assert first.result == {
        "ok": True,
        "base": "People I know",
        "title": "Carol Chen",
        "replaced": False,
        "status": "queued",
    }
    await _ingested(app)
    second = await et.knowledge_write(
        ctx,
        {"base": "people i know", "title": "Carol  Chen", "text": "Carol moved to Pune in 2026."},
    )
    assert second.result["replaced"] is True and second.result["base"] == "People I know"
    await _ingested(app)
    async with app.state.sessionmaker() as db:
        bases = (await db.scalars(select(KnowledgeBase))).all()
        (kb,) = bases
        connected = await db.scalar(
            select(AgentConnection.enabled).where(
                AgentConnection.agent_id == ctx.agent_id, AgentConnection.kb_id == kb.id
            )
        )
        docs = (
            await db.scalars(
                select(Document).where(Document.kb_id == kb.id).order_by(Document.version)
            )
        ).all()
        current = [d for d in docs if d.superseded_by is None]
        chunks = (
            await db.scalars(select(Chunk.text).where(Chunk.document_id == current[0].id))
        ).all()
    assert (kb.name, kb.level, kb.account_id, connected) == (
        "People I know",
        "company",
        ctx.owner_id,
        True,
    )
    assert [(d.title, d.filename, d.version) for d in docs] == [
        ("Carol Chen", "Carol Chen.md", 1),
        ("Carol Chen", "Carol Chen.md", 2),
    ]
    assert len(current) == 1 and current[0].version == 2
    assert any("Pune" in c for c in chunks) and not any("accountant" in c for c in chunks)


async def test_knowledge_writes_are_capped_per_run(kapp, apps, monkeypatch):
    app = kapp
    ctx = await _ctx(app)
    monkeypatch.setattr(et, "MAX_WRITES", 2)
    async with app.state.sessionmaker() as db:
        for seq in (1, 2):
            db.add(
                AssistantStep(
                    job_id=ctx.job_id, seq=seq, kind="tool", name=et.KNOWLEDGE_WRITE, status="done"
                )
            )
        await db.commit()
    out = await et.knowledge_write(ctx, {"title": "One more", "text": "x"})
    assert out.result == {"ok": False, "error": et.TOO_MANY_WRITES}
    assert et.TOO_MANY_WRITES == "This run has written 200 documents, the most one run can."
    assert et.document_filename("../Docs/A: b?") == "Docs A b.md"


# --- drive_file_attachment ------------------------------------------------------------------------------


async def test_drive_filing_always_waits_for_an_approval(running, apps, files):
    app = running
    owner = await _owner(app)
    await _connect(app, owner, "gmail", "googledrive")
    employee = await _employee(app, owner, _plan(apps=APPS_PLAN))
    message = _with_attachment("m1", "policy.pdf", "att1")
    message["attachmentList"].append(
        {"attachmentId": "att2", "filename": "tool.zip", "mimeType": "application/zip", "size": 9}
    )
    apps.messages["m1"] = message
    files["att1"] = PDF
    apps.folders[("root", "Documents")] = "fld_docs"  # one folder there already

    def outcome(messages):
        (result,) = _last_results(messages)
        assert "<untrusted_data>" in result and '"filed": true' in result
        assert "tool.zip" in result and composite.WRONG_TYPE in result
        return [use("final_answer", {"text": "Filed."}, 3)]

    Script(
        app,
        [PLAN],
        [
            use(
                et.DRIVE_FILE_ATTACHMENT,
                {
                    "files": [
                        {
                            "message_id": "m1",
                            "attachment_id": "att1",
                            "folder_path": "Documents/Insurance/Car",
                            "name": "policy.pdf",
                        },
                        {
                            "message_id": "m1",
                            "attachment_id": "att2",
                            "folder_path": "Documents",
                            "name": "tool.zip",
                        },
                    ]
                },
                1,
            )
        ],
        outcome,
    )
    job_id = await jobs.start_job(
        app,
        owner_id=owner,
        thread_id=employee.chat_thread_id,
        kind=employee_spec.KIND,
        messages=[{"role": "user", "content": "File my insurance papers."}],
        agent_id=employee.project_id,
    )
    await _until(app, job_id, "waiting")
    # nothing touched Drive: one card, one item, showing the folder, file and subject
    assert not [c for c in apps.calls if c[1] == "googledrive"]
    assert apps.uploads == []
    (card,) = [b for k, b in await _messages(app, employee.chat_thread_id) if k == "approval"]
    async with app.state.sessionmaker() as db:
        approval = await db.get(Approval, card["approval_id"])
        (item,) = (
            await db.scalars(select(ApprovalItem).where(ApprovalItem.approval_id == approval.id))
        ).all()
    assert approval.summary == "File 1 email attachment in Google Drive"
    assert (item.app, item.action, item.risk) == ("googledrive", composite.DRIVE_FILING, "write")
    assert item.label == (
        'Save "policy.pdf" to Documents/Insurance/Car (from "Your car insurance renewal")'
    )
    assert svc.item_args(item, app.state.settings) == {
        "folder_path": "Documents/Insurance/Car",
        "name": "policy.pdf",
        "subject": "Your car insurance renewal",
        "message_id": "m1",
        "attachment_id": "att1",
    }
    async with app.state.sessionmaker() as db:
        await svc.decide(db, owner, approval.id, approve=True, settings=app.state.settings)
        await db.commit()
    await run_approved(app, approval.id)
    job = await _until(app, job_id, "done", "error", "stopped")
    assert job.status == "done", job.error
    # within the one item: the attachment, each folder found or created, then the upload
    drive = [(c[2], c[3]) for c in apps.calls if c[1] == "googledrive"]
    assert [a for a, _ in drive] == [
        composite.FIND_FILE,
        composite.FIND_FILE,
        composite.CREATE_FOLDER,
        composite.FIND_FILE,
        composite.CREATE_FOLDER,
        composite.UPLOAD_FILE,
    ]
    assert drive[2][1] == {"folder_name": "Insurance", "parent_id": "fld_docs"}
    assert drive[4][1] == {"folder_name": "Car", "parent_id": "fld2"}
    upload = drive[5][1]
    assert upload["folder_to_upload_to"] == "fld3"
    assert upload["file_to_upload"] == {
        "name": "policy.pdf",
        "mimetype": "application/pdf",
        "s3key": "fake/googledrive/1/policy.pdf",
    }
    assert apps.uploads == [
        ("googledrive", composite.UPLOAD_FILE, "policy.pdf", "application/pdf", PDF)
    ]
    async with app.state.sessionmaker() as db:
        item = await db.get(ApprovalItem, item.id)
    assert item.status == "ok"
    assert svc.item_result(item, app.state.settings)["folder_path"] == "Documents/Insurance/Car"


async def test_drive_filing_needs_gmail_and_refuses_unfileable_files(app, apps, files):
    ctx = await _ctx(app)
    apps.messages["m1"] = _with_attachment("m1", "scan.pdf", "att1", size=6 * composite.MB)
    out = await et.drive_file_attachment(
        ctx, {"message_id": "m1", "attachment_id": "att1", "folder_path": "A", "name": "scan.pdf"}
    )
    assert out.result == {
        "ok": False,
        "error": et.NOTHING_TO_FILE,
        "skipped": [{"name": "scan.pdf", "note": composite.TOO_BIG_FOR_DRIVE}],
    }
    out = await et.drive_file_attachment(
        ctx, {"message_id": "m1", "attachment_id": "att1", "folder_path": "../x", "name": "a.pdf"}
    )
    assert out.result == {"ok": False, "error": et.BAD_INPUT}
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Approval)) == 0


async def test_the_composite_runs_at_once_only_under_a_standing_permission(app, apps, files):
    """Asked through app_run directly, the filing action is a write like any other: an
    approval, unless the owner always allows it; then it runs in the same call."""
    ctx = await _ctx(app)
    files["att1"] = PDF
    args = {"message_id": "m1", "attachment_id": "att1", "folder_path": "", "name": "a.pdf"}
    call = {"app": "googledrive", "action": composite.DRIVE_FILING, "args": args}
    body = await ctx.call_tool("app_run", call)
    assert body["result"]["status"] == "approval_required"
    assert apps.uploads == []
    async with app.state.sessionmaker() as db:
        from zerolag.connections.models import StandingPermission

        db.add(
            StandingPermission(
                owner_id=ctx.owner_id,
                agent_id=ctx.agent_id,
                app="googledrive",
                action=composite.DRIVE_FILING,
            )
        )
        await db.commit()
    body = await ctx.call_tool("app_run", call)
    assert body["result"]["ok"] and body["result"]["result"]["filed"] is True
    assert body["result"]["result"]["folder_path"] == "My Drive"
    assert len(apps.uploads) == 1
