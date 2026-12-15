"""The Studio's knowledge API: company knowledge bases, documents, the per-agent checklist
(connections and document switches) and a "try it" search.

Everything is scoped to the signed-in owner; anything that belongs to someone else is a 404.
An agent's checklist is also open to its collaborators, who act as the owner: they read and
search it but see none of the owner's other knowledge, and only the owner attaches, detaches
or uploads (`sharing.access`).
Uploads are multipart (the JSON-only CSRF guard does not apply; the session cookie is
SameSite=Lax) and are streamed to disk, never read whole into memory."""

import asyncio
import os
import shutil
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import current_user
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
    KbSetting,
)
from zerolag.knowledge.retrieval import retrieve_passages
from zerolag.knowledge.scope import delete_kb, ensure_agent_kb, scope_for_agent
from zerolag.scoped import OwnerScope, owner_scope
from zerolag.sharing.access import AgentById, OwnerAgentById
from zerolag_knowledge.graph.store import delete_document
from zerolag_knowledge.models import Chunk, Document, KnowledgeBase
from zerolag_knowledge.scope import Scope as DocScope

router = APIRouter(prefix="/api/knowledge")

Scope = Annotated[OwnerScope, Depends(owner_scope)]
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

NOT_FOUND = "That isn't in your knowledge."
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


class NewKb(BaseModel):
    name: str = Field(min_length=1, max_length=120)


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


async def _kb(scope: OwnerScope, kb_id: str, *, level: str | None = "company") -> KnowledgeBase:
    stmt = select(KnowledgeBase).where(
        KnowledgeBase.id == kb_id, KnowledgeBase.account_id == scope.owner_id
    )
    if level:
        stmt = stmt.where(KnowledgeBase.level == level)
    kb = await scope.db.scalar(stmt)
    if kb is None:
        raise _404()
    return kb


async def _document(scope: OwnerScope, document_id: str) -> Document:
    doc = await scope.db.scalar(
        select(Document)
        .join(KnowledgeBase, KnowledgeBase.id == Document.kb_id)
        .where(Document.id == document_id, KnowledgeBase.account_id == scope.owner_id)
    )
    if doc is None:
        raise _404(DOC_NOT_FOUND)
    return doc


# --- shapes -------------------------------------------------------------------------------------


def _kb_json(kb: KnowledgeBase, graph: bool, count: int) -> dict:
    return {
        "id": kb.id,
        "name": kb.name,
        "level": kb.level,
        "graph_enabled": graph,
        "document_count": count,
    }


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
    failed uploads (which have no document yet), newest first."""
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
async def list_bases(scope: Scope) -> list[dict]:
    kbs = list(
        await scope.db.scalars(
            select(KnowledgeBase)
            .where(KnowledgeBase.account_id == scope.owner_id, KnowledgeBase.level == "company")
            .order_by(KnowledgeBase.name)
        )
    )
    ids = [k.id for k in kbs]
    counts = await _counts(scope.db, ids)
    graph = set(
        await scope.db.scalars(
            select(KbSetting.kb_id).where(
                KbSetting.kb_id.in_(ids), KbSetting.graph_enabled.is_(True)
            )
        )
    )
    extra = await _list_extras(scope, ids)
    return [{**_kb_json(k, k.id in graph, counts.get(k.id, 0)), **extra[k.id]} for k in kbs]


async def _list_extras(scope: OwnerScope, kb_ids: list[str]) -> dict[str, dict]:
    """Per base: indexed and queued counts, the latest document time, and how many of the
    owner's agents have it connected and switched on, and which (`read_by`, by name)."""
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
    db = scope.db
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
            IngestJob.account_id == scope.owner_id,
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
            Project.owner_id == scope.owner_id,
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
            Project.owner_id == scope.owner_id,
        )
        .order_by(name, Project.id)
    )
    for kb_id, agent_id, title, kind in readers.all():
        # The owner's built-in Assistant is shown to people as Delegate.
        shown = "Delegate" if kind == "assistant" else (title or "Agent")
        out[kb_id]["read_by"].append({"agent_id": agent_id, "name": shown})
    return out


@router.post("/bases", status_code=201)
async def create_base(
    scope: Scope, _json: Annotated[None, Depends(require_json)], body: NewKb
) -> dict:
    kb = KnowledgeBase(
        id=new_id("kb"), account_id=scope.owner_id, name=body.name.strip(), level="company"
    )
    scope.db.add(kb)
    await scope.db.flush()
    return _kb_json(kb, False, 0)


@router.patch("/bases/{kb_id}")
async def patch_base(
    kb_id: str, scope: Scope, _json: Annotated[None, Depends(require_json)], body: KbPatch
) -> dict:
    kb = await _kb(scope, kb_id)
    if body.name is not None:
        kb.name = body.name.strip()
    if body.graph_enabled is not None:
        await scope.db.execute(
            insert(KbSetting)
            .values(kb_id=kb.id, graph_enabled=body.graph_enabled)
            .on_conflict_do_update(
                index_elements=["kb_id"], set_={"graph_enabled": body.graph_enabled}
            )
        )
    await scope.db.flush()
    graph = bool(
        await scope.db.scalar(select(KbSetting.graph_enabled).where(KbSetting.kb_id == kb.id))
    )
    count = (await _counts(scope.db, [kb.id])).get(kb.id, 0)
    return _kb_json(kb, graph, count)


@router.delete("/bases/{kb_id}", status_code=204)
async def delete_base(kb_id: str, scope: Scope, request: Request) -> Response:
    kb = await _kb(scope, kb_id)
    kb_id, owner_id = kb.id, scope.owner_id
    await delete_kb(scope.db, kb_id, owner_id)
    await scope.db.commit()
    jobs.remove_kb_dir(request.app.state.settings, owner_id, kb_id)
    return Response(status_code=204)


# --- documents ----------------------------------------------------------------------------------


@router.get("/bases/{kb_id}/documents")
async def list_documents(kb_id: str, scope: Scope, request: Request) -> list[dict]:
    kb = await _kb(scope, kb_id)
    return await _documents(scope.db, request.app.state.settings, scope.owner_id, kb.id)


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document_route(document_id: str, scope: Scope, request: Request) -> Response:
    doc = await _document(scope, document_id)
    kb_id, owner_id = doc.kb_id, scope.owner_id  # read before the commit expires the row
    if doc.status == "failed":
        # A failed re-upload goes alone: the good version of the file stays.
        ids = [doc.id]
    else:
        # Every version of the file goes (failed uploads of it too), not only the current one.
        ids = list(
            await scope.db.scalars(
                select(Document.id).where(
                    Document.kb_id == doc.kb_id, Document.filename == doc.filename
                )
            )
        )
    for doc_id in ids:
        await delete_document(scope.db, doc_id, commit=False)
    stored = list(
        await scope.db.scalars(select(IngestJob.id).where(IngestJob.document_id.in_(ids)))
    )
    await scope.db.execute(delete(Document).where(Document.id.in_(ids)))
    await scope.db.execute(delete(DocumentSwitch).where(DocumentSwitch.document_id.in_(ids)))
    # Commit first: the files go only once the rows are really gone.
    await scope.db.commit()
    # The originals go with the document.
    jobs.remove_job_dirs(request.app.state.settings, owner_id, kb_id, stored)
    return Response(status_code=204)


@router.delete("/bases/{kb_id}/jobs/{job_id}", status_code=204)
async def dismiss_failed_upload(
    kb_id: str, job_id: str, scope: Scope, request: Request
) -> Response:
    """Dismiss a failed upload that never became a document."""
    kb = await _kb(scope, kb_id, level=None)  # a company base or the agent's own
    kb_id, owner_id = kb.id, scope.owner_id
    job = await scope.db.scalar(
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
    await scope.db.delete(job)
    await scope.db.commit()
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
) -> list[dict]:
    """Count, then queue every file of the request in one transaction under a per-base lock, so
    two uploads racing at 199 documents cannot both get in. A file that replaces a current one
    (same name) is a new version, not one more document."""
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
                db, owner_id, kb.id, path, name, settings=settings, commit=False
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
    kb_id: str, scope: Scope, request: Request, files: list[UploadFile]
) -> list[dict]:
    kb = await _kb(scope, kb_id)
    spooled = await _spool_all(request, files)
    try:
        return await _queue(scope.db, request, scope.owner_id, kb, spooled)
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
    where = [KnowledgeBase.account_id == scope.owner_id, KnowledgeBase.level == "company"]
    if access.role != "owner":  # the owner's other knowledge stays private
        where.append(KnowledgeBase.id.in_(list(connections)))
    companies = list(
        await db.scalars(select(KnowledgeBase).where(*where).order_by(KnowledgeBase.name))
    )
    counts = await _counts(db, [k.id for k in companies])
    connected, available = [], []
    for kb in companies:
        if kb.id in connections:
            docs = await _documents(db, settings, scope.owner_id, kb.id)
            connected.append(
                {
                    "id": kb.id,
                    "name": kb.name,
                    "enabled": connections[kb.id],
                    "documents": _with_switches(docs, switches),
                }
            )
        else:
            available.append({"id": kb.id, "name": kb.name, "document_count": counts.get(kb.id, 0)})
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
    kb = await _kb(scope, kb_id)  # company bases only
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
    doc = await _document(scope, document_id)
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
    passages, refused = await retrieve_passages(
        db, request.app, agent_scope, body.query, owner_id=scope.owner_id
    )
    return {"passages": passages, "refused": refused, "scope_version": agent_scope.version}


@router.post("/bases/{kb_id}/search")
async def search_base(
    kb_id: str,
    scope: Scope,
    request: Request,
    _json: Annotated[None, Depends(require_json)],
    body: Query,
) -> dict:
    """What a question finds in one company knowledge base: its current, indexed documents."""
    await _kb(scope, kb_id)
    db = scope.db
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
    passages, refused = await retrieve_passages(
        db, request.app, kb_scope, body.query, owner_id=scope.owner_id
    )
    return {"passages": passages, "refused": refused, "scope_version": kb_scope.version}
