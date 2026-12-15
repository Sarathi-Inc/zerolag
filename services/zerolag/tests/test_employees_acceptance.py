"""The user's two jobs as acceptance tests (Level 5 plan 5, Task 6; spec §6.5).

Both run against a seeded mailbox (tests/fixtures/mailbox/, written by make_mailbox.py):
120 messages over 12 months, 8 real correspondents each with a clear expertise, 20
newsletters and no-reply notices, and 3 PDF attachments (a health-insurance policy, a
car-insurance policy, a bank statement). `SeededMailbox` serves it the way Composio's Gmail
and Drive actions answer (tests/fixtures/composio_actions.json): paged GMAIL_FETCH_EMAILS
with Gmail-style queries, messages by id, attachments as download links, Drive folders.

- CI (scripted model): "Who I know" ranks people, reads their mail and writes one profile
  per person to "People I know"; "Documents" reads the 3 attachments and asks for one
  approval with 3 filing items, and Drive is touched only after it.
- ZEROLAG_LIVE=1 (the real model through the gateway, the same fake mailbox): the spec's
  pass criteria. "who knows insurance law?" in the employee's chat names the seeded expert
  from her profile; the filing card has the right details for all 3 documents, and one
  approval files them.
"""

import asyncio
import json
import os
import re
import shlex
from collections.abc import AsyncIterator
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
from test_employees import _employee, _messages, _plan, _routines, _until
from test_tools_web import as_network

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantStep
from zerolag.config import Settings
from zerolag.connections import approvals as svc
from zerolag.connections import composite
from zerolag.connections.executor import run_approved
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import Approval, ApprovalItem, Connection
from zerolag.connections.provider import ActionInfo, AppInfo
from zerolag.employees import routines
from zerolag.employees import spec as employee_spec
from zerolag.employees import tools as et
from zerolag.employees.models import Employee, EmployeeRoutine
from zerolag.proxy.metering import UsageEvent

DBOS_DB = side_db("zerolag_dbos_test_acceptance")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
FIXTURES = Path(__file__).parent / "fixtures"
MAILBOX = FIXTURES / "mailbox"
SEED = json.loads((MAILBOX / "messages.json").read_text())
ME = SEED["owner"]["email"]
PEOPLE = {p["email"]: p for p in SEED["people"]}
DOCS = {d["key"]: d for d in SEED["documents"]}
PDFS = {d["attachment_id"]: (MAILBOX / d["file"]).read_bytes() for d in SEED["documents"]}
FILES = "https://files.mailbox.example.com"
PUBLIC_IP = "93.184.216.34"
RECORDED = json.loads((FIXTURES / "composio_actions.json").read_text())
LIVE = os.environ.get("ZEROLAG_LIVE") == "1"
LIVE_BUDGET_USD = Decimal("5.00")

GMAIL_ACTIONS = (
    et.FETCH_EMAILS,
    et.FETCH_MESSAGE,
    "GMAIL_FETCH_MESSAGE_BY_THREAD_ID",
    composite.GET_ATTACHMENT,
    et.GET_PROFILE,
    "GMAIL_SEND_EMAIL",
)
DRIVE_ACTIONS = (
    composite.FIND_FILE,
    "GOOGLEDRIVE_FIND_FOLDER",
    composite.CREATE_FOLDER,
    composite.UPLOAD_FILE,
)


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


# --- the seeded mailbox, served as Composio's Gmail and Drive answer ------------------------------


def _tokens(query: str) -> list[str]:
    """Gmail query terms; parentheses dropped, braces kept as their own terms."""
    spaced = query.replace("(", " ").replace(")", " ").replace("{", " { ").replace("}", " } ")
    try:
        return shlex.split(spaced)
    except ValueError:
        return spaced.split()


def _when(value: str, now: datetime) -> float | None:
    if re.fullmatch(r"\d{9,11}", value):
        return float(value)
    for fmt in ("%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=UTC).timestamp()
        except ValueError:
            continue
    return None


def _age(value: str) -> timedelta | None:
    m = re.fullmatch(r"(\d+)([dmy])", value.lower())
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    return timedelta(days=n * {"d": 1, "m": 31, "y": 366}[unit])


class SeededMailbox(FakeProvider):
    """The seeded mailbox, its timestamps shifted so that its anchor is now. Gmail answers
    queries (from:, to:, subject:, has:attachment, filename:, newer_than:, after:, before:,
    in:/label:, category:, words and "phrases", OR, -negation) and pages by page_token; Drive
    keeps folders by (parent, name) and records uploads."""

    def __init__(self, page_cap: int = 500) -> None:
        super().__init__()
        self.now = datetime.now(UTC)
        anchor = datetime.fromisoformat(SEED["anchor"])
        shift = self.now - anchor
        self.messages: list[dict] = []
        for m in SEED["messages"]:
            moved = json.loads(json.dumps(m))
            when = datetime.fromisoformat(m["messageTimestamp"]) + shift
            moved["messageTimestamp"] = when.isoformat().replace("+00:00", "Z")
            for h in moved["payload"]["headers"]:
                if h["name"] == "Date":
                    h["value"] = moved["messageTimestamp"]
            self.messages.append(moved)
        self.by_id = {m["messageId"]: m for m in self.messages}
        self.page_cap = page_cap
        self.folders: dict[tuple[str, str], str] = {}  # (parent, name) -> id
        self.apps = [AppInfo("gmail", "Gmail"), AppInfo("googledrive", "Google Drive")]
        schemas = RECORDED["schemas"]
        self.actions["gmail"] = [
            ActionInfo(a, a.replace("_", " ").title(), schemas.get(a, {"type": "object"}))
            for a in GMAIL_ACTIONS
        ]
        self.actions["googledrive"] = [
            ActionInfo(a, a.replace("_", " ").title(), schemas.get(a, {"type": "object"}))
            for a in DRIVE_ACTIONS
        ]

    # Gmail ------------------------------------------------------------------------------

    def _ts(self, m: dict) -> float:
        return datetime.fromisoformat(m["messageTimestamp"]).timestamp()

    def _term(self, m: dict, term: str) -> bool:
        if ":" in term and not term.startswith('"'):
            op, value = term.split(":", 1)
            op, value = op.lower(), value.strip('"').lower()
            names = " ".join(a["filename"] for a in m["attachmentList"]).lower()
            labels = {label.lower() for label in m["labelIds"]}
            if op == "from":
                return value in m["sender"].lower()
            if op in ("to", "cc", "deliveredto"):
                return value in m["to"].lower()
            if op == "subject":
                return value in m["subject"].lower()
            if op == "has":
                return bool(m["attachmentList"]) if value == "attachment" else True
            if op == "filename":
                return value in names
            if op in ("in", "label", "is"):
                if value in ("sent", "inbox", "unread", "important", "starred"):
                    return value in labels or (value == "inbox" and "inbox" in labels)
                return True
            if op == "category":
                return f"category_{value}" in labels
            if op in ("newer_than", "older_than"):
                age = _age(value)
                if age is None:
                    return True
                newer = self._ts(m) >= (self.now - age).timestamp()
                return newer if op == "newer_than" else not newer
            if op in ("after", "before", "newer", "older"):
                when = _when(value, self.now)
                if when is None:
                    return True
                return self._ts(m) > when if op in ("after", "newer") else self._ts(m) < when
            return True  # an operator this fake doesn't know: no filter
        word = term.strip('"').lower()
        hay = " ".join(
            [m["sender"], m["to"], m["subject"], m["messageText"]]
            + [a["filename"] for a in m["attachmentList"]]
        ).lower()
        return word in hay

    def _matches(self, m: dict, query: str) -> bool:
        # Clauses are AND-ed; a clause is one term, or terms joined by OR (or in braces).
        clauses: list[list[tuple[bool, str]]] = []
        join = brace = False
        for tok in _tokens(query):
            if tok.upper() == "OR":
                join = True
                continue
            if tok.upper() == "AND":
                continue
            if tok == "{":
                brace, join = True, False
                clauses.append([])
                continue
            if tok == "}":
                brace = False
                continue
            neg = tok.startswith("-") and len(tok) > 1
            term = (neg, tok[1:] if neg else tok)
            if (join or brace) and clauses:
                clauses[-1].append(term)
            else:
                clauses.append([term])
            join = False
        return all(
            any(self._term(m, t) != neg for neg, t in clause) for clause in clauses if clause
        )

    def _shape(self, m: dict, args: dict) -> dict:
        if args.get("ids_only"):
            return {"messageId": m["messageId"], "threadId": m["threadId"]}
        out = json.loads(json.dumps(m))
        if args.get("verbose", True) is False:
            # The fast metadata fetch: subject, sender, recipient, time, labels (and headers).
            out.pop("messageText", None)
            out.pop("preview", None)
        if args.get("include_payload", True) is False:
            out.pop("payload", None)
        return out

    def fetch_emails(self, args: dict) -> dict:
        query = args.get("query") or ""
        wanted = {label.upper() for label in args.get("label_ids") or []}
        hits = [
            m
            for m in self.messages
            if self._matches(m, query) and wanted <= {label.upper() for label in m["labelIds"]}
        ]
        hits.sort(key=self._ts, reverse=True)
        token = args.get("page_token") or ""
        start = int(token[1:]) if token.startswith("p") and token[1:].isdigit() else 0
        size = min(int(args.get("max_results") or 1), 500, self.page_cap)
        page = hits[start : start + size]
        out: dict[str, Any] = {
            "messages": [self._shape(m, args) for m in page],
            "resultSizeEstimate": len(hits),
        }
        if start + size < len(hits):
            out["nextPageToken"] = f"p{start + size}"
        return out

    async def execute(self, owner_id, connection, action, args):
        self.calls.append((owner_id, connection.app, action, args))
        if action == et.FETCH_EMAILS:
            return self.fetch_emails(args)
        if action == et.FETCH_MESSAGE:
            m = self.by_id.get(str(args.get("message_id")))
            if m is None:
                raise LookupError("no such message")
            return self._shape(m, {})
        if action == "GMAIL_FETCH_MESSAGE_BY_THREAD_ID":
            thread = str(args.get("thread_id"))
            found = [m for m in self.messages if m["threadId"] == thread]
            return {"messages": [self._shape(m, {}) for m in sorted(found, key=self._ts)]}
        if action == et.GET_PROFILE:
            return {
                "response_data": {
                    "emailAddress": ME,
                    "messagesTotal": len(self.messages),
                    "threadsTotal": len({m["threadId"] for m in self.messages}),
                }
            }
        if action == composite.GET_ATTACHMENT:
            m = self.by_id.get(str(args.get("message_id")))
            att = next(
                (
                    a
                    for a in (m or {}).get("attachmentList", [])
                    if a["attachmentId"] == args.get("attachment_id")
                ),
                None,
            )
            if att is None:
                raise LookupError("no such attachment")
            return {
                "file": {
                    "name": args.get("file_name") or att["filename"],
                    "mimetype": att["mimeType"],
                    "s3url": f"{FILES}/{att['attachmentId']}",
                }
            }
        if action == "GMAIL_SEND_EMAIL":
            return {"id": "sent-1", "labelIds": ["SENT"]}
        # Drive -----------------------------------------------------------------------
        if action == composite.FIND_FILE:
            q = str(args.get("q") or args.get("query") or "")
            for (parent, name), fid in self.folders.items():
                if f"name='{name}'" in q and f"'{parent}' in parents" in q:
                    return {"files": [{"id": fid, "name": name}]}
            return {"files": []}
        if action == "GOOGLEDRIVE_FIND_FOLDER":
            wanted = json.dumps(args).lower()
            hits = [
                {"id": fid, "name": name}
                for (_parent, name), fid in self.folders.items()
                if name.lower() in wanted
            ]
            return {"files": hits}
        if action == composite.CREATE_FOLDER:
            fid = f"fld{len(self.folders) + 1}"
            self.folders[(args.get("parent_id") or "root", args["folder_name"])] = fid
            return {"id": fid, "name": args["folder_name"]}
        if action == composite.UPLOAD_FILE:
            return {"id": f"file{len(self.uploads)}", "name": args["file_to_upload"]["name"]}
        raise RuntimeError(f"{action} isn't served by the seeded mailbox")

    def actions_called(self, action: str) -> list[dict]:
        return [c[3] for c in self.calls if c[2] == action]

    def folder_path(self, folder_id: str) -> str:
        """A Drive folder id -> its path from the root ("Documents/Insurance/Car")."""
        by_id = {fid: (parent, name) for (parent, name), fid in self.folders.items()}
        parts: list[str] = []
        while folder_id in by_id:
            folder_id, name = by_id[folder_id]
            parts.append(name)
        return "/".join(reversed(parts))


def _serve_attachments(app) -> None:
    """The provider's file storage behind its download links (a public https host)."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = PDFS.get(request.url.path.lstrip("/"))
        return as_network(
            httpx.Response(404) if body is None else httpx.Response(200, content=body)
        )

    app.state.file_http_factory = lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), trust_env=False
    )
    app.state.tools_resolver = lambda host: [PUBLIC_IP]


def _use_mailbox(app, page_cap: int = 500) -> SeededMailbox:
    mailbox = SeededMailbox(page_cap)
    app.state.connection_providers = {"composio": mailbox}
    _serve_attachments(app)
    return mailbox


def test_the_seeded_mailbox():
    """120 messages over 12 months: 8 people (100 messages, both ways), 20 automated, 3 PDFs
    with their key details in the text."""
    import io

    from pypdf import PdfReader

    msgs = SEED["messages"]
    assert len(msgs) == 120
    anchor = datetime.fromisoformat(SEED["anchor"])
    ages = [(anchor - datetime.fromisoformat(m["messageTimestamp"])).days for m in msgs]
    assert 0 <= min(ages) and max(ages) <= 365 and max(ages) > 300
    people = [m for m in msgs if any(p in m["sender"] + m["to"] for p in PEOPLE)]
    assert len(people) == 100 and len(PEOPLE) == 8
    for email in PEOPLE:
        mine = [m for m in people if email in m["sender"] + m["to"]]
        assert 12 <= len(mine) <= 13
        assert any("SENT" in m["labelIds"] for m in mine)
        assert any(email in m["sender"] for m in mine)
    automated = [m for m in msgs if m not in people]
    assert len(automated) == 20
    assert all(
        any(
            h["name"] in ("List-Unsubscribe", "Precedence", "Auto-Submitted")
            for h in m["payload"]["headers"]
        )
        or re.search(r"no-?reply|donotreply|mailer-daemon", m["sender"])
        for m in automated
    )
    with_files = [m for m in msgs if m["attachmentList"]]
    assert len(with_files) == 3
    for doc in SEED["documents"]:
        content = PDFS[doc["attachment_id"]]
        page = PdfReader(io.BytesIO(content)).pages[0].extract_text()
        for value in doc["details"].values():
            assert value in page, (doc["key"], value)
        email = next(m for m in with_files if m["messageId"] == doc["message_id"])
        assert doc["details"]["number"] not in email["messageText"]  # only in the PDF
        assert email["attachmentList"][0]["size"] == len(content)


def test_the_fake_answers_gmail_queries():
    box = SeededMailbox(page_cap=50)
    page = box.fetch_emails({"query": "newer_than:12m", "max_results": 500, "verbose": False})
    assert len(page["messages"]) == 50 and page["nextPageToken"] == "p50"
    assert "messageText" not in page["messages"][0]
    assert page["resultSizeEstimate"] == 120
    priya = box.fetch_emails({"query": "from:priya.nair@nairlegal.example.com", "max_results": 50})
    assert len(priya["messages"]) == 7 and "messageText" in priya["messages"][0]
    both = box.fetch_emails(
        {
            "query": "from:priya.nair@nairlegal.example.com OR to:priya.nair@nairlegal.example.com",
            "max_results": 50,
        }
    )
    assert len(both["messages"]) == 13
    files = box.fetch_emails({"query": "has:attachment filename:pdf", "max_results": 10})
    assert {m["messageId"] for m in files["messages"]} == {d["message_id"] for d in DOCS.values()}
    assert (
        box.fetch_emails({"query": '"insurance law" -from:legalweekly', "max_results": 50})[
            "resultSizeEstimate"
        ]
        == 3
    )  # Priya's mentions, not the newsletter
    assert len(box.fetch_emails({"query": "{tax mortgage}", "max_results": 100})["messages"]) > 0
    assert box.fetch_emails({"label_ids": ["SENT"], "max_results": 500})["resultSizeEstimate"] == 48


# --- an employee on the seeded account ----------------------------------------------------------------


async def _seeded_owner(app, *, cap: Decimal | None = None) -> str:
    async with app.state.sessionmaker() as db:
        user = User(email=ME, password_hash="x", daily_cap_usd=cap)
        db.add(user)
        await db.flush()
        for slug in ("gmail", "googledrive"):
            db.add(Connection(owner_id=user.id, provider="composio", app=slug, status="active"))
        await db.commit()
        return user.id


WHO_I_KNOW = _plan(
    role={
        "name": "Relationship keeper",
        "goals": ["Know who I know and what each person is good at"],
        "instructions": (
            'Keep one profile per important person I email in the knowledge base "People I '
            'know". To build them, run people_rank over the last 12 months. Then, for each '
            "person it returns, read the emails we exchanged (GMAIL_FETCH_EMAILS with a "
            "query such as from:their@address OR to:their@address, max_results 50) and write "
            "their profile with knowledge_write: the title is their full name; the text says "
            "who they are, their email address, what they are expert in or help me with, and "
            "how much and how recently we write. Never profile newsletters or automated "
            "senders. When I ask who knows about something, search your knowledge and answer "
            "with the person's name, citing the profile you used."
        ),
    },
    apps=[{"app": "gmail", "actions": None}],
    routines=[
        {
            "key": "first_pass",
            "name": "Who I know",
            "kind": "schedule",
            "cron": "0 7 * * 1",
            "timezone": "UTC",
            "instructions": (
                'Build or refresh the "People I know" profiles from the last 12 months of mail.'
            ),
        }
    ],
    knowledgeBases=["People I know"],
    approvals="Nothing it does here needs approval: it only reads mail and writes profiles.",
)

PAPERWORK = _plan(
    role={
        "name": "Paperwork filer",
        "goals": ["Keep my insurance and bank documents filed in Google Drive"],
        "instructions": (
            "Find the insurance policies and bank statements that came as email attachments "
            "in the last 12 months. Read each one with attachment_text to get its key "
            "details: the insurer or bank, the policy or account number, the dates it covers "
            "and the amounts. Then ask me once, with a single drive_file_attachment call "
            "holding every file, to save them in Google Drive under Documents, one folder per "
            "kind (for example Documents/Insurance/Car). Name each file with the provider, "
            "the document type, the policy or account number and the period it covers."
        ),
    },
    apps=[{"app": "gmail", "actions": None}, {"app": "googledrive", "actions": None}],
    routines=[
        {
            "key": "file_documents",
            "name": "File documents",
            "kind": "schedule",
            "cron": "0 7 1 * *",
            "timezone": "UTC",
            "instructions": "File this year's insurance and bank documents from my email.",
        }
    ],
    knowledgeBases=[],
    approvals="Saving files to Google Drive waits for your approval.",
)


async def _run_routine(app, employee: Employee, key: str) -> str:
    """Run now, as the Routines tab's button does."""
    routine_id = (await _routines(app, employee))[key].id
    async with app.state.sessionmaker() as db:
        routine = await db.scalar(
            select(EmployeeRoutine).where(EmployeeRoutine.id == routine_id).with_for_update()
        )
        employee = await db.get(Employee, employee.id)
        job_id, _outcome = await routines.fire(
            app, db, routine, employee, datetime.now(UTC), manual=True
        )
    assert job_id is not None
    return job_id


async def _profiles(app) -> dict[str, str]:
    """The current documents of "People I know": title -> text."""
    from zerolag_knowledge.models import Chunk, Document, KnowledgeBase

    async with app.state.sessionmaker() as db:
        kb = await db.scalar(select(KnowledgeBase).where(KnowledgeBase.name == "People I know"))
        if kb is None:
            return {}
        docs = (
            await db.scalars(
                select(Document).where(Document.kb_id == kb.id, Document.superseded_by.is_(None))
            )
        ).all()
        out = {}
        for d in docs:
            chunks = (await db.scalars(select(Chunk.text).where(Chunk.document_id == d.id))).all()
            out[d.title] = "\n".join(chunks)
        return out


async def _ingested(app, timeout: float = 30.0) -> None:
    from zerolag.knowledge import jobs as ingest
    from zerolag.knowledge.models import IngestJob

    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        async with app.state.sessionmaker() as db:
            rows = (await db.scalars(select(IngestJob.status))).all()
        if rows and all(r in ("done", "failed") for r in rows) and not ingest.runtime(app).running:
            assert set(rows) == {"done"}, rows
            return
        await asyncio.sleep(0.1)
    raise AssertionError("ingest jobs did not finish")


async def _steps(app, job_id: str, name: str) -> list[dict]:
    async with app.state.sessionmaker() as db:
        rows = (
            await db.scalars(
                select(AssistantStep)
                .where(AssistantStep.job_id == job_id, AssistantStep.name == name)
                .order_by(AssistantStep.seq)
            )
        ).all()
    return [jobs.unseal(r.body_json, app.state.settings) for r in rows]


def _data(result: str) -> dict:
    """The JSON inside a tool result's <untrusted_data> block."""
    inner = result.split("<untrusted_data>\n", 1)[1].rsplit("\n</untrusted_data>", 1)[0]
    return json.loads(inner)


async def _card(app, thread_id: str) -> tuple[Approval, list[ApprovalItem]]:
    (card,) = [b for k, b in await _messages(app, thread_id) if k == "approval"]
    async with app.state.sessionmaker() as db:
        approval = await db.get(Approval, card["approval_id"])
        items = (
            await db.scalars(
                select(ApprovalItem)
                .where(ApprovalItem.approval_id == approval.id)
                .order_by(ApprovalItem.position)
            )
        ).all()
    return approval, list(items)


async def _approve(app, owner: str, approval_id: str) -> None:
    async with app.state.sessionmaker() as db:
        await svc.decide(db, owner, approval_id, approve=True, settings=app.state.settings)
        await db.commit()
    await run_approved(app, approval_id)


async def _routine_thread(app, employee: Employee, key: str) -> str:
    from zerolag.assistant.models import AssistantThread

    routine = (await _routines(app, employee))[key]
    async with app.state.sessionmaker() as db:
        return await db.scalar(
            select(AssistantThread.id).where(AssistantThread.routine_id == routine.id)
        )


# --- CI: the scripted model ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def kapp(app, kdb) -> AsyncIterator:
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder
    from zerolag_knowledge.retrieve.rerank import PassThroughReranker

    rt = ingest.runtime(app)
    rt.embedder, rt.reranker = FakeEmbedder(), PassThroughReranker()
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()
    await ingest.stop_jobs(app)


@pytest.fixture
def pypdf_only(monkeypatch):
    """Read PDFs with the parser's pypdf path: Docling's models are slow to load in CI. The
    live tests read them with Docling."""
    from zerolag_knowledge.ingest import parse as parse_mod

    def no_docling(path):
        raise RuntimeError("docling not loaded in tests")

    monkeypatch.setattr(parse_mod, "_parse_docling", no_docling)


def _profile_text(person: dict, ranked: dict, mail: list[dict]) -> str:
    subjects = "; ".join(sorted({m["subject"].removeprefix("Re: ") for m in mail})[:4])
    return (
        f"{person['name']} ({person['email']}) helps with {person['expertise']}. "
        f"We exchanged {ranked['sent'] + ranked['received']} emails in the last 12 months "
        f"(last on {ranked['last']}). Topics: {subjects}."
    )


async def test_who_i_know_profiles_the_eight_correspondents(kapp):
    app = kapp
    mailbox = _use_mailbox(app, page_cap=50)  # 120 messages: three pages
    owner = await _seeded_owner(app)
    employee = await _employee(app, owner, WHO_I_KNOW)
    ranked: dict[str, dict] = {}

    def read_each(messages):
        (result,) = _last_results(messages)
        out = _data(result)
        assert out["ok"] and out["messages_scanned"] == 120 and out["months"] == 12
        ranked.update({p["email"]: p for p in out["people"]})
        return [
            use(
                "app_run",
                {
                    "app": "gmail",
                    "action": et.FETCH_EMAILS,
                    "args": {"query": f"from:{email} OR to:{email}", "max_results": 50},
                },
                i,
            )
            for i, email in enumerate(ranked)
        ]

    def write_each(messages):
        results = _last_results(messages)
        assert len(results) == len(ranked)
        writes = []
        for i, (email, result) in enumerate(zip(ranked, results, strict=True)):
            mail = _data(result)["result"]["result"]["messages"]
            assert mail and all(email in m["sender"] + m["to"] for m in mail)
            assert all(m.get("messageText") for m in mail)  # bodies, not just headers
            person = PEOPLE[email]
            writes.append(
                use(
                    et.KNOWLEDGE_WRITE,
                    {
                        "base": "People I know",  # the base its plan names
                        "title": person["name"],
                        "text": _profile_text(person, ranked[email], mail),
                    },
                    i,
                )
            )
        return writes

    def done(messages):
        results = _last_results(messages)
        assert len(results) == 8 and all('"ok": true' in r for r in results)
        return [use("final_answer", {"text": "Profiled 8 people."}, 99)]

    script = Script(
        app,
        [PLAN],
        [use(et.PEOPLE_RANK, {"months": 12, "top": 25}, 1)],
        read_each,
        write_each,
        done,
    )
    job_id = await _run_routine(app, employee, "first_pass")
    job = await _until(app, job_id, "done", "error", "stopped", timeout=30)
    assert job.status == "done", job.error
    assert "Nobody is watching this run." in script.systems[0]  # a routine run
    # "important" = the 8 real correspondents, never a newsletter or no-reply sender
    assert set(ranked) == set(PEOPLE)
    assert all(p["sent"] >= 6 and p["received"] >= 6 for p in ranked.values())
    # the 12-month scan paged durably: three metadata pages through the gateway
    scans = [a for a in mailbox.actions_called(et.FETCH_EMAILS) if a.get("verbose") is False]
    assert [a.get("page_token") for a in scans] == [None, "p50", "p100"]
    assert "newer_than:12m" in scans[0]["query"]
    async with app.state.sessionmaker() as db:
        kept = await db.scalar(text("SELECT count(*) FROM employee_scan_pages"))
    assert kept == 3
    # one profile per person in "People I know", and nothing else
    await _ingested(app)
    profiles = await _profiles(app)
    assert set(profiles) == {p["name"] for p in PEOPLE.values()}
    assert "insurance law" in profiles["Priya Nair"]
    assert not any("Weekly" in t or "Digest" in t or "noreply" in t for t in profiles)
    # the profiles answer "who knows insurance law?" (Zerolag's search, as the employee's
    # knowledge_search tool runs it)
    from zerolag.knowledge.tool import search

    async with app.state.sessionmaker() as db:
        found = await search(db, app, owner, employee.project_id, "who knows insurance law?", 3)
    assert found["passages"] and found["passages"][0]["document"] == "Priya Nair"


EXPECTED_FILING = {
    "health": (
        "Documents/Insurance/Health",
        "Brightwater Health - Policy BWH-2026-448812 - 2026-04-01 to 2027-03-31.pdf",
    ),
    "car": (
        "Documents/Insurance/Car",
        "Northfield Motor - Policy NMI-77-30591 - 2026-06-15 to 2027-06-14.pdf",
    ),
    "bank": ("Documents/Bank", "Harbor Point Bank - Statement 4821 - 2026-10.pdf"),
}


async def test_documents_are_read_and_filed_after_one_approval(kapp, pypdf_only):
    app = kapp
    mailbox = _use_mailbox(app)
    owner = await _seeded_owner(app)
    employee = await _employee(app, owner, PAPERWORK)
    found: list[dict] = []

    def read_each(messages):
        (result,) = _last_results(messages)
        mail = _data(result)["result"]["result"]["messages"]
        found.extend(
            {"message_id": m["messageId"], "attachment_id": a["attachmentId"]}
            for m in mail
            for a in m["attachmentList"]
        )
        assert len(found) == 3
        return [use(et.ATTACHMENT_TEXT, f, i) for i, f in enumerate(found)]

    def file_all(messages):
        results = _last_results(messages)
        files = []
        for f, result in zip(found, results, strict=True):
            out = _data(result)
            assert out["ok"]
            doc = next(d for d in DOCS.values() if d["message_id"] == f["message_id"])
            for value in doc["details"].values():  # Level 4's parser found the key details
                assert value in out["text"], (doc["key"], value)
            folder, name = EXPECTED_FILING[doc["key"]]
            files.append({**f, "folder_path": folder, "name": name})
        return [use(et.DRIVE_FILE_ATTACHMENT, {"files": files}, 9)]

    def outcome(messages):
        (result,) = _last_results(messages)
        out = _data(result)  # the approval's outcome: each filing's result
        assert out["ok"] and len(out["items"]) == 3, out
        assert all(i["status"] == "ok" for i in out["items"]), out
        assert result.count('"filed": true') == 3
        return [use("final_answer", {"text": "Filed 3 documents."}, 10)]

    Script(
        app,
        [PLAN],
        [
            use(
                "app_run",
                {
                    "app": "gmail",
                    "action": et.FETCH_EMAILS,
                    "args": {"query": "has:attachment newer_than:12m", "max_results": 50},
                },
                1,
            )
        ],
        read_each,
        file_all,
        outcome,
    )
    job_id = await _run_routine(app, employee, "file_documents")
    await _until(app, job_id, "waiting", timeout=30)
    # one card, three filing items; nothing has touched Drive yet
    thread_id = await _routine_thread(app, employee, "file_documents")
    approval, items = await _card(app, thread_id)
    assert approval.summary == "File 3 email attachments in Google Drive"
    assert [(i.app, i.action, i.risk) for i in items] == [
        ("googledrive", composite.DRIVE_FILING, "write")
    ] * 3
    by_message = {
        svc.item_args(i, app.state.settings)["message_id"]: svc.item_args(i, app.state.settings)
        for i in items
    }
    for key, (folder, name) in EXPECTED_FILING.items():
        args = by_message[DOCS[key]["message_id"]]
        assert (args["folder_path"], args["name"], args["file_type"]) == (folder, name, "PDF")
        assert args["original_name"] == DOCS[key]["attachment_name"]
    assert not [c for c in mailbox.calls if c[1] == "googledrive"]
    assert mailbox.uploads == []
    # one approval: three uploads, each in its folder, with its name and its own bytes
    await _approve(app, owner, approval.id)
    job = await _until(app, job_id, "done", "error", "stopped", timeout=30)
    assert job.status == "done", job.error
    uploads = mailbox.actions_called(composite.UPLOAD_FILE)
    assert len(uploads) == 3
    filed = {
        u["file_to_upload"]["name"]: mailbox.folder_path(u["folder_to_upload_to"]) for u in uploads
    }
    assert filed == {name: folder for folder, name in EXPECTED_FILING.values()}
    assert sorted(u[4] for u in mailbox.uploads) == sorted(PDFS.values())
    async with app.state.sessionmaker() as db:
        statuses = (
            await db.scalars(
                select(ApprovalItem.status).where(ApprovalItem.approval_id == approval.id)
            )
        ).all()
        approvals = await db.scalar(select(func.count()).select_from(Approval))
    assert statuses == ["ok"] * 3 and approvals == 1


# --- ZEROLAG_LIVE=1: the real model through the gateway, the same seeded mailbox ------------------------


@pytest_asyncio.fixture
async def live_app(settings, kdb, tmp_path) -> AsyncIterator:
    """The app with real provider keys (from the environment: the repo .env, never printed),
    the test database, real embeddings and Docling, and the seeded mailbox as Composio."""
    from zerolag.app import create_app
    from zerolag.knowledge import jobs as ingest

    real = Settings(
        database_url=settings.database_url,
        zerolag_secret_key=settings.zerolag_secret_key,
        dbos_database_url=settings.dbos_database_url,
        knowledge_dir=tmp_path / "live-k",
    )
    assert real.anthropic_api_key.get_secret_value(), "the live tests need ANTHROPIC_API_KEY"
    app = create_app(real, upstream=None)
    await jobs.launch(app, **FAST)
    try:
        yield app
    finally:
        await jobs.shutdown()
        await ingest.stop_jobs(app)
        await app.state.engine.dispose()
        await app.state.upstream.aclose()


async def _spent(app, owner: str) -> Decimal:
    async with app.state.sessionmaker() as db:
        total = await db.scalar(
            select(func.coalesce(func.sum(UsageEvent.cost_usd), 0)).where(
                UsageEvent.owner_id == owner
            )
        )
    return Decimal(str(total))


def _report(name: str, **values: Any) -> None:
    print(f"\n[live] {name}: " + ", ".join(f"{k}={v}" for k, v in values.items()))


# The owner's daily cap: the employee's share (60%) is the run's hard spend stop, ~$5.
LIVE_CAP = (LIVE_BUDGET_USD / Decimal("0.60")).quantize(Decimal("0.01"))


@pytest.mark.live
@pytest.mark.skipif(not LIVE, reason="set ZEROLAG_LIVE=1")
async def test_live_who_knows_insurance_law(live_app):
    app = live_app
    mailbox = _use_mailbox(app)
    owner = await _seeded_owner(app, cap=LIVE_CAP)
    employee = await _employee(app, owner, WHO_I_KNOW)
    job_id = await _run_routine(app, employee, "first_pass")
    job = await _until(app, job_id, "done", "error", "stopped", timeout=1500)
    first_pass = await _spent(app, owner)
    _report("who-i-know first pass", status=job.status, usd=first_pass, steps=job.steps)
    assert job.status == "done", job.error
    assert await _steps(app, job_id, et.PEOPLE_RANK)
    await _ingested(app, timeout=600)
    profiles = await _profiles(app)
    _report("profiles", titles=sorted(profiles))
    names = {p["name"] for p in PEOPLE.values()}
    # the 8 correspondents are profiled, one profile each, and no newsletter or no-reply sender
    assert {n for n in names if any(n in t for t in profiles)} == names
    assert len(profiles) == 8, sorted(profiles)
    automated = (
        "Weekly",
        "Digest",
        "ShopMart",
        "Utilities",
        "Tax Tips",
        "RunClub",
        "Bank",
        "Insurance",
    )
    assert not [t for t in profiles if any(a in t for a in automated)]
    assert not mailbox.actions_called("GMAIL_SEND_EMAIL")
    # the person asks in the employee's chat
    chat = await jobs.start_job(
        app,
        owner_id=owner,
        thread_id=employee.chat_thread_id,
        kind=employee_spec.KIND,
        messages=[{"role": "user", "content": "who knows insurance law?"}],
        agent_id=employee.project_id,
    )
    job = await _until(app, chat, "done", "error", "stopped", timeout=600)
    total = await _spent(app, owner)
    answers = [b["text"] for k, b in await _messages(app, employee.chat_thread_id) if k == "result"]
    _report("who knows insurance law", status=job.status, usd=total, answer=answers[-1:])
    assert job.status == "done", job.error
    assert total <= LIVE_BUDGET_USD
    assert "Priya Nair" in answers[-1]
    # ...from her profile: the search the employee ran returned it
    searches = await _steps(app, chat, "knowledge_search")
    cited = {
        p.get("document")
        for s in searches
        for p in (((s.get("result") or {}).get("result") or {}).get("passages") or [])
    }
    _report("knowledge_search", calls=len(searches), documents=sorted(d for d in cited if d))
    assert any(d and "Priya Nair" in d for d in cited)


def _has_period(name: str, start: str, end: str) -> bool:
    """The file name says the period: the end year and the start or end month (any form)."""
    low = name.lower()
    months = []
    for day in (start, end):
        moment = datetime.strptime(day, "%d %B %Y")
        months += [
            moment.strftime("%B").lower(),
            moment.strftime("%b").lower(),
            moment.strftime("%m"),
        ]
    end_year = end.rsplit(" ", 1)[1]
    return end_year in low and any(m in low for m in months)


@pytest.mark.live
@pytest.mark.skipif(not LIVE, reason="set ZEROLAG_LIVE=1")
async def test_live_documents_card_has_the_right_details(live_app):
    app = live_app
    mailbox = _use_mailbox(app)
    owner = await _seeded_owner(app, cap=LIVE_CAP)
    employee = await _employee(app, owner, PAPERWORK)
    job_id = await _run_routine(app, employee, "file_documents")
    job = await _until(app, job_id, "waiting", "done", "error", "stopped", timeout=1500)
    spent = await _spent(app, owner)
    _report("documents to the card", status=job.status, usd=spent, steps=job.steps)
    assert job.status == "waiting", job.error
    assert not [c for c in mailbox.calls if c[1] == "googledrive"] and mailbox.uploads == []
    thread_id = await _routine_thread(app, employee, "file_documents")
    approval, items = await _card(app, thread_id)
    shown = [(i.label, svc.item_args(i, app.state.settings)) for i in items]
    _report(
        "card",
        summary=approval.summary,
        items=[(a["folder_path"], a["name"]) for _, a in shown],
    )
    assert len(items) == 3
    for key, doc in DOCS.items():
        (args,) = [a for _, a in shown if a["message_id"] == doc["message_id"]]
        d = doc["details"]
        name = args["name"]
        assert d["provider"].split()[0].lower() in name.lower(), (key, name)
        assert d["number"].lower() in name.lower(), (key, name)
        assert _has_period(name, d["start"], d["end"]), (key, name)
        assert args["folder_path"].startswith("Documents/"), (key, args["folder_path"])
        assert args["file_type"] == "PDF" and name.endswith(".pdf")
    folders = {a["folder_path"] for _, a in shown}
    assert len(folders) >= 2  # insurance and bank apart
    # one approval files every document
    await _approve(app, owner, approval.id)
    job = await _until(app, job_id, "done", "error", "stopped", timeout=600)
    total = await _spent(app, owner)
    _report("documents filed", status=job.status, usd=total)
    assert total <= LIVE_BUDGET_USD
    uploads = mailbox.actions_called(composite.UPLOAD_FILE)
    assert len(uploads) == 3
    assert sorted(u[4] for u in mailbox.uploads) == sorted(PDFS.values())
    filed = {
        u["file_to_upload"]["name"]: mailbox.folder_path(u["folder_to_upload_to"]) for u in uploads
    }
    assert filed == {a["name"]: a["folder_path"] for _, a in shown}
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Approval)) == 1
