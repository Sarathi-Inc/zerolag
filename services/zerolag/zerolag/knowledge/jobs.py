"""Background ingest jobs, run inside the API process.

An upload is saved and queued (`enqueue`); `kick` starts the runner, which claims queued jobs
within the limits (2 running per account, 4 per process) and runs the package's `ingest` on each.
Jobs are rows, so a restart loses nothing: `recover_jobs` puts `running` jobs back in the queue.

Model calls (graph extraction) go through Zerolag's own gateway with a `knowledge` token issued
for the one job and revoked when it ends, so they are metered and held to the daily cap of
whoever uploaded the file (`payer_id`; for older rows, the collection's own account).

SINGLE PROCESS IS A HARD RULE for now: the per-account and per-process limits are counted in
memory, and `recover_jobs` puts every `running` job back in the queue at startup, which would
steal jobs from a second process. `claimed_by` (hostname:pid) on the job row is for diagnostics.
"""

import asyncio
import logging
import os
import shutil
import socket
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.ids import new_id
from zerolag.knowledge.models import IngestJob, KbGroup, KbSetting, OntologySuggestion
from zerolag.knowledge.ontology import active_ontology
from zerolag.knowledge.scope import carry_switches
from zerolag.proxy.limits import limit_message
from zerolag.proxy.tokens import ModelToken, issue_token
from zerolag_knowledge.graph.store import delete_document
from zerolag_knowledge.ingest import pipeline
from zerolag_knowledge.ingest.embed import Embedder, FastEmbedder
from zerolag_knowledge.llm import LLM, LLMError
from zerolag_knowledge.models import AttrValue, Document, Entity, KnowledgeBase
from zerolag_knowledge.retrieve.floor import recalibrate
from zerolag_knowledge.retrieve.rerank import FastReranker, Reranker
from zerolag_knowledge.scope import Scope
from zerolag_ontology.coverage import coverage
from zerolag_ontology.load import base as base_ontology
from zerolag_ontology.model import Ontology
from zerolag_ontology.versions import OntologyStore

log = logging.getLogger(__name__)

PER_ACCOUNT = 2
PER_PROCESS = 4
MAX_EXAMPLES = 3
CLAIMER = f"{socket.gethostname()}:{os.getpid()}"

GATEWAY_DOWN = "The model service didn't answer. Try again."
INTERRUPTED = "Processing was interrupted. It will run again."
KB_DELETED = "The collection was deleted."
GENERIC_FAILURE = "This document couldn't be processed. Try again."


@dataclass
class Runtime:
    """What the runner needs from the process. Tests replace the pieces."""

    embedder: Embedder | None = None
    reranker: Reranker | None = None
    running: Counter = field(default_factory=Counter)  # account id -> running jobs
    tasks: set = field(default_factory=set)
    claim_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    draining: bool = False
    again: bool = False
    stopping: bool = False
    load_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def runtime(app: FastAPI) -> Runtime:
    rt = getattr(app.state, "knowledge_runtime", None)
    if rt is None:
        rt = app.state.knowledge_runtime = Runtime()
    return rt


async def models(app: FastAPI) -> tuple[Embedder, Reranker]:
    """One embedder and one reranker per process, loaded once (the load is slow)."""
    rt = runtime(app)
    async with rt.load_lock:
        if rt.embedder is None:
            rt.embedder = FastEmbedder()
        if rt.reranker is None:
            rt.reranker = FastReranker()
    return rt.embedder, rt.reranker


def clean_filename(filename: str, limit: int = 200) -> str:
    """Basename only, no leading dots, at most `limit` characters: the stem is cut, the
    extension kept."""
    name = Path((filename or "").replace("\\", "/")).name.strip().lstrip(".")
    if len(name) <= limit:
        return name
    ext = Path(name).suffix
    if len(ext) >= limit:
        ext = ""
    return name[: limit - len(ext)] + ext


def _safe_name(filename: str) -> str:
    return clean_filename(filename) or "document"


def job_dir(app_or_settings: Any, account_id: str, kb_id: str, job_id: str) -> Path:
    settings = getattr(getattr(app_or_settings, "state", None), "settings", app_or_settings)
    return Path(settings.knowledge_dir) / account_id / kb_id / job_id


async def enqueue(
    db: AsyncSession,
    account_id: str,
    kb_id: str,
    upload_path: str | Path,
    filename: str,
    *,
    settings: Any,
    commit: bool = True,
    payer_id: str | None = None,
) -> IngestJob:
    """Save the upload under `knowledge_dir/<account>/<kb>/<job id>/<filename>` and queue a job.

    `account_id` is the collection's own account (its storage, graph and ontology);
    `payer_id` is who uploads and pays for its graph extraction (None: the account pays).

    The file keeps its own name (the package versions documents by filename); the job id keeps
    two uploads of one name apart. The job row is committed here, before the caller responds
    (`commit=False` leaves that to the caller, who then owns removing the files on failure).
    Call `kick(app)` afterwards to start the runner."""
    job_id = new_id("ijb")
    target = job_dir(settings, account_id, kb_id, job_id) / _safe_name(filename)

    def save() -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(upload_path, target)

    await asyncio.to_thread(save)
    job = IngestJob(
        id=job_id,
        account_id=account_id,
        kb_id=kb_id,
        status="queued",
        filename=_safe_name(filename),
        payer_id=payer_id,
    )
    db.add(job)
    if not commit:
        await db.flush()
        return job
    try:
        await db.commit()
    except BaseException:
        shutil.rmtree(target.parent, ignore_errors=True)
        raise
    return job


def kick(app: FastAPI) -> None:
    """Start (or nudge) the runner. Safe to call from anywhere in the event loop."""
    rt = runtime(app)
    if rt.stopping:
        return
    if rt.draining:
        rt.again = True
        return
    rt.draining = True
    task = asyncio.create_task(_drain(app))
    rt.tasks.add(task)
    task.add_done_callback(rt.tasks.discard)


async def _drain(app: FastAPI) -> None:
    rt = runtime(app)
    try:
        while True:
            rt.again = False
            while not rt.stopping:
                try:
                    job = await _claim(app)
                except Exception:
                    log.exception("could not claim an ingest job")
                    break
                if job is None:
                    break
                task = asyncio.create_task(_run_and_release(app, job))
                rt.tasks.add(task)
                task.add_done_callback(rt.tasks.discard)
            if not rt.again:
                break
    finally:
        rt.draining = False


async def _claim(app: FastAPI) -> tuple[str, str] | None:
    """Mark the oldest claimable queued job running; returns (job id, account id)."""
    rt = runtime(app)
    async with rt.claim_lock:
        if sum(rt.running.values()) >= PER_PROCESS:
            return None
        full = [a for a, n in rt.running.items() if n >= PER_ACCOUNT]
        async with app.state.sessionmaker() as s:
            q = (
                select(IngestJob)
                .where(IngestJob.status == "queued")
                .order_by(IngestJob.created_at, IngestJob.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if full:
                q = q.where(IngestJob.account_id.not_in(full))
            job = await s.scalar(q)
            if job is None:
                return None
            job.status, job.started_at = "running", datetime.now(UTC)
            job.claimed_by = CLAIMER
            await s.commit()
            rt.running[job.account_id] += 1
            return job.id, job.account_id


async def _run_and_release(app: FastAPI, claimed: tuple[str, str]) -> None:
    job_id, account_id = claimed
    rt = runtime(app)
    try:
        if await run_job(app, job_id):
            await prune_originals(app, job_id)  # the upload stays: it is the document's original
        else:
            _cleanup(app, account_id, job_id)
    except asyncio.CancelledError:
        raise  # still `running`, and its upload kept: the next start runs it again
    except Exception:
        log.exception("ingest job %s crashed", job_id)
        await _finish(app, job_id, "failed", error=GENERIC_FAILURE)
        _cleanup(app, account_id, job_id)
    finally:
        rt.running[account_id] -= 1
        if rt.running[account_id] <= 0:
            del rt.running[account_id]
        if not rt.stopping:
            kick(app)


def _cleanup(app: FastAPI, account_id: str, job_id: str) -> None:
    """Remove a failed job's upload (never on cancellation; a successful job keeps its upload as
    the document's original)."""
    root = Path(app.state.settings.knowledge_dir) / account_id
    for d in root.glob(f"*/{job_id}"):
        shutil.rmtree(d, ignore_errors=True)


def remove_job_dirs(settings: Any, account_id: str, kb_id: str, job_ids: list[str]) -> None:
    for job_id in job_ids:
        shutil.rmtree(job_dir(settings, account_id, kb_id, job_id), ignore_errors=True)


def remove_kb_dir(settings: Any, account_id: str, kb_id: str) -> None:
    shutil.rmtree(job_dir(settings, account_id, kb_id, "x").parent, ignore_errors=True)


async def original_path(app_or_settings: Any, db: AsyncSession, document_id: str) -> Path | None:
    """The stored upload of a document (its newest finished job's file), if it is still there."""
    job = await db.scalar(
        select(IngestJob)
        .where(IngestJob.document_id == document_id, IngestJob.status == "done")
        .order_by(IngestJob.finished_at.desc())
        .limit(1)
    )
    if job is None:
        return None
    directory = job_dir(app_or_settings, job.account_id, job.kb_id, job.id)
    files = sorted(directory.glob("*")) if directory.is_dir() else []
    return files[0] if files else None


async def prune_originals(app: FastAPI, job_id: str) -> None:
    """After a job succeeded, keep one original per current document: the uploads of versions it
    superseded, and of earlier identical uploads of the same document, are removed."""
    try:
        async with app.state.sessionmaker() as s:
            job = await s.get(IngestJob, job_id)
            if job is None or job.document_id is None:
                return
            rows = (
                await s.scalars(
                    select(IngestJob).where(
                        IngestJob.kb_id == job.kb_id,
                        IngestJob.filename == job.filename,
                        IngestJob.status == "done",
                        IngestJob.id != job.id,
                        IngestJob.document_id.is_not(None),
                    )
                )
            ).all()
            older = [r.id for r in rows]
        remove_job_dirs(app.state.settings, job.account_id, job.kb_id, older)
    except Exception:
        log.exception("could not prune old originals after job %s", job_id)


async def _finish(
    app: FastAPI,
    job_id: str,
    status: str,
    *,
    error: str | None = None,
    document_id: str | None = None,
    cost: float = 0.0,
) -> None:
    try:
        async with app.state.sessionmaker() as s:
            if status == "failed":
                # A failed re-extraction gives the document its real hash back.
                job = await s.get(IngestJob, job_id)
                if job is not None and job.reextract_of and job.prior_sha256:
                    await s.execute(
                        update(Document)
                        .where(
                            Document.id == job.reextract_of,
                            Document.sha256.like("reextract-%"),
                        )
                        .values(sha256=job.prior_sha256)
                    )
            await s.execute(
                update(IngestJob)
                .where(IngestJob.id == job_id)
                .values(
                    status=status,
                    error=error,
                    document_id=document_id,
                    cost_usd=cost,
                    finished_at=datetime.now(UTC),
                )
            )
            await s.commit()
    except Exception:
        log.exception("could not record the result of ingest job %s", job_id)


async def issue_job_token(app: FastAPI, account_id: str, job_id: str) -> tuple[str, str]:
    """A `knowledge` token for one job: (plaintext, token id). Revoke it with `revoke_token`."""
    async with app.state.sessionmaker() as s:
        plaintext, row = await issue_token(s, account_id, "knowledge", f"Knowledge ingest {job_id}")
        await s.commit()
    return plaintext, row.id


async def revoke_token(app: FastAPI, token_id: str) -> None:
    try:
        async with app.state.sessionmaker() as s:
            await s.execute(
                update(ModelToken)
                .where(ModelToken.id == token_id, ModelToken.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC))
            )
            await s.commit()
    except Exception:
        log.exception("could not revoke knowledge token %s", token_id)


async def _cap_reached(app: FastAPI, account_id: str) -> str | None:
    """The spending refusal (with the admin contact) when the account may not spend now."""
    async with app.state.sessionmaker() as s:
        user = await s.get(User, account_id)
        return await limit_message(s, user, app.state.settings, datetime.now(UTC))


class _Watch:
    """Wraps the model client to tell a gateway outage from a quiet document."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.ok, self.errors = inner, 0, 0

    async def complete(self, *args: Any, **kw: Any) -> Any:
        try:
            reply = await self.inner.complete(*args, **kw)
        except LLMError:
            self.errors += 1
            raise
        self.ok += 1
        return reply

    async def aclose(self) -> None:
        close = getattr(self.inner, "aclose", None)
        if close is not None:
            await close()


async def run_job(app: FastAPI, job_id: str) -> bool:
    """Run one claimed job to `done` or `failed`; True when it is done. Never leaves a half-searchable document: the
    package stores a document, its chunks and its graph in one transaction, and a failed
    re-upload changes nothing (the previous version stays current)."""
    async with app.state.sessionmaker() as s:
        job = await s.get(IngestJob, job_id)
        if job is None:
            return False
        account_id, kb_id = job.account_id, job.kb_id
        payer_id = job.payer_id or account_id  # the uploader pays; older rows: the account
        kb = await s.get(KnowledgeBase, kb_id)
        graph = bool(
            kb is not None
            and await s.scalar(select(KbSetting.graph_enabled).where(KbSetting.kb_id == kb_id))
        )
    directory = job_dir(app, account_id, kb_id, job_id)
    if kb is None:
        await _finish(app, job_id, "failed", error=KB_DELETED)
        return False
    files = sorted(directory.glob("*")) if directory.is_dir() else []
    if not files:
        await _finish(app, job_id, "failed", error="The uploaded file is missing. Upload it again.")
        return False
    if graph:
        sentence = await _cap_reached(app, payer_id)
        if sentence is not None:
            await _finish(app, job_id, "failed", error=sentence)
            return False
    embedder, reranker = await models(app)
    ontology: Ontology | None = None
    if graph:
        async with app.state.sessionmaker() as s:
            ontology = await active_ontology(s, OntologyStore(app.state.engine), account_id)
    llm: _Watch | None = None
    token_id: str | None = None
    try:
        abort_if = None
        if graph:
            plaintext, token_id = await issue_job_token(app, payer_id, job_id)
            llm = _Watch(LLM(base_url=app.state.settings.agent_gateway_url, token=plaintext))
            watch = llm

            async def abort_if(stats: pipeline.ExtractionStats) -> str | None:
                if stats.failed or watch.errors:
                    capped = await _cap_reached(app, payer_id)
                    if capped:  # the cap was hit while extracting: no partial graph
                        return capped
                    if watch.errors and not watch.ok:
                        return GATEWAY_DOWN
                return None

        marked = False

        async def mark_done(session: AsyncSession, doc: Document) -> None:
            # In the document's own transaction: the job never shows beside its ready document.
            nonlocal marked
            await session.execute(
                update(IngestJob)
                .where(IngestJob.id == job_id)
                .values(
                    status="done",
                    error=None,
                    document_id=doc.id,
                    cost_usd=doc.graph_cost_usd or 0.0,
                    finished_at=datetime.now(UTC),
                )
            )
            marked = True

        async with app.state.sessionmaker() as s:
            try:
                doc = await pipeline.ingest(
                    s,
                    kb_id,
                    files[0],
                    embedder=embedder,
                    graph=graph,
                    ontology=ontology,
                    llm=llm,
                    abort_if=abort_if,
                    on_supersede=carry_switches,
                    before_commit=mark_done,
                )
            except (pipeline.KnowledgeError, pipeline.FileTooLargeError) as exc:
                await s.rollback()
                await _finish(app, job_id, "failed", error=str(exc))
                return False
            if doc.status != "indexed":
                await _finish(
                    app,
                    job_id,
                    "failed",
                    error=doc.error or pipeline.COULD_NOT_READ,
                    document_id=doc.id,
                )
                return False
            await _after_success(app, s, kb_id, account_id, doc, ontology, embedder, reranker)
            cost = doc.graph_cost_usd or 0.0
        if not marked:  # the same bytes were already indexed: nothing new was stored
            await _finish(app, job_id, "done", document_id=doc.id, cost=cost)
        return True
    finally:
        if llm is not None:
            await asyncio.shield(llm.aclose())
        if token_id is not None:
            await asyncio.shield(revoke_token(app, token_id))


async def _after_success(
    app: FastAPI,
    s: AsyncSession,
    kb_id: str,
    account_id: str,
    doc: Document,
    ontology: Ontology | None,
    embedder: Embedder,
    reranker: Reranker,
) -> None:
    """Refresh the KB's relevance floor and record the labels the ontology did not know. Each
    step is best effort: the document is already indexed (switches were carried in its
    transaction)."""
    try:
        stale = list(
            await s.scalars(
                select(Document.id).where(
                    Document.kb_id == kb_id,
                    Document.filename == doc.filename,
                    Document.status == "failed",
                    Document.id != doc.id,
                )
            )
        )
        for stale_id in stale:  # earlier failed uploads of this file are noise once one works
            await delete_document(s, stale_id, commit=False)
        if stale:
            await s.commit()
    except Exception:
        await s.rollback()
        log.exception("could not remove earlier failed uploads of %s", doc.filename)
    try:
        ids = list(
            await s.scalars(
                select(Document.id).where(
                    Document.kb_id == kb_id,
                    Document.status == "indexed",
                    Document.superseded_by.is_(None),
                )
            )
        )
        await recalibrate(s, kb_id, Scope.of(ids), embedder=embedder, reranker=reranker)
    except Exception:
        await s.rollback()
        log.exception("could not recalibrate the floor of knowledge base %s", kb_id)
    if ontology is not None:
        try:
            await record_suggestions(s, account_id, doc.id, ontology)
        except Exception:
            await s.rollback()
            log.exception("could not record ontology suggestions for document %s", doc.id)


async def record_suggestions(
    s: AsyncSession, account_id: str, document_id: str, ontology: Ontology | None = None
) -> None:
    """Entity labels the model used that the ontology has no type for (the extractor keeps them
    as `original_type` on a Thing), merged by label into the account's suggestions.

    Not for a group collection's documents: the account's suggestions are its owner's to read,
    and other members' uploads (or a department the owner has left) must not show there."""
    grouped = await s.scalar(
        select(KbGroup.kb_id)
        .join(Document, Document.kb_id == KbGroup.kb_id)
        .where(Document.id == document_id)
    )
    if grouped is not None:
        return
    rows = (
        await s.execute(
            select(AttrValue.value, Entity.name)
            .join(Entity, Entity.id == AttrValue.entity_id)
            .where(AttrValue.document_id == document_id, AttrValue.name == "original_type")
        )
    ).all()
    report = coverage([{"type": t, "name": n} for t, n in rows], ontology or base_ontology())
    for label, count, examples in report.unmatched:
        if not label.strip():
            continue
        existing = await s.scalar(
            select(OntologySuggestion)
            .where(
                OntologySuggestion.account_id == account_id,
                OntologySuggestion.kind == "type",
                OntologySuggestion.label == label,
                OntologySuggestion.status == "open",
            )
            .with_for_update()
        )
        if existing is None:
            s.add(
                OntologySuggestion(
                    account_id=account_id,
                    kind="type",
                    label=label,
                    count=count,
                    examples=list(examples)[:MAX_EXAMPLES],
                )
            )
        else:
            existing.count += count
            merged = list(existing.examples or [])
            merged += [e for e in examples if e not in merged]
            existing.examples = merged[:MAX_EXAMPLES]
    await s.commit()


async def recover_jobs(app: FastAPI) -> None:
    """On startup: `running` jobs go back to `queued`, documents stuck in parsing are reset, and
    the runner starts on whatever is queued."""
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(IngestJob)
            .where(IngestJob.status == "running")
            .values(status="queued", started_at=None)
        )
        await s.execute(
            update(Document)
            .where(Document.status.in_(("parsing", "queued")))
            .values(status="failed", error=INTERRUPTED)
        )
        await s.commit()
    kick(app)


async def stop_jobs(app: FastAPI) -> None:
    """Cancel the runner and running jobs (shutdown, tests). Their rows stay `running`, so the
    next start queues them again."""
    rt = runtime(app)
    rt.stopping = True
    tasks = list(rt.tasks)
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    rt.stopping = False
    rt.running.clear()
    rt.draining = False
