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
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import PLAN, Script, _last_results, use
from test_employees import _employee, _messages, _owner, _plan, _until
from test_tools_web import as_network

from zerolag.assistant import runtime as jobs
from zerolag.assistant.identity import AgentIdentity
from zerolag.assistant.models import AssistantJob, AssistantStep
from zerolag.config import Settings
from zerolag.connections import approvals as svc
from zerolag.connections import composite
from zerolag.connections import tools as app_tools
from zerolag.connections.composio import ComposioError
from zerolag.connections.executor import run_approved
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import Approval, ApprovalItem, Connection
from zerolag.connections.provider import ActionInfo, AppInfo
from zerolag.employees import spec as employee_spec
from zerolag.employees import tools as et
from zerolag.employees.models import EmployeeScanPage
from zerolag.proxy.tokens import issue_token

DBOS_DB = side_db("zerolag_dbos_test_employee_tools")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
FIXTURES = Path(__file__).parent / "fixtures"
PDF = (FIXTURES / "attachment.pdf").read_bytes()
FILES = "https://files.fake.test"
ME = "me@home.test"
PUBLIC_IP = "93.184.216.34"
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
        self.buckets: dict[str, bool] = {"files": False}  # name -> public
        self.objects: set[str] = set()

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
        if action == composite.GET_BUCKET:
            if args["bucket_id"] not in self.buckets:
                raise ComposioError("Composio refused that action.")
            return {"data": {"id": args["bucket_id"], "public": self.buckets[args["bucket_id"]]}}
        if action == composite.OBJECT_INFO:
            if args["object_path"] not in self.objects:
                raise ComposioError("Composio refused that action.")
            return {"data": {"name": args["object_path"]}}
        if action == composite.UPLOAD_OBJECT:
            self.objects.add(args["object_path"])
            return {"data": {"Key": args["object_path"]}}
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
        return as_network(
            httpx.Response(404) if body is None else httpx.Response(200, content=body)
        )

    app.state.file_http_factory = lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), trust_env=False
    )
    app.state.tools_resolver = lambda host: [PUBLIC_IP]  # files.fake.test is public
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


async def _ctx(
    app, *, gmail_actions: list[str] | None = None, knowledge_bases: list[str] | None = None
) -> Ctx:
    owner = await _owner(app)
    await _connect(app, owner, "gmail", "googledrive")
    apps_plan = [{"app": "gmail", "actions": gmail_actions}, APPS_PLAN[1]]
    employee = await _employee(
        app, owner, _plan(apps=apps_plan, knowledgeBases=knowledge_bases or [])
    )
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


async def test_a_long_scan_fits_in_a_chat_jobs_forty_steps(running, apps):
    """Final review I1: the tool's own page fetches don't spend the job's steps. A chat with
    an employee (40 steps) scans all 40 pages plus the profile, 41 gateway calls."""
    app = running
    owner = await _owner(app)
    await _connect(app, owner, "gmail", "googledrive")
    employee = await _employee(app, owner, _plan(apps=APPS_PLAN))
    apps.pages = {
        ("" if i == 0 else f"p{i}"): {
            "messages": [_msg(f"m{i}", f"Friend {i} <f{i}@friends.test>", ME, 1 + i / 100)],
            **({"nextPageToken": f"p{i + 1}"} if i < et.MAX_PAGES - 1 else {}),
        }
        for i in range(et.MAX_PAGES)
    }

    def outcome(messages):
        (result,) = _last_results(messages)
        assert '"messages_scanned": 40' in result, result
        return [use("final_answer", {"text": "Ranked."}, 3)]

    Script(app, [PLAN], [use(et.PEOPLE_RANK, {"months": 12}, 1)], outcome)
    job_id = await jobs.start_job(
        app,
        owner_id=owner,
        thread_id=employee.chat_thread_id,
        kind=employee_spec.KIND,
        messages=[{"role": "user", "content": "Who do I talk to most?"}],
        agent_id=employee.project_id,
    )
    job = await _until(app, job_id, "done", "error", "stopped")
    assert job.status == "done", job.error
    assert job.max_steps == jobs.MAX_STEPS == 40
    assert len(apps.actions_called(et.FETCH_EMAILS)) == et.MAX_PAGES
    async with app.state.sessionmaker() as db:
        counted = await db.scalar(
            text(
                "SELECT count(*) FROM tool_events WHERE run_id = :r AND tool = 'app_run'"
                " AND status != 'refused'"
            ),
            {"r": job_id},
        )
    assert counted == et.MAX_PAGES + 1  # still metered and audited under the job's run id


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


@pytest.fixture(autouse=True)
def _no_parsed_copies():
    et._PARSED.clear()
    yield
    et._PARSED.clear()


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
    assert out.result["text"].startswith("--- page 1 ---\n") and out.result["pages"] == 1
    # capped at 60,000 characters (here, 34); the second read comes from the parsed copy
    monkeypatch.setattr(et, "TEXT_CAP", 34)
    out = await et.attachment_text(
        ctx, {"message_id": "m1", "attachment_id": "att1", "file_name": "renewal.pdf"}
    )
    assert out.result["truncated"] and out.result["text"].startswith(
        "--- page 1 ---\nCar insurance: poli"
    )
    assert out.result["text"].endswith(et.TEXT_CUT)
    assert len(apps.actions_called(composite.GET_ATTACHMENT)) == 1


def test_attachment_pages_by_range(monkeypatch):
    pages = [(1, "a" * 10), (2, "b" * 10), (3, "c" * 10)]
    text, given, next_page, cut = et._page_range(pages, 2, None)
    assert text == "--- page 2 ---\n" + "b" * 10 + "\n\n--- page 3 ---\n" + "c" * 10
    assert (given, next_page, cut) == (3, None, False)
    monkeypatch.setattr(et, "TEXT_CAP", 30)
    text, given, next_page, cut = et._page_range(pages, 1, None)
    assert text.startswith("--- page 1 ---") and (given, next_page, cut) == (1, 2, False)
    out = et._pages_outcome("a.pdf", pages, 1, 1)
    assert out.result["truncated"] is False and out.result["next_page"] is None


def test_parsed_copies_are_kept_per_owner():
    et._keep(("owner-a", "m1", "att1"), [(1, "x")])
    assert ("owner-b", "m1", "att1") not in et._PARSED
    for n in range(et.PARSED_KEEP + 2):
        et._keep(("owner-a", f"m{n}", "att"), [(1, "x")])
    assert len(et._PARSED) == et.PARSED_KEEP


async def test_attachment_text_refuses_big_or_unknown_files(app, apps, files, monkeypatch):
    apps.messages["m1"] = _with_attachment("m1", "huge.pdf", "att1", size=51 * composite.MB)
    ctx = await _ctx(app)
    out = await et.attachment_text(ctx, {"message_id": "m1", "attachment_id": "att1"})
    assert out.result == {"ok": False, "error": "This file is over 50 MB, so it can't be read."}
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
    assert out.result == {"ok": False, "error": "This file is over 50 MB, so it can't be read."}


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


async def test_knowledge_write_writes_the_plans_new_base_and_replaces_by_title(kapp, apps):
    """A name the plan gives that the owner has no base for yet is created on activation,
    connected to the employee, and takes the writes."""
    from zerolag.knowledge.models import AgentConnection
    from zerolag_knowledge.models import Chunk, Document, KnowledgeBase

    app = kapp
    ctx = await _ctx(app, knowledge_bases=["Supplier notes"])
    async with app.state.sessionmaker() as db:
        (created,) = (await db.scalars(select(KnowledgeBase.name))).all()
    assert created == "Supplier notes"  # by activation, before any write
    first = await et.knowledge_write(
        ctx,
        {"base": "Supplier notes", "title": "Carol Chen", "text": "Carol is a fabric supplier."},
    )
    assert first.result == {
        "ok": True,
        "base": "Supplier notes",
        "title": "Carol Chen",
        "replaced": False,
        "status": "queued",
    }
    await _ingested(app)
    second = await et.knowledge_write(
        ctx,
        {"base": "supplier  NOTES", "title": "Carol  Chen", "text": "Carol moved to Pune in 2026."},
    )
    assert second.result["replaced"] is True and second.result["base"] == "Supplier notes"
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
        "Supplier notes",
        "company",
        ctx.owner_id,
        True,
    )
    assert [(d.title, d.filename, d.version) for d in docs] == [
        ("Carol Chen", "Carol Chen.md", 1),
        ("Carol Chen", "Carol Chen.md", 2),
    ]
    assert len(current) == 1 and current[0].version == 2
    assert any("Pune" in c for c in chunks) and not any("fabric" in c for c in chunks)


async def test_knowledge_write_needs_a_base_in_the_plan(kapp, apps):
    """No knowledge base in the plan: nothing to write to, and no base is made up."""
    from zerolag.knowledge.models import AgentConnection, IngestJob
    from zerolag_knowledge.models import KnowledgeBase

    app = kapp
    ctx = await _ctx(app)
    for data in (
        {"base": "Notes", "title": "Carol Chen", "text": "Carol is a supplier."},
        {"title": "Carol Chen", "text": "Carol is a supplier."},  # no base given
    ):
        out = await et.knowledge_write(ctx, data)
        assert out.result["ok"] is False
    out = await et.knowledge_write(ctx, {"base": "Notes", "title": "A", "text": "x"})
    assert out.result == {"ok": False, "error": et.NO_BASES}
    assert et.NO_BASES == "This AI employee has no knowledge base in its plan to save to."
    async with app.state.sessionmaker() as db:
        for model in (KnowledgeBase, AgentConnection, IngestJob):
            assert await db.scalar(select(func.count()).select_from(model)) == 0


async def test_knowledge_write_refuses_a_base_not_in_the_plan(kapp, apps):
    from zerolag.knowledge.models import IngestJob
    from zerolag_knowledge.models import KnowledgeBase

    app = kapp
    ctx = await _ctx(app, knowledge_bases=["Supplier notes"])
    out = await et.knowledge_write(ctx, {"base": "Other notes", "title": "A", "text": "x"})
    assert out.result == {"ok": False, "error": et.NOT_ITS_BASE}
    async with app.state.sessionmaker() as db:
        names = (await db.scalars(select(KnowledgeBase.name))).all()
        assert names == ["Supplier notes"]
        assert await db.scalar(select(func.count()).select_from(IngestJob)) == 0


def test_knowledge_write_requires_a_base_in_its_schema():
    (tool,) = [t for t in et.TOOLS if t.name == et.KNOWLEDGE_WRITE]
    assert tool.input_schema["required"] == ["base", "title", "text"]
    assert "default" not in tool.input_schema["properties"]["base"]


async def test_knowledge_writes_are_capped_per_run(kapp, apps, monkeypatch):
    app = kapp
    ctx = await _ctx(app, knowledge_bases=["Notes"])
    monkeypatch.setattr(et, "MAX_WRITES", 2)
    async with app.state.sessionmaker() as db:
        for seq in (1, 2):
            db.add(
                AssistantStep(
                    job_id=ctx.job_id, seq=seq, kind="tool", name=et.KNOWLEDGE_WRITE, status="done"
                )
            )
        await db.commit()
    out = await et.knowledge_write(ctx, {"base": "Notes", "title": "One more", "text": "x"})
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
        'Save "policy.pdf" to Documents/Insurance/Car (PDF, from "Your car insurance renewal")'
    )
    assert svc.item_args(item, app.state.settings) == {
        "folder_path": "Documents/Insurance/Car",
        "name": "policy.pdf",
        "subject": "Your car insurance renewal",
        "original_name": "policy.pdf",
        "file_type": "PDF",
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


# --- save_attachments ---------------------------------------------------------------------------

REF = "abcdefghijklmnopqrst"


def _zip(*names: str) -> bytes:
    import io
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n in names:
            z.writestr(n, "x")
    return out.getvalue()


def _email(*found: tuple[str, str, str]) -> dict:
    """An email with attachments (id, name, type), sizes unknown as Gmail through Composio gives them."""
    message = _with_attachment("m1", "x", "x")
    message["attachmentList"] = [
        {"attachmentId": i, "filename": n, "mimeType": m} for i, n, m in found
    ]
    return message


async def _storage_ctx(app, *, always: bool) -> Ctx:
    from zerolag.connections.models import AgentAppPermission, StandingPermission

    ctx = await _ctx(app)
    await _connect(app, ctx.owner_id, "supabase")
    async with app.state.sessionmaker() as db:
        db.add(
            AgentAppPermission(
                agent_id=ctx.agent_id,
                app="supabase",
                actions=[composite.UPLOAD_OBJECT],
            )
        )
        if always:
            db.add(
                StandingPermission(
                    owner_id=ctx.owner_id,
                    agent_id=ctx.agent_id,
                    app="supabase",
                    action=composite.SUPABASE_SAVING,
                )
            )
        await db.commit()
    return ctx


SAVE = {"message_id": "m1", "project_ref": REF, "bucket": "files", "folder_path": "unsorted/m1"}


async def test_saving_an_emails_files_asks_once_with_one_card(app, apps, files):
    ctx = await _storage_ctx(app, always=False)
    apps.messages["m1"] = _email(
        ("a", "Order.pdf", "application/pdf"), ("z", "all.zip", "application/zip")
    )
    out = await et.save_attachments(ctx, SAVE)
    inner = out.result["result"]
    assert inner["status"] == "approval_required"
    assert inner["skipped"] == [{"name": "all.zip", "note": composite.NOT_STORED}]
    assert not [c for c in apps.calls if c[1] == "supabase"]
    async with app.state.sessionmaker() as db:
        (item,) = (
            await db.scalars(
                select(ApprovalItem).where(ApprovalItem.approval_id == inner["approval_id"])
            )
        ).all()
    assert item.label == 'Save "Order.pdf" (PDF) to files/unsorted/m1'


async def test_saving_an_emails_files_under_a_standing_permission(app, apps, files):
    ctx = await _storage_ctx(app, always=True)
    apps.messages["m1"] = _email(
        ("a", "Order.pdf", "application/octet-stream"),
        ("b", "Order.pdf", "application/pdf"),
        ("c", "आदेश #1.pdf", "application/pdf"),
        ("l", "logo.png", "image/png"),
        ("e", "fake.pdf", "application/pdf"),
    )
    files.update(a=PDF, b=PDF, c=PDF, l=b"\x89PNG\r\n\x1a\n" + b"0" * 100, e=b"MZ\x90\x00")
    out = await et.save_attachments(ctx, SAVE)
    ran = out.result["result"]["reads"]
    assert [r["status"] for r in ran] == ["ok", "ok", "ok", "ok", "error"]
    assert [r["result"].get("path") for r in ran[:3]] == [
        "unsorted/m1/Order.pdf",
        "unsorted/m1/Order (2).pdf",
        "unsorted/m1/____ _1.pdf",
    ]
    assert ran[2]["result"]["name"] == "आदेश #1.pdf"
    assert (ran[3]["result"]["saved"], ran[3]["result"]["note"]) == (False, composite.SMALL_IMAGE)
    assert ran[4]["error"] == composite.NOT_STORED
    first = apps.actions_called(composite.UPLOAD_OBJECT)[0]
    assert first == {
        "project_ref": REF,
        "bucket_name": "files",
        "object_path": "unsorted/m1/Order.pdf",
        "file": {
            "name": "Order.pdf",
            "mimetype": "application/pdf",
            "s3key": "fake/supabase/1/Order.pdf",
        },
        "content_type": "application/pdf",
        "x_upsert": False,
    }
    uploads = len(apps.uploads)
    again = await et.save_attachments(ctx, SAVE)
    assert [r["result"]["already_there"] for r in again.result["result"]["reads"][:3]] == [True] * 3
    assert len(apps.uploads) == uploads


async def test_files_never_go_to_a_public_or_unknown_bucket(app, apps, files):
    ctx = await _storage_ctx(app, always=True)
    apps.messages["m1"] = _email(("a", "Order.pdf", "application/pdf"))
    files["a"] = PDF
    apps.buckets["site"] = True
    out = await et.save_attachments(ctx, {**SAVE, "bucket": "site"})
    assert out.result["result"]["reads"][0]["error"] == composite.PUBLIC_BUCKET
    out = await et.save_attachments(ctx, {**SAVE, "bucket": "nothere"})
    assert out.result["result"]["reads"][0]["status"] == "error"
    for bad in ({"project_ref": "../x"}, {"bucket": "a/b"}):
        out = await et.save_attachments(ctx, {**SAVE, **bad})
        assert out.result == {"ok": False, "error": composite.BAD_BUCKET}
    out = await et.save_attachments(ctx, {**SAVE, "folder_path": "../x"})
    assert out.result == {"ok": False, "error": et.BAD_INPUT}
    assert apps.uploads == []


async def test_an_email_without_files_to_save_asks_nothing(app, apps, files):
    ctx = await _storage_ctx(app, always=False)
    apps.messages["m1"] = _email()
    out = await et.save_attachments(ctx, SAVE)
    assert out.result == {"ok": True, "files": 0, "skipped": []}


def test_storable_types_come_from_the_bytes():
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 20
    assert composite.storable_type(_zip("xl/workbook.xml"), "a.xlsx") == composite.XLSX
    assert composite.storable_type(_zip("a.txt"), "a.xlsx") is None
    assert composite.storable_type(ole, "boq.xls") == composite.XLS
    assert composite.storable_type(ole, "letter.doc") == composite.DOC
    assert composite.storable_type(ole, "setup.msi") is None
    assert composite.storable_type(b"II*\x00rest", "scan.tif") == "image/tiff"
    assert composite.real_type("a.xlsx", composite.XLSX) is None  # Drive filing is unchanged


def test_calls_that_run_composites_get_their_time():
    saving = {"app": "supabase", "action": composite.SUPABASE_SAVING}
    plain = {"app": "gmail", "action": "GMAIL_FETCH_EMAILS"}
    each = composite.STORAGE_TIMEOUT_S
    assert app_tools.time_limit("app_run", plain, 20) == 20
    assert app_tools.time_limit("app_run", saving, 20) == 20 + each
    assert app_tools.time_limit("app_propose", {"actions": [saving, saving, plain]}, 20) == (
        20 + 2 * each
    )
    assert (
        app_tools.time_limit("app_propose", {"actions": [saving] * 50}, 20) == app_tools.MAX_CALL_S
    )
    assert app_tools.time_limit("apps_list", {}, 20) == 20


# --- fix round 1: downloads stay public, the real file decides, own bases only ----------------


async def test_downloads_only_reach_public_https_addresses(app, files):
    """I-1: a download link, or a redirect it leads to, that reaches a private, loopback or
    link-local address (or leaves https) is refused with a plain sentence."""
    files["ok"] = PDF
    assert await composite.download(app, f"{FILES}/ok") == PDF
    hops: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        where = hops.get(request.url.path)
        if where:
            return httpx.Response(302, headers={"location": where})
        return as_network(httpx.Response(200, content=b"secret"))

    app.state.file_http_factory = lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), trust_env=False
    )
    hops["/meta"] = "http://169.254.169.254/latest/meta-data/"
    hops["/inner"] = "https://10.0.0.5/db"
    hops["/down"] = "http://files.fake.test/x"
    for url in (
        "https://127.0.0.1/file",
        "https://[::1]/file",
        "http://files.fake.test/file",  # not https
        f"{FILES}/meta",
        f"{FILES}/inner",
        f"{FILES}/down",
    ):
        with pytest.raises(composite.FileError) as refused:
            await composite.download(app, url)
        assert str(refused.value) == composite.NOT_PUBLIC_FILE, url
    # a name that resolves to a private address
    app.state.tools_resolver = lambda host: ["10.1.2.3"]
    with pytest.raises(composite.FileError) as refused:
        await composite.download(app, f"{FILES}/ok")
    assert str(refused.value) == composite.NOT_PUBLIC_FILE


async def test_attachment_text_refuses_a_link_to_a_private_address(app, apps, files):
    apps.messages["m1"] = _with_attachment("m1", "renewal.pdf", "att1")
    app.state.tools_resolver = lambda host: ["127.0.0.1"]
    ctx = await _ctx(app)
    out = await et.attachment_text(ctx, {"message_id": "m1", "attachment_id": "att1"})
    assert out.result == {"ok": False, "error": composite.NOT_PUBLIC_FILE}


async def test_an_agent_never_gets_the_attachments_download_link(app, apps):
    """M-5: a direct read of the attachment action hides the presigned link."""
    ctx = await _ctx(app)
    body = await ctx.call_tool(
        "app_run",
        {
            "app": "gmail",
            "action": composite.GET_ATTACHMENT,
            "args": {"message_id": "m1", "attachment_id": "att1", "file_name": "a.pdf"},
        },
    )
    assert body["result"]["ok"] and FILES not in json.dumps(body)
    assert body["result"]["result"]["file"]["s3url"] == app_tools_link()


def app_tools_link() -> str:
    from zerolag.connections import tools as app_tools

    return app_tools.FILE_LINK


async def test_the_real_attachment_decides_what_is_filed(app, apps, files):
    """I-2: an .exe proposed as "Invoice.pdf" is left out; a real PDF with another name keeps
    its type, and the card shows its own name and type."""
    ctx = await _ctx(app)
    message = _with_attachment("m1", "payload.exe", "att1")
    message["attachmentList"][0]["mimeType"] = "application/x-msdownload"
    message["attachmentList"].append(
        {
            "attachmentId": "att2",
            "filename": "scan_0042.pdf",
            "mimeType": "application/pdf",
            "size": len(PDF),
        }
    )
    message["attachmentList"].append(
        {"attachmentId": "att3", "filename": "photo.png", "mimeType": "image/png", "size": 9}
    )
    apps.messages["m1"] = message

    def one(att: str, name: str) -> dict:
        return {"message_id": "m1", "attachment_id": att, "folder_path": "Docs", "name": name}

    out = await et.drive_file_attachment(ctx, {"files": [one("att1", "Invoice.pdf")]})
    assert out.result == {
        "ok": False,
        "error": et.NOTHING_TO_FILE,
        "skipped": [{"name": "Invoice.pdf", "note": composite.WRONG_TYPE}],
    }
    out = await et.drive_file_attachment(
        ctx,
        {
            "files": [
                one("att1", "Invoice.pdf"),
                one("att2", "Car policy"),  # no extension: the real one is added
                one("att3", "photo.pdf"),  # a PNG called .pdf
            ]
        },
    )
    inner = out.result["result"]
    assert inner["status"] == "approval_required"
    assert inner["skipped"] == [
        {"name": "Invoice.pdf", "note": composite.WRONG_TYPE},
        {"name": "photo.pdf", "note": composite.MISMATCH},
    ]
    async with app.state.sessionmaker() as db:
        (item,) = (
            await db.scalars(
                select(ApprovalItem).where(ApprovalItem.approval_id == inner["approval_id"])
            )
        ).all()
    assert item.label == (
        'Save "Car policy.pdf" to Docs (attachment "scan_0042.pdf", PDF, from '
        '"Your car insurance renewal")'
    )
    args = svc.item_args(item, app.state.settings)
    assert (args["name"], args["original_name"], args["file_type"]) == (
        "Car policy.pdf",
        "scan_0042.pdf",
        "PDF",
    )


async def test_at_filing_time_the_bytes_decide(app, apps, files):
    """I-2, in the composite itself: whatever the card or the names say, the downloaded bytes
    must be a fileable type and match the destination name."""
    from zerolag.connections.models import StandingPermission

    ctx = await _ctx(app)
    async with app.state.sessionmaker() as db:
        db.add(
            StandingPermission(
                owner_id=ctx.owner_id,
                agent_id=ctx.agent_id,
                app="googledrive",
                action=composite.DRIVE_FILING,
            )
        )
        await db.commit()
    files["exe"] = b"MZ\x90\x00" + b"\x00" * 64
    files["png"] = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    async def file(att: str, name: str) -> dict:
        args = {"message_id": "m1", "attachment_id": att, "folder_path": "", "name": name}
        body = await ctx.call_tool(
            "app_run",
            {"app": "googledrive", "action": composite.DRIVE_FILING, "args": args},
        )
        return body["result"]

    assert (await file("exe", "Invoice.pdf"))["error"] == composite.WRONG_TYPE
    assert (await file("png", "photo.pdf"))["error"] == composite.MISMATCH
    assert apps.uploads == []
    assert (await file("png", "photo.png"))["ok"]
    assert apps.uploads[0][3] == "image/png"


def test_sniffing_and_names():
    import io
    import zipfile

    docx = io.BytesIO()
    with zipfile.ZipFile(docx, "w") as z:
        z.writestr("word/document.xml", "<w/>")
    plain_zip = io.BytesIO()
    with zipfile.ZipFile(plain_zip, "w") as z:
        z.writestr("a.txt", "a")
    assert composite.sniff(PDF) == "application/pdf"
    assert composite.sniff(docx.getvalue()) == composite.DOCX
    assert composite.sniff(plain_zip.getvalue()) is None
    assert composite.sniff(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert composite.sniff(b"MZ\x90") is None
    assert composite.real_type("a.pdf", "application/octet-stream") == "application/pdf"
    assert composite.real_type("a.exe", "application/pdf") is None  # they disagree
    assert composite.real_type("a.pdf", "application/x-msdownload") is None
    assert composite.destination_name("Car policy", "application/pdf") == "Car policy.pdf"
    assert composite.destination_name("x.jpeg", "image/jpeg") == "x.jpeg"
    assert composite.destination_name("x.pdf", "image/png") is None
    assert composite.destination_name("x.exe", "application/pdf") is None


async def test_knowledge_writes_only_reach_the_employees_own_bases(kapp, apps):
    """I-3: an owner base the plan doesn't name is refused and left alone; a plan base the
    owner turned off for this employee stays off and gets nothing."""
    from zerolag.knowledge.models import AgentConnection, IngestJob
    from zerolag_knowledge.models import KnowledgeBase

    app = kapp
    owner = await _owner(app)
    async with app.state.sessionmaker() as db:
        db.add(
            KnowledgeBase(id="kb_pol", account_id=owner, name="Company policies", level="company")
        )
        await db.commit()
    employee = await _employee(app, owner, _plan(apps=APPS_PLAN, knowledgeBases=["Clients"]))
    async with app.state.sessionmaker() as db:
        plaintext, _ = await issue_token(
            db, owner, "employee", "t", agent_id=employee.project_id, tools=["app_run"]
        )
        job = AssistantJob(  # a chat job: an unknown job counts as outside (fails closed)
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
        await db.commit()
    ctx = Ctx(app, job.id, owner, employee.chat_thread_id, employee.project_id, plaintext)
    out = await et.knowledge_write(
        ctx, {"base": "Company policies", "title": "Refund policy", "text": "No refunds."}
    )
    assert out.result == {"ok": False, "error": et.NOT_ITS_BASE}
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(IngestJob)) == 0
        assert (
            await db.scalar(
                select(func.count())
                .select_from(AgentConnection)
                .where(AgentConnection.kb_id == "kb_pol")
            )
            == 0
        )
        clients = await db.scalar(select(KnowledgeBase).where(KnowledgeBase.name == "Clients"))
        conn = await db.get(AgentConnection, (employee.project_id, clients.id))
        conn.enabled = False  # the owner turns it off for this employee
        await db.commit()
    out = await et.knowledge_write(ctx, {"base": "clients", "title": "Acme", "text": "A client."})
    assert out.result == {"ok": False, "error": et.BASE_OFF}
    async with app.state.sessionmaker() as db:
        conn = await db.get(AgentConnection, (employee.project_id, clients.id))
        assert conn.enabled is False
        assert await db.scalar(select(func.count()).select_from(IngestJob)) == 0
    # its plan's base, once on again, takes the write
    async with app.state.sessionmaker() as db:
        conn = await db.get(AgentConnection, (employee.project_id, clients.id))
        conn.enabled = True
        await db.commit()
    out = await et.knowledge_write(ctx, {"base": "Clients", "title": "Acme", "text": "A client."})
    assert out.result["ok"] and out.result["base"] == "Clients"
    await _ingested(app)
