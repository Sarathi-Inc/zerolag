"""The Studio's knowledge API: collections (personal, the company's and departments'),
documents, the per-agent checklist (connections and document switches) and a "try it" search.

Every collection route asks `wiki_routes.wiki` (which asks `orgs.access`) whether the person
may read, edit or manage it; a collection they can't reach is a 404 `That collection doesn't
exist.`. An agent's own knowledge base stays its owner's (`sharing.access`). An agent's
checklist is also open to its co-editors and collaborators, who act as the owner: they see the
collections it is connected to (documents only of those they may read themselves), none of the
owner's other knowledge, and only the owner attaches, detaches or uploads to the agent.
Uploads are multipart (the JSON-only CSRF guard does not apply; the session cookie is
SameSite=Lax) and are streamed to disk, never read whole into memory."""

import asyncio
import os
import shutil
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.employees.names import join_shown_name, shown_name
from zerolag.http import require_json
from zerolag.ids import new_id
from zerolag.knowledge import jobs
from zerolag.knowledge.models import (
    AgentConnection,
    DocumentSwitch,
    IngestJob,
    KbEditor,
    KbGroup,
    KbSetting,
)
from zerolag.knowledge.plan import attachable_bases
from zerolag.knowledge.retrieval import retrieve_passages
from zerolag.knowledge.scope import delete_kb, ensure_agent_kb, scope_for_agent
from zerolag.knowledge.wiki_routes import DELETE_ONLY, GONE, gone, groups_of, listing, wiki
from zerolag.orgs import service as orgs
from zerolag.orgs.access import can_read_wiki, readable_kb_ids
from zerolag.orgs.models import Department, DepartmentMember
from zerolag.orgs.service import OrgError
from zerolag.sharing.access import AgentById, OwnerAgentById
from zerolag_knowledge.graph.store import delete_document
from zerolag_knowledge.models import Chunk, Document, KnowledgeBase
from zerolag_knowledge.scope import Scope as DocScope

router = APIRouter(prefix="/api/knowledge")

CurrentUser = Annotated[User, Depends(current_user)]

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_DOCUMENTS = 200
MAX_FILES_PER_REQUEST = 20
MAX_REQUEST_BYTES = MAX_FILES_PER_REQUEST * MAX_FILE_BYTES + 1024 * 1024
CHUNK = 1024 * 1024
ALLOWED = {
    ".pdf",
    ".docx",
    ".xlsx",
    ".csv",
    ".md",
    ".html",
    ".htm",
    ".txt",
    ".png",
    ".jpg",
    ".jpeg",
}
FAILED_JOB_DAYS = 7

NOT_FOUND = GONE
NOT_A_MEMBER = "Only members of {group} can start one there."
DOC_NOT_FOUND = "That document isn't in your knowledge."
TOO_BIG = "This file is larger than 50 MB."
TOO_LARGE_REQUEST = "This upload is too large."
TOO_MANY = "This collection already has 200 documents."
BAD_TYPE = "Zerolag can't read this file type yet."
TOO_MANY_FILES = "Upload up to 20 files at a time."
NO_FILES = "Choose at least one file to upload."
NO_OWN_KB = "Add a document first."


async def require_multipart(
    request: Request, _user: Annotated[User, Depends(current_user)]
) -> None:
    """Uploads are multipart forms; anything else is refused before it is read."""
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind != "multipart/form-data":
        raise HTTPException(status_code=415, detail="Content-Type must be multipart/form-data")
    # Refused before Starlette spools the body: a client cannot fill the disk with one request.
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > MAX_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail=TOO_LARGE_REQUEST)


Multipart = Depends(require_multipart)


class PersonalAudience(BaseModel):
    kind: Literal["personal"]


class OrganisationAudience(BaseModel):
    kind: Literal["organisation"]


class DepartmentAudience(BaseModel):
    kind: Literal["department"]
    id: str


class NewKb(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    # Who can read it: only you (a personal collection), everyone in your organisation, or one
    # department you are in.
    audience: PersonalAudience | OrganisationAudience | DepartmentAudience = Field(
        default_factory=lambda: PersonalAudience(kind="personal"), discriminator="kind"
    )


class KbPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    graph_enabled: bool | None = None


class Enabled(BaseModel):
    enabled: bool


class Query(BaseModel):
    query: str = Field(min_length=1, max_length=2000)


# --- lookups (each is the owner's, or a 404) --------------------------------------------------


def _404(sentence: str = NOT_FOUND) -> HTTPException:
    return HTTPException(status_code=404, detail=sentence)


async def _document(
    db: AsyncSession, user: User, document_id: str
) -> tuple[Document, KnowledgeBase]:
    """A document the person may change: in their agent's own knowledge base (its owner), or
    in a collection they may edit (`wiki`)."""
    found = (
        await db.execute(
            select(Document, KnowledgeBase)
            .join(KnowledgeBase, KnowledgeBase.id == Document.kb_id)
            .where(Document.id == document_id)
        )
    ).first()
    if found is None:
        raise _404(DOC_NOT_FOUND)
    doc, kb = found
    if kb.level == "agent":
        if kb.account_id != user.id:
            raise _404(DOC_NOT_FOUND)
    else:
        try:
            await wiki(db, user, kb.id, "edit")
        except HTTPException as e:
            if e.status_code == 404:  # answered as an id that doesn't exist
                raise _404(DOC_NOT_FOUND) from None
            raise
    return doc, kb


async def _switchable(db: AsyncSession, owner: User, document_id: str) -> Document:
    """A document an agent's owner may switch for it: in the agent's own knowledge base (the
    owner's), or in a collection the owner may read."""
    found = (
        await db.execute(
            select(Document, KnowledgeBase)
            .join(KnowledgeBase, KnowledgeBase.id == Document.kb_id)
            .where(Document.id == document_id)
        )
    ).first()
    if found is None:
        raise _404(DOC_NOT_FOUND)
    doc, kb = found
    if kb.level == "agent":
        ok = kb.account_id == owner.id
    else:
        ok = await can_read_wiki(db, owner, kb)
    if not ok:
        raise _404(DOC_NOT_FOUND)
    return doc


# --- shapes -------------------------------------------------------------------------------------


async def _counts(db: AsyncSession, kb_ids: list[str]) -> dict[str, int]:
    if not kb_ids:
        return {}
    rows = await db.execute(
        select(Document.kb_id, func.count())
        .where(Document.kb_id.in_(kb_ids), Document.superseded_by.is_(None))
        .group_by(Document.kb_id)
    )
    return {kb_id: n for kb_id, n in rows.all()}


_DOC_STATUS = {"indexed": "ready", "failed": "failed", "queued": "queued", "parsing": "running"}


async def _documents(db: AsyncSession, settings, owner_id: str, kb_id: str) -> list[dict]:
    """The current documents of a knowledge base, then its queued, running and recently
    failed uploads (which have no document yet), newest first. `owner_id` is the base's own
    account (`account_id`: where its uploads are stored), not necessarily the viewer."""
    docs = list(
        await db.scalars(
            select(Document)
            .where(Document.kb_id == kb_id, Document.superseded_by.is_(None))
            .order_by(Document.created_at.desc())
        )
    )
    pages = {}
    if docs:
        rows = await db.execute(
            select(Chunk.document_id, func.max(Chunk.page))
            .where(Chunk.document_id.in_([d.id for d in docs]))
            .group_by(Chunk.document_id)
        )
        pages = {doc_id: p for doc_id, p in rows.all()}
    out = [
        {
            "id": d.id,
            "title": d.title,
            "filename": d.filename,
            "status": _DOC_STATUS.get(d.status, d.status),
            "error": d.error if d.status == "failed" else None,
            "quality": d.quality,
            "pages": pages.get(d.id),
            "cost_usd": d.graph_cost_usd or 0.0,
            "created_at": d.created_at,
        }
        for d in docs
    ]
    cutoff = datetime.now(UTC) - timedelta(days=FAILED_JOB_DAYS)
    open_jobs = list(
        await db.scalars(
            select(IngestJob)
            .where(
                IngestJob.kb_id == kb_id,
                IngestJob.account_id == owner_id,
                IngestJob.document_id.is_(None),
                (IngestJob.status.in_(("queued", "running")))
                | ((IngestJob.status == "failed") & (IngestJob.created_at > cutoff)),
            )
            .order_by(IngestJob.created_at.desc())
        )
    )
    for job in open_jobs:
        out.append(
            {
                "id": job.id,
                "title": job.filename or _job_filename(settings, owner_id, kb_id, job.id),
                "filename": job.filename or _job_filename(settings, owner_id, kb_id, job.id),
                "status": job.status,
                "error": job.error if job.status == "failed" else None,
                "quality": None,
                "pages": None,
                "cost_usd": job.cost_usd or 0.0,
                "created_at": job.created_at,
                "job": True,
            }
        )
    return out


def _job_filename(settings, owner_id: str, kb_id: str, job_id: str) -> str:
    """The waiting file's name. A finished job's upload is removed, so a failed one has none."""
    directory = jobs.job_dir(settings, owner_id, kb_id, job_id)
    try:
        files = sorted(directory.glob("*"))
    except OSError:
        files = []
    return files[0].name if files else "An uploaded file"


# --- knowledge bases ----------------------------------------------------------------------------


@router.get("/bases")
async def list_bases(db: Db, user: CurrentUser) -> list[dict]:
    """The collections the person sees, in section order (`wiki_routes.listing`), each with
    its counts and the person's own agents that read it."""
    entries = await listing(db, user)
    extra = await _list_extras(db, user.id, [e["id"] for e in entries])
    return [{**e, **extra[e["id"]]} for e in entries]


async def _entry(db: AsyncSession, user: User, kb_id: str) -> dict:
    (entry,) = await listing(db, user, only=[kb_id])
    return {**entry, **(await _list_extras(db, user.id, [kb_id]))[kb_id]}


async def _list_extras(db: AsyncSession, viewer_id: str, kb_ids: list[str]) -> dict[str, dict]:
    """Per base: indexed and queued counts, the latest document time, and how many of the
    viewer's agents have it connected and switched on, and which (`read_by`, by name)."""
    out = {
        i: {
            "indexed_count": 0,
            "queued_count": 0,
            "updated_at": None,
            "connected_agents": 0,
            "read_by": [],
        }
        for i in kb_ids
    }
    if not kb_ids:
        return out
    rows = await db.execute(
        select(Document.kb_id, Document.status, func.count(), func.max(Document.created_at))
        .where(Document.kb_id.in_(kb_ids), Document.superseded_by.is_(None))
        .group_by(Document.kb_id, Document.status)
    )
    for kb_id, status, n, latest in rows.all():
        item = out[kb_id]
        if status == "indexed":
            item["indexed_count"] += n
        elif status in ("queued", "parsing"):
            item["queued_count"] += n
        if latest and (item["updated_at"] is None or latest > item["updated_at"]):
            item["updated_at"] = latest
    waiting = await db.execute(
        select(IngestJob.kb_id, func.count())
        .where(
            IngestJob.kb_id.in_(kb_ids),
            IngestJob.document_id.is_(None),
            IngestJob.status.in_(("queued", "running")),
        )
        .group_by(IngestJob.kb_id)
    )
    for kb_id, n in waiting.all():
        out[kb_id]["queued_count"] += n
    agents = await db.execute(
        select(AgentConnection.kb_id, func.count(func.distinct(AgentConnection.agent_id)))
        .join(Project, Project.id == AgentConnection.agent_id)
        .where(
            AgentConnection.kb_id.in_(kb_ids),
            AgentConnection.enabled.is_(True),
            Project.owner_id == viewer_id,
        )
        .group_by(AgentConnection.kb_id)
    )
    for kb_id, n in agents.all():
        out[kb_id]["connected_agents"] = n
    name = shown_name()
    readers = await db.execute(
        join_shown_name(
            select(AgentConnection.kb_id, Project.id, name, Project.kind).join(
                Project, Project.id == AgentConnection.agent_id
            )
        )
        .where(
            AgentConnection.kb_id.in_(kb_ids),
            AgentConnection.enabled.is_(True),
            Project.owner_id == viewer_id,
        )
        .order_by(name, Project.id)
    )
    for kb_id, agent_id, title, kind in readers.all():
        # The owner's built-in Assistant is shown to people as Delegate.
        shown = "Delegate" if kind == "assistant" else (title or "Agent")
        out[kb_id]["read_by"].append({"agent_id": agent_id, "name": shown})
    return out


async def _start_group(db: AsyncSession, user: User, kb: KnowledgeBase, body: NewKb) -> None:
    """Make the new collection the company's or a department's (the person must be in it),
    with its creator as its first editor."""
    try:
        me = await orgs.membership(db, user.id)
    except OrgError:
        raise gone() from None
    department_id: str | None = None
    if isinstance(body.audience, DepartmentAudience):
        d = await db.get(Department, body.audience.id)
        if d is None or d.org_id != me.org_id:
            raise gone()
        if not d.is_default:  # Everyone is the company itself
            member = await db.scalar(
                select(DepartmentMember.user_id).where(
                    DepartmentMember.department_id == d.id, DepartmentMember.user_id == user.id
                )
            )
            if member is None:
                raise HTTPException(status_code=403, detail=NOT_A_MEMBER.format(group=d.name))
            department_id = d.id
    db.add(KbGroup(kb_id=kb.id, org_id=me.org_id, department_id=department_id, created_by=user.id))
    db.add(KbEditor(kb_id=kb.id, user_id=user.id, added_by=user.id))


@router.post("/bases", status_code=201)
async def create_base(
    db: Db, user: CurrentUser, _json: Annotated[None, Depends(require_json)], body: NewKb
) -> dict:
    """Start a collection: yours (personal), the company's, or a department's. It is stored
    under the creator's account either way; a group one stays with the group."""
    kb = KnowledgeBase(id=new_id("kb"), account_id=user.id, name=body.name.strip(), level="company")
    db.add(kb)
    if not isinstance(body.audience, PersonalAudience):
        await _start_group(db, user, kb, body)
    await db.flush()
    out = await _entry(db, user, kb.id)
    await db.commit()
    return out


@router.patch("/bases/{kb_id}")
async def patch_base(
    kb_id: str,
    db: Db,
    user: CurrentUser,
    _json: Annotated[None, Depends(require_json)],
    body: KbPatch,
) -> dict:
    kb, _ = await wiki(db, user, kb_id, "edit")
    if body.name is not None:
        kb.name = body.name.strip()
    if body.graph_enabled is not None:
        await db.execute(
            insert(KbSetting)
            .values(kb_id=kb.id, graph_enabled=body.graph_enabled)
            .on_conflict_do_update(
                index_elements=["kb_id"], set_={"graph_enabled": body.graph_enabled}
            )
        )
    await db.flush()
    out = await _entry(db, user, kb.id)
    await db.commit()
    return out


@router.delete("/bases/{kb_id}", status_code=204)
async def delete_base(kb_id: str, db: Db, user: CurrentUser, request: Request) -> Response:
    """A personal collection's owner, a group collection's editor, or an admin deletes it."""
    kb, _ = await wiki(db, user, kb_id, "manage", refuse=DELETE_ONLY)
    kb_id, account_id = kb.id, kb.account_id
    await delete_kb(db, kb)
    await db.commit()
    jobs.remove_kb_dir(request.app.state.settings, account_id, kb_id)
    return Response(status_code=204)


# --- documents ----------------------------------------------------------------------------------


@router.get("/bases/{kb_id}/documents")
async def list_documents(kb_id: str, db: Db, user: CurrentUser, request: Request) -> list[dict]:
    kb, _ = await wiki(db, user, kb_id, "read")
    return await _documents(db, request.app.state.settings, kb.account_id, kb.id)


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document_route(
    document_id: str, db: Db, user: CurrentUser, request: Request
) -> Response:
    doc, kb = await _document(db, user, document_id)
    kb_id, owner_id = doc.kb_id, kb.account_id  # read before the commit expires the row
    if doc.status == "failed":
        # A failed re-upload goes alone: the good version of the file stays.
        ids = [doc.id]
    else:
        # Every version of the file goes (failed uploads of it too), not only the current one.
        ids = list(
            await db.scalars(
                select(Document.id).where(
                    Document.kb_id == doc.kb_id, Document.filename == doc.filename
                )
            )
        )
    for doc_id in ids:
        await delete_document(db, doc_id, commit=False)
    stored = list(await db.scalars(select(IngestJob.id).where(IngestJob.document_id.in_(ids))))
    await db.execute(delete(Document).where(Document.id.in_(ids)))
    await db.execute(delete(DocumentSwitch).where(DocumentSwitch.document_id.in_(ids)))
    # Commit first: the files go only once the rows are really gone.
    await db.commit()
    # The originals go with the document.
    jobs.remove_job_dirs(request.app.state.settings, owner_id, kb_id, stored)
    return Response(status_code=204)


@router.delete("/bases/{kb_id}/jobs/{job_id}", status_code=204)
async def dismiss_failed_upload(
    kb_id: str, job_id: str, db: Db, user: CurrentUser, request: Request
) -> Response:
    """Dismiss a failed upload that never became a document: in a collection the person may
    edit, or in their agent's own knowledge base."""
    kb = await db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == kb_id))
    if kb is None or (kb.level == "agent" and kb.account_id != user.id):
        raise _404()
    if kb.level != "agent":
        await wiki(db, user, kb.id, "edit")
    kb_id, owner_id = kb.id, kb.account_id
    job = await db.scalar(
        select(IngestJob).where(
            IngestJob.id == job_id,
            IngestJob.kb_id == kb_id,
            IngestJob.account_id == owner_id,
            IngestJob.status == "failed",
            IngestJob.document_id.is_(None),
        )
    )
    if job is None:
        raise _404()
    await db.delete(job)
    await db.commit()
    jobs.remove_job_dirs(request.app.state.settings, owner_id, kb_id, [job_id])
    return Response(status_code=204)


def _extension_ok(filename: str) -> bool:
    return Path((filename or "").replace("\\", "/")).suffix.lower() in ALLOWED


def _clean_name(filename: str) -> str:
    """Basename only: no directories, no leading dots, bounded length."""
    return jobs.clean_filename(filename)


async def _spool(upload: UploadFile, directory: Path) -> Path:
    """Stream an upload to disk in 1 MB pieces, refusing it once it passes the limit."""
    fd, name = tempfile.mkstemp(dir=directory)
    path = Path(name)
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await upload.read(CHUNK):
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    raise HTTPException(status_code=413, detail=TOO_BIG)
                await asyncio.to_thread(out.write, chunk)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


async def _spool_all(request: Request, files: list[UploadFile]) -> list[tuple[Path, str]]:
    """Check every file's type, then stream each to disk (size checked as it goes). Nothing is
    queued or created yet; on any failure the files already written are removed."""
    if not files:
        raise HTTPException(status_code=422, detail=NO_FILES)
    if len(files) > MAX_FILES_PER_REQUEST:
        raise HTTPException(status_code=422, detail=TOO_MANY_FILES)
    for f in files:
        if not _extension_ok(f.filename or ""):
            raise HTTPException(status_code=422, detail=BAD_TYPE)
    scratch = Path(request.app.state.settings.knowledge_dir) / ".incoming"
    scratch.mkdir(parents=True, exist_ok=True)
    spooled: list[tuple[Path, str]] = []
    try:
        for f in files:
            spooled.append((await _spool(f, scratch), _clean_name(f.filename or "")))
    except BaseException:
        _drop(spooled)
        raise
    return spooled


def _drop(spooled: list[tuple[Path, str]]) -> None:
    for path, _ in spooled:
        path.unlink(missing_ok=True)


async def _queue(
    db: AsyncSession,
    request: Request,
    owner_id: str,
    kb: KnowledgeBase,
    spooled: list[tuple[Path, str]],
    payer_id: str | None = None,
) -> list[dict]:
    """Count, then queue every file of the request in one transaction under a per-base lock, so
    two uploads racing at 199 documents cannot both get in. A file that replaces a current one
    (same name) is a new version, not one more document. `owner_id` is the base's own account
    (its storage); `payer_id` is who uploads and pays for the graph extraction."""
    settings = request.app.state.settings
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(kb.id))))
    known = set(
        await db.scalars(
            select(Document.filename).where(
                Document.kb_id == kb.id, Document.superseded_by.is_(None)
            )
        )
    )
    waiting = set(
        await db.scalars(
            select(IngestJob.filename).where(
                IngestJob.kb_id == kb.id,
                IngestJob.document_id.is_(None),
                IngestJob.status.in_(("queued", "running")),
            )
        )
    )
    waiting_unnamed = await db.scalar(
        select(func.count())
        .select_from(IngestJob)
        .where(
            IngestJob.kb_id == kb.id,
            IngestJob.document_id.is_(None),
            IngestJob.status.in_(("queued", "running")),
            IngestJob.filename.is_(None),
        )
    )
    waiting.discard(None)
    fresh = {name for _, name in spooled} - known - waiting
    if len(known | waiting) + (waiting_unnamed or 0) + len(fresh) > MAX_DOCUMENTS:
        raise HTTPException(status_code=409, detail=TOO_MANY)
    queued: list[dict] = []
    try:
        for path, name in spooled:
            job = await jobs.enqueue(
                db, owner_id, kb.id, path, name, settings=settings, commit=False, payer_id=payer_id
            )
            queued.append({"job_id": job.id, "filename": name, "status": "queued"})
        await db.commit()
    except BaseException:
        await db.rollback()
        for item in queued:
            shutil.rmtree(
                jobs.job_dir(settings, owner_id, kb.id, item["job_id"]), ignore_errors=True
            )
        raise
    return queued


@router.post("/bases/{kb_id}/documents", status_code=202, dependencies=[Multipart])
async def upload_documents(
    kb_id: str, db: Db, user: CurrentUser, request: Request, files: list[UploadFile]
) -> list[dict]:
    """An editor uploads; they pay for it (`payer_id`), and it is stored under the
    collection's own account."""
    kb, _ = await wiki(db, user, kb_id, "edit")
    spooled = await _spool_all(request, files)
    try:
        return await _queue(db, request, kb.account_id, kb, spooled, payer_id=user.id)
    finally:
        _drop(spooled)
        jobs.kick(request.app)


# --- an agent's checklist -----------------------------------------------------------------------


async def _switches(db: AsyncSession, agent_id: str) -> dict[str, bool]:
    rows = await db.execute(
        select(DocumentSwitch.document_id, DocumentSwitch.enabled).where(
            DocumentSwitch.agent_id == agent_id
        )
    )
    return {doc_id: enabled for doc_id, enabled in rows.all()}


def _with_switches(docs: list[dict], switches: dict[str, bool]) -> list[dict]:
    return [{**d, "enabled": switches.get(d["id"], True)} for d in docs]


@router.get("/agents/{agent_id}")
async def agent_checklist(access: AgentById, request: Request) -> dict:
    scope, agent_id = access.scope, access.project.id
    db, settings = scope.db, request.app.state.settings
    switches = await _switches(db, agent_id)

    own = None
    own_kb = await db.scalar(
        select(KnowledgeBase).where(
            KnowledgeBase.account_id == scope.owner_id,
            KnowledgeBase.level == "agent",
            KnowledgeBase.agent_id == agent_id,
        )
    )
    if own_kb is not None:
        own = {
            "id": own_kb.id,
            "name": own_kb.name,
            "documents": _with_switches(
                await _documents(db, settings, scope.owner_id, own_kb.id), switches
            ),
        }

    connections = {
        kb_id: enabled
        for kb_id, enabled in (
            await db.execute(
                select(AgentConnection.kb_id, AgentConnection.enabled).where(
                    AgentConnection.agent_id == agent_id
                )
            )
        ).all()
    }
    # The collections the owner can attach now, in the order a name is matched; a connection
    # to one the owner lost (or that was deleted) shows nothing, as the agent's scope does.
    bases = [kb for kb, _ in await attachable_bases(db, scope.owner_id)]
    if access.role != "owner":  # the owner's other knowledge stays private
        bases = [kb for kb in bases if kb.id in connections]
    ids = [kb.id for kb in bases]
    groups = await groups_of(db, ids)
    viewer = access.person or access.user
    if viewer.id == scope.owner_id:
        readable = set(ids)
    else:  # someone acting for the owner sees documents only where they may read themselves
        readable = set(
            await db.scalars(
                select(KnowledgeBase.id).where(
                    KnowledgeBase.id.in_(ids), KnowledgeBase.id.in_(readable_kb_ids(viewer.id))
                )
            )
        )
    counts = await _counts(db, ids)
    connected, available = [], []
    for kb in bases:
        group, department = groups[kb.id]
        if kb.id in connections:
            can_read = kb.id in readable
            docs = await _documents(db, settings, kb.account_id, kb.id) if can_read else []
            connected.append(
                {
                    "id": kb.id,
                    "name": kb.name,
                    "enabled": connections[kb.id],
                    "documents": _with_switches(docs, switches),
                    "group": group,
                    "department": department,
                    "can_read": can_read,
                }
            )
        else:
            available.append(
                {
                    "id": kb.id,
                    "name": kb.name,
                    "document_count": counts.get(kb.id, 0),
                    "group": group,
                    "department": department,
                }
            )
    return {
        "agent_id": agent_id,
        "own": own,
        "connected": connected,
        "available": available,
        "scope_version": (await scope_for_agent(db, agent_id)).version,
    }


@router.put("/agents/{agent_id}/connections/{kb_id}")
async def set_connection(
    kb_id: str,
    _user: CurrentUser,
    _json: Annotated[None, Depends(require_json)],
    access: OwnerAgentById,
    body: Enabled,
) -> dict:
    scope, agent_id = access.scope, access.project.id
    # A collection the owner may read (the owner is the one here: owner-only route).
    kb = await scope.db.scalar(
        select(KnowledgeBase).where(KnowledgeBase.id == kb_id, KnowledgeBase.level == "company")
    )
    if kb is None or not await can_read_wiki(scope.db, access.user, kb):
        raise gone()
    await scope.db.execute(
        insert(AgentConnection)
        .values(agent_id=agent_id, kb_id=kb.id, enabled=body.enabled)
        .on_conflict_do_update(index_elements=["agent_id", "kb_id"], set_={"enabled": body.enabled})
    )
    await scope.db.flush()
    version = (await scope_for_agent(scope.db, agent_id)).version
    return {"kb_id": kb.id, "enabled": body.enabled, "scope_version": version}


@router.put("/agents/{agent_id}/documents/{document_id}")
async def set_document_switch(
    document_id: str,
    _user: CurrentUser,
    _json: Annotated[None, Depends(require_json)],
    access: OwnerAgentById,
    body: Enabled,
) -> dict:
    scope, agent_id = access.scope, access.project.id
    doc = await _switchable(scope.db, access.user, document_id)
    await scope.db.execute(
        insert(DocumentSwitch)
        .values(agent_id=agent_id, document_id=doc.id, enabled=body.enabled)
        .on_conflict_do_update(
            index_elements=["agent_id", "document_id"], set_={"enabled": body.enabled}
        )
    )
    await scope.db.flush()
    version = (await scope_for_agent(scope.db, agent_id)).version
    return {"document_id": doc.id, "enabled": body.enabled, "scope_version": version}


@router.post("/agents/{agent_id}/documents", status_code=202, dependencies=[Multipart])
async def upload_agent_documents(
    access: OwnerAgentById, request: Request, files: list[UploadFile]
) -> list[dict]:
    scope, agent_id = access.scope, access.project.id
    spooled = await _spool_all(
        request, files
    )  # types and sizes first: a bad upload creates nothing
    try:
        kb = await ensure_agent_kb(scope.db, scope.owner_id, agent_id)
        return await _queue(scope.db, request, scope.owner_id, kb, spooled)
    finally:
        _drop(spooled)
        jobs.kick(request.app)


# --- try it -------------------------------------------------------------------------------------


@router.post("/agents/{agent_id}/search")
async def search(
    _user: CurrentUser,
    _json: Annotated[None, Depends(require_json)],
    access: AgentById,
    request: Request,
    body: Query,
) -> dict:
    """What the agent would find for a question, with citations. No model call."""
    scope, agent_id = access.scope, access.project.id
    db = scope.db
    agent_scope = await scope_for_agent(db, agent_id)
    if not agent_scope.document_ids:
        return {"passages": [], "refused": True, "scope_version": agent_scope.version}
    passages, refused = await retrieve_passages(db, request.app, agent_scope, body.query)
    return {"passages": passages, "refused": refused, "scope_version": agent_scope.version}


@router.post("/bases/{kb_id}/search")
async def search_base(
    kb_id: str,
    db: Db,
    user: CurrentUser,
    request: Request,
    _json: Annotated[None, Depends(require_json)],
    body: Query,
) -> dict:
    """What a question finds in one collection the person may read: its current, indexed
    documents."""
    await wiki(db, user, kb_id, "read")
    ids = (
        await db.scalars(
            select(Document.id).where(
                Document.kb_id == kb_id,
                Document.status == "indexed",
                Document.superseded_by.is_(None),
            )
        )
    ).all()
    kb_scope = DocScope.of(ids)
    if not kb_scope.document_ids:
        return {"passages": [], "refused": True, "scope_version": kb_scope.version}
    passages, refused = await retrieve_passages(db, request.app, kb_scope, body.query)
    return {"passages": passages, "refused": refused, "scope_version": kb_scope.version}
