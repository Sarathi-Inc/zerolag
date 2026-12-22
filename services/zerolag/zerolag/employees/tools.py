"""AI employees' own tools: people ranking, attachment text, knowledge writes, Drive filing.

Each runs in-process in the employee's job (`JobTool.run`). App work goes through the tool
gateway with `ctx.call_tool` (`app_run`, `app_propose`), as the employee's identity, so its
permissions, rate limits, approvals, audit and metering apply. Results reach the model as
untrusted data (the employee spec wraps every tool but Zerolag's bookkeeping ones).

- `people_rank {months, top}` pages Gmail headers in code (the pages never reach the model),
  checkpointing each page in `employee_scan_pages` so a run cut off mid-scan resumes without
  fetching again, and ranks the people the owner exchanges mail with. A read: no approval.
- `attachment_text {message_id, attachment_id, file_name?}` downloads one attachment and reads
  it with Level 4's parser; the text, at most 30,000 characters.
- `knowledge_write {base, title, text}` writes a document into one of the company knowledge
  bases its plan names (activation creates and connects them; a base still missing is created
  and connected here; a connection the owner turned off stays off, and nothing is written). A
  plan with no knowledge bases can't write knowledge. The document's file
  name comes from its title, so writing a title again makes a new version that replaces the
  old one. Zerolag's own knowledge, not an app: no approval, except from an outside task
  (`AssistantJob.outside`): then one card (app `knowledge`), written by the approvals
  executor once approved (`write_document`). At most 200 per run.
- `drive_file_attachment {message_id, attachment_id, folder_path, name}` (or `files: [...]`)
  asks to save attachments in Google Drive: one `app_propose` card, one item per file, each the
  composite action `ZEROLAG_DRIVE_FILE_ATTACHMENT` (`connections/composite.py`), a write. The
  job waits on the card; files of the wrong type or too big are left out with a note.
"""

import asyncio
import hashlib
import tempfile
from collections import Counter
from datetime import UTC, datetime, timedelta
from email.utils import getaddresses, parseaddr
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantStep, AssistantThread
from zerolag.connections import approvals, composite
from zerolag.connections import tools as app_tools
from zerolag.employees.models import EmployeeScanPage
from zerolag.ids import new_id

PEOPLE_RANK = "people_rank"
ATTACHMENT_TEXT = "attachment_text"
KNOWLEDGE_WRITE = "knowledge_write"
DRIVE_FILE_ATTACHMENT = "drive_file_attachment"

GMAIL = "gmail"
FETCH_EMAILS = "GMAIL_FETCH_EMAILS"
FETCH_MESSAGE = "GMAIL_FETCH_MESSAGE_BY_MESSAGE_ID"
GET_PROFILE = "GMAIL_GET_PROFILE"

PAGE_SIZE = 500  # Gmail's largest page: fewer gateway calls per scan
MAX_PAGES = 40  # 20,000 messages at most per scan
MAX_MONTHS = 12
MAX_TOP = 50
HALF_LIFE_DAYS = 90.0  # a message's weight halves every 90 days
SCAN_KEEP = timedelta(days=7)
TEXT_CAP = 30_000
TEXT_CUT = "[The text was cut at 30,000 characters.]"
MAX_WRITES = 200  # knowledge writes per run
MAX_KB_DOCUMENTS = 200  # as an upload: knowledge/routes.MAX_DOCUMENTS
MAX_TITLE = 120
MAX_TEXT = 200_000

FAILED = "That didn't work. Try again."
BAD_INPUT = "Those details aren't valid."
NO_ATTACHMENT = "That attachment wasn't found in the email. Give its file name."
CANT_READ = "That file couldn't be read."
WRONG_KIND = "That kind of file can't be read."
NOT_ITS_BASE = (
    "This AI employee can only write to its own knowledge bases. Add that one to its plan first."
)
NO_BASES = "This AI employee has no knowledge base in its plan to save to."
CANT_WRITE = "You can't add documents to {name}."
BASE_OFF = "That knowledge base is turned off for this AI employee."
TOO_MANY_WRITES = f"This run has written {MAX_WRITES} documents, the most one run can."
KB_FULL = f"That knowledge base already holds {MAX_KB_DOCUMENTS} documents."
NOTHING_TO_FILE = "None of those files can be filed."

_AUTOMATED_LOCAL = ("noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon")


# --- the gateway, from code ------------------------------------------------------------------


async def _app(
    ctx: jobs.JobContext, app: str, action: str, args: dict, *, whole: bool = False
) -> tuple[dict | None, str | None]:
    """One `app_run` through the gateway: (the app's result, None) or (None, the sentence).
    `whole`: the result read in code, never shown to the model, so not cut at 50,000."""
    if whole:
        with app_tools.uncapped():
            body = await ctx.call_tool(
                app_tools.APP_RUN, {"app": app, "action": action, "args": args}
            )
    else:
        body = await ctx.call_tool(app_tools.APP_RUN, {"app": app, "action": action, "args": args})
    if not isinstance(body, dict) or not body.get("ok"):
        error = body.get("error") if isinstance(body, dict) else None
        return None, error if isinstance(error, str) else FAILED
    inner = body.get("result") if isinstance(body.get("result"), dict) else {}
    if not inner.get("ok"):
        error = inner.get("error")
        return None, error if isinstance(error, str) else FAILED
    out = inner.get("result")
    return (out if isinstance(out, dict) else {}), None


def _refused(sentence: str, **kw: Any) -> jobs.ToolOutcome:
    return jobs.ToolOutcome({"ok": False, "error": sentence, **kw})


def _headers(message: dict) -> dict[str, str]:
    payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
    found: dict[str, str] = {}
    for h in payload.get("headers") or []:
        if isinstance(h, dict) and isinstance(h.get("name"), str):
            found.setdefault(h["name"].lower(), str(h.get("value") or ""))
    return found


def _when(message: dict) -> float | None:
    raw = message.get("messageTimestamp")
    if isinstance(raw, str) and raw:
        try:
            moment = datetime.fromisoformat(raw)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            return moment.timestamp()
        except ValueError:
            pass
    internal = message.get("internalDate")
    try:
        return int(internal) / 1000 if internal is not None else None
    except (TypeError, ValueError):
        return None


# --- people_rank ------------------------------------------------------------------------------


def _addr(name: str, email: str) -> list[str] | None:
    email = email.strip().lower()
    if "@" not in email or len(email) > 320:
        return None
    return [" ".join(name.split())[:200], email]


def _compact(message: dict) -> dict | None:
    """What the ranking needs of one message: from, to/cc, sent or not, when, automated."""
    if not isinstance(message, dict):
        return None
    headers = _headers(message)
    sender = message.get("sender") or headers.get("from") or ""
    name, email = parseaddr(str(sender))
    who = _addr(name, email)
    if who is None:
        return None
    to = [str(message.get("to") or headers.get("to") or ""), headers.get("cc", "")]
    recipients = [a for n, e in getaddresses(to) if (a := _addr(n, e)) is not None]
    labels = message.get("labelIds") if isinstance(message.get("labelIds"), list) else []
    automated = (
        "list-unsubscribe" in headers
        or headers.get("precedence", "").strip().lower() in ("bulk", "list", "junk")
        or headers.get("auto-submitted", "no").strip().lower() not in ("", "no")
    )
    return {
        "from": who,
        "to": recipients,
        "sent": "SENT" in labels,
        "ts": _when(message),
        "auto": automated,
    }


def _automated_address(email: str) -> bool:
    local = email.split("@", 1)[0]
    return any(word in local for word in _AUTOMATED_LOCAL)


def rank(rows: list[dict], own: set[str], top: int, now: float) -> list[dict]:
    """People by recency-weighted mail in both directions: those the owner both wrote to and
    heard from first, then by weight. Automated senders and the owner's own addresses never
    appear."""
    own = {e.lower() for e in own}
    automated: set[str] = set()
    people: dict[str, dict] = {}

    def person(name: str, email: str, ts: float | None) -> dict:
        p = people.setdefault(
            email, {"name": "", "email": email, "sent": 0, "received": 0, "last": 0.0, "w": 0.0}
        )
        if name and (ts or 0) >= p["last"]:
            p["name"] = name
        if ts:
            p["last"] = max(p["last"], ts)
            p["w"] += 0.5 ** (max(now - ts, 0) / 86400 / HALF_LIFE_DAYS)
        else:
            p["w"] += 0.01
        return p

    for row in rows:
        name, email = row["from"]
        ts = row.get("ts")
        if row["sent"] or email in own:
            for r_name, r_email in row["to"]:
                if r_email not in own:
                    person(r_name, r_email, ts)["sent"] += 1
            continue
        if row.get("auto") or _automated_address(email):
            automated.add(email)
            continue
        person(name, email, ts)["received"] += 1
    ranked = [
        p
        for e, p in people.items()
        if e not in own and e not in automated and not _automated_address(e)
    ]
    ranked.sort(key=lambda p: (p["sent"] > 0 and p["received"] > 0, p["w"]), reverse=True)
    return [
        {
            "name": p["name"] or p["email"].split("@", 1)[0],
            "email": p["email"],
            "sent": p["sent"],
            "received": p["received"],
            "last": datetime.fromtimestamp(p["last"], UTC).date().isoformat()
            if p["last"]
            else None,
        }
        for p in ranked[:top]
    ]


def _query(months: int) -> str:
    # Promotions, social and forum mail is automated: leaving it out saves pages.
    return f"newer_than:{months}m -category:promotions -category:social -category:forums"


async def _page(ctx: jobs.JobContext, query_hash: str, token: str) -> dict | None:
    async with ctx.app.state.sessionmaker() as db:
        row = await db.get(EmployeeScanPage, (ctx.agent_id, query_hash, token))
    return jobs.unseal(row.data, ctx.settings) if row is not None else None


async def _keep_page(ctx: jobs.JobContext, query_hash: str, token: str, page: dict) -> None:
    async with ctx.app.state.sessionmaker() as db:
        await db.execute(
            insert(EmployeeScanPage)
            .values(
                agent_id=ctx.agent_id,
                query_hash=query_hash,
                page_token=token,
                data=jobs.seal(page, ctx.settings),
                created_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing()
        )
        await db.commit()


async def _own_address(ctx: jobs.JobContext) -> str | None:
    """The owner's address from their Gmail profile, when the employee may read it."""
    out, _ = await _app(ctx, GMAIL, GET_PROFILE, {})
    data = (out or {}).get("response_data")
    email = (data if isinstance(data, dict) else out or {}).get("emailAddress")
    return email.strip().lower() if isinstance(email, str) and "@" in email else None


async def people_rank(ctx: jobs.JobContext, data: dict) -> jobs.ToolOutcome:
    months, top = data.get("months", MAX_MONTHS), data.get("top", 25)
    if (
        isinstance(months, bool)
        or not isinstance(months, int)
        or not 1 <= months <= MAX_MONTHS
        or isinstance(top, bool)
        or not isinstance(top, int)
        or not 1 <= top <= MAX_TOP
    ):
        return _refused(BAD_INPUT)
    query = _query(months)
    # One run's scan: a run cut off mid-scan finds its pages again; another run starts afresh.
    query_hash = hashlib.sha256(f"{ctx.job_id}|{query}|{PAGE_SIZE}".encode()).hexdigest()
    async with ctx.app.state.sessionmaker() as db:
        await db.execute(
            delete(EmployeeScanPage).where(
                EmployeeScanPage.agent_id == ctx.agent_id,
                EmployeeScanPage.created_at < datetime.now(UTC) - SCAN_KEEP,
            )
        )
        await db.commit()
    rows: list[dict] = []
    token = ""
    pages = 0
    complete = False
    while pages < MAX_PAGES:
        page = await _page(ctx, query_hash, token)
        if page is None:
            args: dict[str, Any] = {
                "query": query,
                "max_results": PAGE_SIZE,
                "verbose": False,
                "include_payload": True,
            }
            if token:
                args["page_token"] = token
            out, error = await _app(ctx, GMAIL, FETCH_EMAILS, args, whole=True)
            if error is not None:
                return _refused(error)
            assert out is not None
            messages = out.get("messages") if isinstance(out.get("messages"), list) else []
            nxt = out.get("nextPageToken")
            page = {
                "rows": [c for m in messages if (c := _compact(m)) is not None],
                "next": nxt if isinstance(nxt, str) and nxt else None,
            }
            await _keep_page(ctx, query_hash, token, page)
        rows.extend(page["rows"])
        pages += 1
        if not page["next"]:
            complete = True
            break
        token = page["next"]
    own: set[str] = set()
    profile = await _own_address(ctx)
    if profile:
        own.add(profile)
    senders = Counter(r["from"][1] for r in rows if r["sent"])
    if not profile and senders:  # no profile: the address the sent mail comes from most
        own.add(senders.most_common(1)[0][0])
    own |= set(senders)  # every address the owner sends from is theirs
    result: dict[str, Any] = {
        "ok": True,
        "people": rank(rows, own, top, datetime.now(UTC).timestamp()),
        "messages_scanned": len(rows),
        "months": months,
    }
    if not complete:
        result["note"] = f"Only the newest {len(rows)} messages were scanned."
    return jobs.ToolOutcome(result)


# --- attachment_text ----------------------------------------------------------------------------


def _attachments(message: dict) -> list[dict]:
    """[{id, name, mime, size}] from a fetched message (its attachment list or its parts)."""
    found: list[dict] = []
    for a in message.get("attachmentList") or []:
        if isinstance(a, dict):
            found.append(
                {
                    "id": a.get("attachmentId") or a.get("attachment_id") or a.get("id"),
                    "name": a.get("filename") or a.get("name") or "",
                    "mime": a.get("mimeType") or a.get("mimetype") or "",
                    "size": a.get("size") or (a.get("body") or {}).get("size") or 0,
                }
            )

    def walk(part: Any) -> None:
        if not isinstance(part, dict):
            return
        body = part.get("body") if isinstance(part.get("body"), dict) else {}
        if part.get("filename") and body.get("attachmentId"):
            found.append(
                {
                    "id": body["attachmentId"],
                    "name": part["filename"],
                    "mime": part.get("mimeType") or "",
                    "size": body.get("size") or 0,
                }
            )
        for child in part.get("parts") or []:
            walk(child)

    if not found:
        walk(message.get("payload"))
    for a in found:
        try:
            a["size"] = int(a["size"] or 0)
        except (TypeError, ValueError):
            a["size"] = 0
    return found


async def _message(ctx: jobs.JobContext, message_id: str) -> tuple[dict | None, str | None]:
    out, error = await _app(
        ctx, GMAIL, FETCH_MESSAGE, {"message_id": message_id, "format": "full"}, whole=True
    )
    if error is not None:
        return None, error
    assert out is not None
    subject = out.get("subject") or _headers(out).get("subject") or ""
    return {"subject": " ".join(str(subject).split())[:300], "attachments": _attachments(out)}, None


def _pick(attachments: list[dict], attachment_id: str) -> dict | None:
    hit = next((a for a in attachments if a["id"] == attachment_id), None)
    if hit is None and len(attachments) == 1:
        # Gmail may give one attachment a new id on every fetch.
        hit = attachments[0]
    return hit


def _read(path: Path) -> str:
    from zerolag_knowledge.ingest.parse import parse

    parsed = parse(path)
    return "\n\n".join(b.text for b in parsed.blocks if b.text and b.text.strip())


async def attachment_text(ctx: jobs.JobContext, data: dict) -> jobs.ToolOutcome:
    from zerolag_knowledge.ingest.parse import SUPPORTED_SUFFIXES, ParseError

    message_id, attachment_id = data.get("message_id"), data.get("attachment_id")
    if not isinstance(message_id, str) or not isinstance(attachment_id, str):
        return _refused(BAD_INPUT)
    name = composite.clean_name(data.get("file_name"))
    size = 0
    if not name:
        meta, error = await _message(ctx, message_id)
        if error is not None:
            return _refused(error)
        assert meta is not None
        hit = _pick(meta["attachments"], attachment_id)
        if hit is None or not hit["name"]:
            return _refused(NO_ATTACHMENT)
        name, size = composite.clean_name(hit["name"]), hit["size"]
    suffix = PurePosixPath(name.lower()).suffix
    if suffix not in SUPPORTED_SUFFIXES:
        return _refused(WRONG_KIND)
    if size > composite.MAX_FILE_BYTES:
        return _refused("This file is over 20 MB, so it can't be read.")
    out, error = await _app(
        ctx,
        GMAIL,
        composite.GET_ATTACHMENT,
        {"message_id": message_id, "attachment_id": attachment_id, "file_name": name},
        whole=True,  # its download link is read here, never shown to the model
    )
    if error is not None:
        return _refused(error)
    _, _, url = composite.attachment_ref(out)
    try:
        content = await composite.download(
            ctx.app, url, composite.MAX_FILE_BYTES, "This file is over 20 MB, so it can't be read."
        )
    except composite.FileError as exc:
        return _refused(str(exc))
    with tempfile.TemporaryDirectory(prefix="zl-attachment-") as tmp:
        path = Path(tmp) / f"attachment{suffix}"
        path.write_bytes(content)
        try:
            text = await asyncio.to_thread(_read, path)
        except ParseError:
            return _refused(CANT_READ)
    truncated = len(text) > TEXT_CAP
    if truncated:
        text = text[:TEXT_CAP] + "\n" + TEXT_CUT
    return jobs.ToolOutcome({"ok": True, "name": name, "text": text, "truncated": truncated})


# --- knowledge_write ----------------------------------------------------------------------------


def document_filename(title: str) -> str:
    """The file a title is written to: the same title, the same file (so a new version)."""
    text = "".join(" " if c in '/\\:*?"<>|' or not c.isprintable() else c for c in title)
    text = " ".join(text.split()).lstrip(".").strip()[:MAX_TITLE]
    return f"{text or 'Note'}.md"


async def _writes_so_far(ctx: jobs.JobContext) -> int:
    async with ctx.app.state.sessionmaker() as db:
        return int(
            await db.scalar(
                select(func.count())
                .select_from(AssistantStep)
                .where(
                    AssistantStep.job_id == ctx.job_id,
                    AssistantStep.kind == "tool",
                    AssistantStep.name == KNOWLEDGE_WRITE,
                    AssistantStep.status == "done",
                )
            )
            or 0
        )


def _fold(name: str) -> str:
    return " ".join(name.split()).casefold()


async def _writable_bases(app: Any, owner_id: str, agent_id: str) -> set[str]:
    """The bases this employee may write to: only the ones its plan names (folded), and only
    in its owner's own runs. A person using it through a share writes to no knowledge base
    (shared writing is a later plan's wiki)."""
    from zerolag.employees.identity import load_plan
    from zerolag.employees.models import Employee

    names: set[str] = set()
    async with app.state.sessionmaker() as db:
        employee = await db.scalar(select(Employee).where(Employee.project_id == agent_id))
        if employee is not None and employee.owner_id == owner_id:
            plan = await load_plan(db, employee.project_id, employee.prd_version)
            names |= {_fold(n) for n in plan.knowledge_bases}
    return names


async def _base_refusal(app: Any, owner_id: str, agent_id: str, base: str) -> str | None:
    writable = await _writable_bases(app, owner_id, agent_id)
    if not writable:
        return NO_BASES
    if _fold(base) not in writable:
        return NOT_ITS_BASE
    async with app.state.sessionmaker() as db:
        try:
            await _write_target(db, owner_id, base)
        except _CantWrite as exc:
            return str(exc)
    return None


async def _held(ctx: jobs.JobContext) -> tuple[bool, str | None]:
    """Whether the job's writes wait for the owner (an outside task's, or a collaborator's in
    a helper thread), and that collaborator. Fails closed: a job or thread that isn't found
    counts."""
    async with ctx.app.state.sessionmaker() as db:
        found = (
            await db.execute(
                select(AssistantJob.outside, AssistantThread.helper_user_id)
                .join(AssistantThread, AssistantThread.id == AssistantJob.thread_id)
                .where(AssistantJob.id == ctx.job_id, AssistantThread.id == ctx.thread_id)
            )
        ).first()
    if found is None:
        return True, None
    outside, helper_user_id = found
    return outside is not False or helper_user_id is not None, helper_user_id


async def knowledge_write(ctx: jobs.JobContext, data: dict) -> jobs.ToolOutcome:
    base = data.get("base")
    title, text = data.get("title"), data.get("text")
    if not all(isinstance(v, str) and v.strip() for v in (base, title, text)):
        return _refused(BAD_INPUT)
    base = " ".join(base.split())[:100]
    title = " ".join(title.split())[:MAX_TITLE]
    if len(text) > MAX_TEXT:
        return _refused(f"A document can hold at most {MAX_TEXT:,} characters.")
    if await _writes_so_far(ctx) >= MAX_WRITES:
        return _refused(TOO_MANY_WRITES)
    held, helper_user_id = await _held(ctx)
    if not held:
        return jobs.ToolOutcome(
            await write_document(
                ctx.app,
                owner_id=ctx.owner_id,
                agent_id=ctx.agent_id,
                base=base,
                title=title,
                text=text,
            )
        )
    # An outside task's or a helper thread's write waits for the owner: one card; the
    # executor writes it once approved (`connections/executor.py`), re-checking the base then.
    if sentence := await _base_refusal(ctx.app, ctx.owner_id, ctx.agent_id, base):
        return _refused(sentence)
    label = f'Save "{title}" to {base}'
    try:
        async with ctx.app.state.sessionmaker() as db:
            approval = await approvals.create(
                db,
                owner_id=ctx.owner_id,
                agent_id=ctx.agent_id,
                token_id=None,
                summary=label[:500],
                items=[
                    approvals.ItemIn(
                        app=approvals.KNOWLEDGE_APP,
                        action=approvals.KNOWLEDGE_WRITE_ACTION,
                        risk="write",
                        args={"base": base, "title": title, "text": text},
                        label=label[:200],
                    )
                ],
                settings=ctx.settings,
                requested_by=helper_user_id,
            )
            approval_id = approval.id
            await db.commit()
    except approvals.ApprovalError as exc:
        return _refused(str(exc))
    # Shaped as the gateway's answer: the employee's hook posts the card and waits on it.
    return jobs.ToolOutcome(
        {
            "ok": True,
            "result": {
                "ok": False,
                "status": "approval_required",
                "approval_id": approval_id,
                "message": (
                    approvals.MSG_WAITING_OWNER if helper_user_id else approvals.MSG_WAITING
                ),
            },
        }
    )


class _CantWrite(Exception):
    """The plan names a collection the owner may read but not change."""


async def _write_target(db: Any, owner_id: str, base: str) -> Any:
    """The collection of this name (folded) the plan's name means: the first match in the
    order a name is matched (`attachable_bases`): their own personal ones, the company's, their
    departments', then ones shared with them. Never one only because it is stored under their
    account (a group collection stays there after they leave its group). None: no collection
    of that name is attachable, and the caller makes a personal one. Raises `_CantWrite` when
    the first match is one the owner can't change: a same-named personal collection would
    shadow it."""
    from zerolag.accounts.models import User
    from zerolag.knowledge.plan import attachable_bases
    from zerolag.orgs.access import wiki_level

    user = await db.get(User, owner_id)
    if user is None:
        return None
    for kb, origin in await attachable_bases(db, owner_id):
        if _fold(kb.name) != _fold(base):
            continue
        if origin == "yours" or await wiki_level(db, user, kb) in ("manage", "edit"):
            return kb
        raise _CantWrite(CANT_WRITE.format(name=kb.name))
    return None


async def write_document(
    app: Any, *, owner_id: str, agent_id: str, base: str, title: str, text: str
) -> dict:
    """Write one document into one of the employee's own knowledge bases: `{"ok": True, ...}`,
    or `{"ok": False, "error": sentence}`. Called by `knowledge_write`, and by the approvals
    executor for an outside task's write the owner approved (so the plan's bases are checked
    here, as of now)."""
    from zerolag.knowledge import jobs as ingest
    from zerolag.knowledge.models import AgentConnection, IngestJob
    from zerolag_knowledge.models import Document, KnowledgeBase

    if not all(isinstance(v, str) and v.strip() for v in (base, title, text)):
        return {"ok": False, "error": BAD_INPUT}
    if sentence := await _base_refusal(app, owner_id, agent_id, base):
        return {"ok": False, "error": sentence}
    filename = document_filename(title)
    settings = app.state.settings
    with tempfile.TemporaryDirectory(prefix="zl-knowledge-") as tmp:
        source = Path(tmp) / filename
        source.write_text(f"# {title}\n\n{text.strip()}\n", encoding="utf-8")
        async with app.state.sessionmaker() as db:
            # The base, created when missing (one owner's bases one at a time, as activation
            # does), and connected to this employee when it isn't yet. A connection the owner
            # turned off stays off: then nothing is written.
            key = f"company_kb:{owner_id}"
            await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(key))))
            try:
                kb = await _write_target(db, owner_id, base)
            except _CantWrite as exc:
                await db.rollback()
                return {"ok": False, "error": str(exc)}
            if kb is None:
                kb = KnowledgeBase(id=new_id("kb"), account_id=owner_id, name=base, level="company")
                db.add(kb)
                await db.flush()
            kb_id, kb_name, stored_under = kb.id, kb.name, kb.account_id
            await db.execute(
                insert(AgentConnection)
                .values(agent_id=agent_id, kb_id=kb_id, enabled=True)
                .on_conflict_do_nothing(index_elements=["agent_id", "kb_id"])
            )
            enabled = await db.scalar(
                select(AgentConnection.enabled).where(
                    AgentConnection.agent_id == agent_id, AgentConnection.kb_id == kb_id
                )
            )
            if not enabled:
                await db.rollback()
                return {"ok": False, "error": BASE_OFF}
            # As an upload does: count under the base's lock.
            await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(kb_id))))
            known = set(
                await db.scalars(
                    select(Document.filename).where(
                        Document.kb_id == kb_id, Document.superseded_by.is_(None)
                    )
                )
            )
            known |= set(
                await db.scalars(
                    select(IngestJob.filename).where(
                        IngestJob.kb_id == kb_id,
                        IngestJob.document_id.is_(None),
                        IngestJob.status.in_(("queued", "running")),
                        IngestJob.filename.is_not(None),
                    )
                )
            )
            replaced = filename in known
            if not replaced and len(known) >= MAX_KB_DOCUMENTS:
                await db.rollback()
                return {"ok": False, "error": KB_FULL}
            # Stored under the collection's own account; the owner pays for it.
            job = await ingest.enqueue(
                db,
                stored_under,
                kb_id,
                source,
                filename,
                settings=settings,
                commit=False,
                payer_id=owner_id,
            )
            try:
                await db.commit()
            except BaseException:
                ingest.remove_job_dirs(settings, stored_under, kb_id, [job.id])
                raise
    ingest.kick(app)
    return {"ok": True, "base": kb_name, "title": title, "replaced": replaced, "status": "queued"}


# --- drive_file_attachment ------------------------------------------------------------------------


def _files(data: dict) -> list[dict] | None:
    files = data.get("files")
    if files is None:
        files = [{k: data.get(k) for k in ("message_id", "attachment_id", "folder_path", "name")}]
    if not isinstance(files, list) or not 1 <= len(files) <= composite_max_items():
        return None
    clean: list[dict] = []
    for f in files:
        if not isinstance(f, dict):
            return None
        message_id, attachment_id = f.get("message_id"), f.get("attachment_id")
        name = composite.clean_name(f.get("name"))
        if not isinstance(message_id, str) or not message_id:
            return None
        if not isinstance(attachment_id, str) or not attachment_id or not name:
            return None
        try:
            segments = composite.folder_segments(f.get("folder_path") or "")
        except composite.FileError:
            return None
        clean.append(
            {
                "message_id": message_id,
                "attachment_id": attachment_id,
                "folder_path": "/".join(segments),
                "name": name,
            }
        )
    return clean


def composite_max_items() -> int:
    from zerolag.connections.approvals import MAX_ITEMS

    return MAX_ITEMS


def _label(f: dict) -> str:
    """What the card says: the destination, the real attachment (its own name when the saved
    name differs, and its type), and the email it came from."""
    folder = f["folder_path"] or "My Drive"
    real = f["file_type"]
    if f["original_name"] != f["name"]:
        real = f'attachment "{f["original_name"]}", {real}'
    label = f'Save "{f["name"]}" to {folder} ({real}'
    if f.get("subject"):
        label += f', from "{f["subject"]}"'
    return (label + ")")[:200]


async def drive_file_attachment(ctx: jobs.JobContext, data: dict) -> jobs.ToolOutcome:
    files = _files(data)
    if files is None:
        return _refused(BAD_INPUT)
    # Each email once: its subject for the card, its attachments' types and sizes.
    messages: dict[str, dict] = {}
    for message_id in dict.fromkeys(f["message_id"] for f in files):
        meta, error = await _message(ctx, message_id)
        if error is not None:
            return _refused(error)
        assert meta is not None
        messages[message_id] = meta
    asks: list[dict] = []
    skipped: list[dict] = []
    for f in files:
        meta = messages[f["message_id"]]
        # The real attachment decides (its own name and type), never the name asked for.
        hit = _pick(meta["attachments"], f["attachment_id"])
        real = composite.real_type(hit["name"], hit["mime"]) if hit else None
        saved_as = composite.destination_name(f["name"], real) if real else None
        note = None
        if hit is None:
            note = composite.UNCHECKED
        elif real is None:
            note = composite.WRONG_TYPE
        elif saved_as is None:
            note = composite.MISMATCH
        elif hit["size"] > composite.MAX_FILE_BYTES:
            note = composite.TOO_BIG
        elif hit["size"] > composite.DRIVE_UPLOAD_MAX:
            note = composite.TOO_BIG_FOR_DRIVE
        if note:
            skipped.append({"name": f["name"], "note": note})
            continue
        assert hit is not None and real is not None and saved_as is not None
        asks.append(
            {
                **f,
                "name": saved_as,
                "subject": meta["subject"],
                "original_name": composite.clean_name(hit["name"]) or saved_as,
                "file_type": composite.type_name(real),
            }
        )
    if not asks:
        return _refused(NOTHING_TO_FILE, skipped=skipped)
    count = len(asks)
    summary = f"File {count} email attachment{'s' if count != 1 else ''} in Google Drive"
    body = await ctx.call_tool(
        app_tools.APP_PROPOSE,
        {
            "summary": summary,
            "actions": [
                {
                    "app": composite.DRIVE,
                    "action": composite.DRIVE_FILING,
                    "args": {
                        "folder_path": a["folder_path"],
                        "name": a["name"],
                        "subject": a["subject"],
                        "original_name": a["original_name"],
                        "file_type": a["file_type"],
                        "message_id": a["message_id"],
                        "attachment_id": a["attachment_id"],
                    },
                    "label": _label(a),
                }
                for a in asks
            ],
        },
    )
    # The gateway's answer as it is: the employee's hook turns `approval_required` into a
    # wait on the card. What was left out travels with it.
    if skipped and isinstance(body, dict) and isinstance(body.get("result"), dict):
        body["result"]["skipped"] = skipped
    return jobs.ToolOutcome(body if isinstance(body, dict) else {"ok": False, "error": FAILED})


# --- the tools ----------------------------------------------------------------------------------

_ID = {"type": "string", "minLength": 1, "maxLength": 2000}
_FILE = {
    "type": "object",
    "properties": {
        "message_id": _ID,
        "attachment_id": _ID,
        "folder_path": {"type": "string", "maxLength": 1000},
        "name": {"type": "string", "minLength": 1, "maxLength": composite.MAX_NAME},
    },
    "required": ["message_id", "attachment_id", "name"],
    "additionalProperties": False,
}

TOOLS = (
    jobs.JobTool(
        PEOPLE_RANK,
        (
            "Rank the people the owner exchanges email with over the last months (up to 12), "
            "by mail in both directions and how recent it is, leaving out newsletters, no-reply "
            "senders and the owner's own addresses. Returns name, email, sent, received and "
            "the last date for each. Reading mail only: no approval."
        ),
        {
            "type": "object",
            "properties": {
                "months": {"type": "integer", "minimum": 1, "maximum": MAX_MONTHS, "default": 12},
                "top": {"type": "integer", "minimum": 1, "maximum": MAX_TOP, "default": 25},
            },
            "additionalProperties": False,
        },
        people_rank,
        repeatable=True,  # a read; its pages are checkpointed
    ),
    jobs.JobTool(
        ATTACHMENT_TEXT,
        (
            "Read the text of one email attachment (PDF, Word, slides, sheets, images...), at "
            "most 30,000 characters. Give its file name when you know it."
        ),
        {
            "type": "object",
            "properties": {
                "message_id": _ID,
                "attachment_id": _ID,
                "file_name": {"type": "string", "maxLength": composite.MAX_NAME},
            },
            "required": ["message_id", "attachment_id"],
            "additionalProperties": False,
        },
        attachment_text,
        repeatable=True,
    ),
    jobs.JobTool(
        KNOWLEDGE_WRITE,
        (
            "Save a document into one of the knowledge bases your plan names, so it can be "
            "found later with knowledge_search. Give the base's name as your plan has it. "
            "Writing the same title again replaces that document. Zerolag's own knowledge: no "
            "approval, except in a task from outside Zerolag (then it waits for the owner's "
            f"approval). At most {MAX_WRITES} per run."
        ),
        {
            "type": "object",
            "properties": {
                "base": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 100,
                },
                "title": {"type": "string", "minLength": 1, "maxLength": MAX_TITLE},
                "text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT},
            },
            "required": ["base", "title", "text"],
            "additionalProperties": False,
        },
        knowledge_write,
        repeatable=True,  # the same title writes the same document
    ),
    jobs.JobTool(
        DRIVE_FILE_ATTACHMENT,
        (
            "Ask the owner to approve saving email attachments to Google Drive, each in a "
            'folder path such as "Documents/Projects/2026" (folders are created when missing). '
            "Give one file, or several as files. Only PDF, Word (DOCX) and image files up to "
            "5 MB are filed; others are left out with a note. Waits for the owner's answer."
        ),
        {
            "type": "object",
            "properties": {
                **_FILE["properties"],
                "files": {"type": "array", "minItems": 1, "maxItems": 50, "items": _FILE},
            },
            "additionalProperties": False,
        },
        drive_file_attachment,
        repeatable=False,  # it asks for an approval
    ),
)
