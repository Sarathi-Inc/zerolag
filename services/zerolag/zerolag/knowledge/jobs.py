"""Background ingest jobs, run inside the API process.

An upload is saved and queued (`enqueue`); `kick` starts the runner, which claims queued jobs
within the limits (2 running per account, 4 per process) and runs the package's `ingest` on each.
Jobs are rows, so a restart loses nothing: `recover_jobs` puts `running` jobs back in the queue.

Model calls (graph extraction) go through Zerolag's own gateway with a per-account `knowledge`
token, so they are metered and held to the owner's daily cap. The token's plaintext lives only in
this process's memory; a restart issues a new one and revokes the old.

Assumes a single API process, like builds do.
"""

import asyncio
import logging
import shutil
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.ids import new_id
from zerolag.knowledge.models import IngestJob, KbSetting, OntologySuggestion
from zerolag.knowledge.scope import carry_switches
from zerolag.proxy.limits import cap_sentence, effective_cap, spent_today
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

log = logging.getLogger(__name__)

PER_ACCOUNT = 2
PER_PROCESS = 4
MAX_EXAMPLES = 3

GATEWAY_DOWN = "The model service didn't answer. Try again."
INTERRUPTED = "Processing was interrupted. It will run again."
KB_DELETED = "The knowledge base was deleted."
GENERIC_FAILURE = "This document couldn't be processed. Try again."


@dataclass
class Runtime:
    """What the runner needs from the process. Tests replace the pieces."""

    embedder: Embedder | None = None
    reranker: Reranker | None = None
    # Builds the model client for an account (graph mode); None means the gateway client.
    llm_for: Any = None
    tokens: dict[str, str] = field(default_factory=dict)  # account id -> knowledge token
    token_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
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


async def _models(app: FastAPI) -> tuple[Embedder, Reranker]:
    """One embedder and one reranker per process, loaded once (the load is slow)."""
    rt = runtime(app)
    async with rt.load_lock:
        if rt.embedder is None:
            rt.embedder = FastEmbedder()
        if rt.reranker is None:
            rt.reranker = FastReranker()
    return rt.embedder, rt.reranker


def _safe_name(filename: str) -> str:
    name = Path(filename.replace("\\", "/")).name.strip().lstrip(".")
    return name[:200] or "document"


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
) -> IngestJob:
    """Save the upload under `knowledge_dir/<account>/<kb>/<job id>/<filename>` and queue a job.

    The file keeps its own name (the package versions documents by filename); the job id keeps
    two uploads of one name apart. The job row is committed here, before the caller responds.
    Call `kick(app)` afterwards to start the runner."""
    job_id = new_id("ijb")
    target = job_dir(settings, account_id, kb_id, job_id) / _safe_name(filename)

    def save() -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(upload_path, target)

    await asyncio.to_thread(save)
    job = IngestJob(id=job_id, account_id=account_id, kb_id=kb_id, status="queued")
    db.add(job)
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
            await s.commit()
            rt.running[job.account_id] += 1
            return job.id, job.account_id


async def _run_and_release(app: FastAPI, claimed: tuple[str, str]) -> None:
    job_id, account_id = claimed
    rt = runtime(app)
    try:
        await run_job(app, job_id)
    except asyncio.CancelledError:
        raise  # still `running` in the table: the next start queues it again
    except Exception:
        log.exception("ingest job %s crashed", job_id)
        await _finish(app, job_id, "failed", error=GENERIC_FAILURE)
    finally:
        rt.running[account_id] -= 1
        if rt.running[account_id] <= 0:
            del rt.running[account_id]
        if not rt.stopping:
            kick(app)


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


async def knowledge_token(app: FastAPI, account_id: str) -> str:
    """The account's knowledge token: issued once per process, the previous one revoked."""
    rt = runtime(app)
    lock = rt.token_locks.setdefault(account_id, asyncio.Lock())
    async with lock:
        token = rt.tokens.get(account_id)
        if token is not None:
            return token
        async with app.state.sessionmaker() as s:
            await s.execute(
                update(ModelToken)
                .where(
                    ModelToken.owner_id == account_id,
                    ModelToken.purpose == "knowledge",
                    ModelToken.revoked_at.is_(None),
                )
                .values(revoked_at=datetime.now(UTC))
            )
            plaintext, _ = await issue_token(s, account_id, "knowledge", "Knowledge ingest")
            await s.commit()
        rt.tokens[account_id] = plaintext
        return plaintext


async def _cap_reached(app: FastAPI, account_id: str) -> str | None:
    """The gateway's own cap sentence when today's cap is used up."""
    async with app.state.sessionmaker() as s:
        user = await s.get(User, account_id)
        if user is None:
            return None
        cap: Decimal = effective_cap(user, app.state.settings)
        if await spent_today(s, account_id, datetime.now(UTC)) >= cap:
            return cap_sentence(cap)
    return None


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


async def _make_llm(app: FastAPI, account_id: str) -> Any:
    rt = runtime(app)
    if rt.llm_for is not None:
        return await rt.llm_for(account_id)
    token = await knowledge_token(app, account_id)
    return LLM(base_url=app.state.settings.agent_gateway_url, token=token)


async def run_job(app: FastAPI, job_id: str) -> None:
    """Run one claimed job to `done` or `failed`. Never leaves a half-searchable document: the
    package stores a document, its chunks and its graph in one transaction."""
    async with app.state.sessionmaker() as s:
        job = await s.get(IngestJob, job_id)
        if job is None:
            return
        account_id, kb_id = job.account_id, job.kb_id
        kb = await s.get(KnowledgeBase, kb_id)
        graph = bool(
            kb is not None
            and await s.scalar(select(KbSetting.graph_enabled).where(KbSetting.kb_id == kb_id))
        )
    directory = job_dir(app, account_id, kb_id, job_id)
    try:
        if kb is None:
            await _finish(app, job_id, "failed", error=KB_DELETED)
            return
        files = sorted(directory.glob("*")) if directory.is_dir() else []
        if not files:
            await _finish(
                app, job_id, "failed", error="The uploaded file is missing. Upload it again."
            )
            return
        if graph:
            sentence = await _cap_reached(app, account_id)
            if sentence is not None:
                await _finish(app, job_id, "failed", error=sentence)
                return
        embedder, reranker = await _models(app)
        llm = _Watch(await _make_llm(app, account_id)) if graph else None
        ontology = base_ontology() if graph else None
        try:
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
                    )
                except pipeline.KnowledgeError as exc:
                    await s.rollback()
                    await _finish(app, job_id, "failed", error=str(exc))
                    return
                except pipeline.FileTooLargeError as exc:
                    await s.rollback()
                    await _finish(app, job_id, "failed", error=str(exc))
                    return
                if doc.status != "indexed":
                    await _finish(
                        app,
                        job_id,
                        "failed",
                        error=doc.error or pipeline.COULD_NOT_READ,
                        document_id=doc.id,
                    )
                    return
                if llm is not None and llm.errors and not llm.ok:
                    # Every model call failed: the facts are missing, so the document is not
                    # searchable (it can be uploaded again; the failed copy is processed anew).
                    sentence = await _cap_reached(app, account_id) or GATEWAY_DOWN
                    await _unindex(s, doc, sentence)
                    await _finish(app, job_id, "failed", error=sentence, document_id=doc.id)
                    return
                await _after_success(app, s, kb_id, account_id, doc, graph, embedder, reranker)
                cost = doc.graph_cost_usd or 0.0
        finally:
            if llm is not None:
                await llm.aclose()
        await _finish(app, job_id, "done", document_id=doc.id, cost=cost)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


async def _unindex(s: AsyncSession, doc: Document, sentence: str) -> None:
    await delete_document(s, doc.id, keep_row=True, commit=False)
    doc.status, doc.error = "failed", sentence
    await s.commit()
    from zerolag_knowledge.graph.view import invalidate

    invalidate(
        await s.scalar(select(KnowledgeBase.account_id).where(KnowledgeBase.id == doc.kb_id))
    )


async def _after_success(
    app: FastAPI,
    s: AsyncSession,
    kb_id: str,
    account_id: str,
    doc: Document,
    graph: bool,
    embedder: Embedder,
    reranker: Reranker,
) -> None:
    """Carry switches from the version this one replaced, refresh the KB's relevance floor and
    record the labels the ontology did not know. Each step is best effort: the document is
    already indexed."""
    try:
        old_ids = list(await s.scalars(select(Document.id).where(Document.superseded_by == doc.id)))
        for old_id in old_ids:
            await carry_switches(s, old_id, doc.id)
        await s.commit()
    except Exception:
        await s.rollback()
        log.exception("could not carry switches to document %s", doc.id)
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
    if graph:
        try:
            await record_suggestions(s, account_id, doc.id)
        except Exception:
            await s.rollback()
            log.exception("could not record ontology suggestions for document %s", doc.id)


async def record_suggestions(s: AsyncSession, account_id: str, document_id: str) -> None:
    """Entity labels the model used that the ontology has no type for (the extractor keeps them
    as `original_type` on a Thing), merged by label into the account's suggestions."""
    rows = (
        await s.execute(
            select(AttrValue.value, Entity.name)
            .join(Entity, Entity.id == AttrValue.entity_id)
            .where(AttrValue.document_id == document_id, AttrValue.name == "original_type")
        )
    ).all()
    report = coverage([{"type": t, "name": n} for t, n in rows], base_ontology())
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
    rt.tokens.clear()
