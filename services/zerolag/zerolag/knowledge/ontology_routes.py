"""The Studio's ontology API: see the account's ontology, upload one (YAML or OWL), draft one from
a knowledge base's body pages, activate a saved version, and review suggested additions.

Versions are immutable and content-addressed (`zerolag_ontology`); which one the account extracts
with is a row in `account_ontology`. Drafting and uploading save a version but never activate it:
the owner reads it first. Everything is scoped to the signed-in owner."""

import logging
import re
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import current_user
from zerolag.accounts.models import User
from zerolag.http import require_json
from zerolag.ids import new_id
from zerolag.knowledge import jobs
from zerolag.knowledge.models import AccountOntology, KbGroup, KbSetting, OntologySuggestion
from zerolag.knowledge.ontology import active_ontology, active_version, load_version
from zerolag.knowledge.scope import readable_document_ids
from zerolag.knowledge.wiki_routes import gone, wiki
from zerolag.orgs.access import wiki_access
from zerolag.scoped import OwnerScope, owner_scope
from zerolag_knowledge.config import KnowledgeSettings
from zerolag_knowledge.llm import LLMError
from zerolag_knowledge.models import AttrValue, Chunk, Document, Entity, KnowledgeBase, Mention
from zerolag_ontology.coverage import coverage
from zerolag_ontology.draft import draft as draft_ontology
from zerolag_ontology.load import base as base_ontology
from zerolag_ontology.load import extend, load_owl, load_yaml
from zerolag_ontology.model import (
    EntityType,
    Ontology,
    OntologyError,
    RelationType,
    pascal_case,
    snake_case,
)
from zerolag_ontology.versions import OntologyStore, OntologyVersion

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/knowledge/ontology")

Scope = Annotated[OwnerScope, Depends(owner_scope)]

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 64 * 1024  # the form's own framing
DRAFT_DOCUMENTS = 5
DRAFT_CHARS_PER_DOCUMENT = 6000
SKIP_PAGES = 2  # cover pages and back matter make poor ontologies (plan 1)

TOO_LARGE = "This ontology file is larger than 5 MB."
BAD_TYPE = "Upload a YAML file (.yaml or .yml) or an OWL file (.owl, .rdf, .ttl or .xml)."
NO_FILE = "Choose an ontology file to upload."
NOT_UTF8 = "The ontology file is not valid text."
NO_VERSION = "That ontology version doesn't exist."
NO_SUGGESTION = "That suggestion isn't in your knowledge."
NOT_OPEN = "That suggestion has already been reviewed."
TOO_SHORT = "There is no text in this collection to draft company terms from yet."
NO_RELATION_ENDS = "Choose the two entity types this relation connects before accepting it."
GATEWAY_DOWN = "The model service didn't answer. Try again."
CANT_REEXTRACT = "The original upload is no longer stored. Upload this document again to apply it."


async def require_small_multipart(
    request: Request, _user: Annotated[User, Depends(current_user)]
) -> None:
    """Refused by its declared size before the body is read."""
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind != "multipart/form-data":
        raise HTTPException(status_code=415, detail="Content-Type must be multipart/form-data")
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > MAX_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail=TOO_LARGE)


class DraftBody(BaseModel):
    kb_id: str = Field(min_length=1, max_length=64)


class ActivateBody(BaseModel):
    version: str = Field(min_length=1, max_length=64)


class ReviewBody(BaseModel):
    action: Literal["accept", "reject"]
    source: str | None = Field(default=None, max_length=80)  # a relation's two ends
    target: str | None = Field(default=None, max_length=80)


def _store(request: Request) -> OntologyStore:
    return OntologyStore(request.app.state.engine)


def _summary(ont: Ontology) -> dict:
    return {
        "version": ont.version,
        "parent": ont.parent,
        "entity_types": [
            {
                "name": t.name,
                "description": t.description,
                "aliases": t.aliases,
                "attributes": t.attributes,
                "examples": t.examples,
            }
            for t in ont.entity_types.values()
        ],
        "relation_types": [
            {"name": r.name, "source": r.source, "target": r.target, "description": r.description}
            for r in ont.relation_types.values()
        ],
    }


async def _set_active(db: AsyncSession, account_id: str, version: str) -> None:
    await db.execute(
        insert(AccountOntology)
        .values(account_id=account_id, active_version=version, updated_at=datetime.now(UTC))
        .on_conflict_do_update(
            index_elements=["account_id"],
            set_={"active_version": version, "updated_at": datetime.now(UTC)},
        )
    )


def _plain(exc: OntologyError) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


# --- view ----------------------------------------------------------------------------------------


@router.get("")
async def get_ontology(scope: Scope, request: Request) -> dict:
    db, owner = scope.db, scope.owner_id
    store = _store(request)
    version = await active_version(db, owner)
    current = await active_ontology(db, store, owner)
    saved = (
        await db.scalars(
            select(OntologyVersion)
            .where(OntologyVersion.account_id == owner)
            .order_by(OntologyVersion.created_at.desc(), OntologyVersion.version)
        )
    ).all()
    base = base_ontology()
    versions = [
        {
            "version": v.version,
            "parent": v.parent,
            "created_at": v.created_at.isoformat(),
            "active": v.version == current.version,
        }
        for v in saved
    ]
    versions.append(
        {
            "version": base.version,
            "parent": None,
            "created_at": None,
            "active": current.version == base.version,
            "base": True,
        }
    )
    # Only entities from documents the owner may read now: a group collection under their
    # account whose department they left keeps its names to itself.
    readable = readable_document_ids(owner)
    seen = (
        select(Mention.id)
        .where(Mention.entity_id == Entity.id, Mention.document_id.in_(readable))
        .exists()
    )
    rows = (
        await db.execute(
            select(Entity.type, Entity.name).where(
                Entity.account_id == owner, Entity.type != "Thing", seen
            )
        )
    ).all()
    originals = (
        await db.execute(
            select(AttrValue.value, Entity.name)
            .join(Entity, Entity.id == AttrValue.entity_id)
            .where(
                Entity.account_id == owner,
                AttrValue.name == "original_type",
                AttrValue.document_id.in_(readable),
            )
        )
    ).all()
    report = coverage(
        [{"type": t, "name": n} for t, n in [*rows, *originals]],
        current,
    )
    return {
        "active_version": version,
        "ontology": _summary(current),
        "versions": versions,
        "coverage": {
            "by_type": report.by_type,
            "unmatched": [
                {"label": label, "count": count, "examples": examples}
                for label, count, examples in report.unmatched
            ],
        },
    }


# --- upload --------------------------------------------------------------------------------------


@router.post("/upload", status_code=201, dependencies=[Depends(require_small_multipart)])
async def upload_ontology(scope: Scope, request: Request, file: UploadFile | None = None) -> dict:
    if file is None:
        raise HTTPException(status_code=422, detail=NO_FILE)
    name = (file.filename or "").lower()
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=TOO_LARGE)
    try:
        if name.endswith((".yaml", ".yml")):
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise OntologyError(NOT_UTF8) from None
            ontology, skipped = load_yaml(text)
        elif name.endswith((".owl", ".rdf", ".ttl", ".xml")):
            ontology, skipped = load_owl(data)
        else:
            raise HTTPException(status_code=422, detail=BAD_TYPE)
        version = await _store(request).save(scope.owner_id, ontology)
    except OntologyError as exc:
        raise _plain(exc) from None
    return {"version": version, "active": False, "skipped": skipped, **_counts(ontology)}


def _counts(ont: Ontology) -> dict:
    return {"entity_types": len(ont.entity_types), "relation_types": len(ont.relation_types)}


# --- draft ---------------------------------------------------------------------------------------


def _body_chunks(chunks: list) -> list:
    """A document's chunks without the first and last two pages (a chunk on no page counts by its
    place in the document), the biggest first. A document of fewer than five pages is used whole."""
    key = lambda c: c.page if c.page is not None else c.ordinal
    pages = sorted({key(c) for c in chunks})
    if len(pages) < 5:  # too short to have cover pages apart from the body: use all of it
        keep = set(pages)
    else:
        keep = set(pages[SKIP_PAGES:-SKIP_PAGES])
    return sorted(
        (c for c in chunks if key(c) in keep), key=lambda c: (-len(c.text), key(c), c.ordinal)
    )


def pick_samples(chunks_by_doc: dict[str, list]) -> list[tuple[str, list[str], str]]:
    """(document id, chosen chunk ids, text) for up to five documents with the most body text."""
    picked = []
    for doc_id, chunks in chunks_by_doc.items():
        body = _body_chunks(chunks)
        ids, parts, used = [], [], 0
        for c in body:
            room = DRAFT_CHARS_PER_DOCUMENT - used
            if room <= 0:
                break
            ids.append(c.id)
            parts.append(c.text[:room])
            used += min(len(c.text), room)
        if parts:
            picked.append((doc_id, ids, "\n\n".join(parts), sum(len(c.text) for c in body)))
    picked.sort(key=lambda p: (-p[3], p[0]))
    return [(d, i, t) for d, i, t, _ in picked[:DRAFT_DOCUMENTS]]


@router.post("/draft", dependencies=[Depends(require_json)])
async def draft(body: DraftBody, scope: Scope, request: Request) -> dict:
    # The person's agent's own knowledge base, or a collection they may read now (a group one
    # stays under its creator's account after they leave its group: that isn't enough).
    kb = await scope.db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == body.kb_id))
    if kb is None or (kb.level == "agent" and kb.account_id != scope.owner_id):
        raise gone()
    if kb.level != "agent":
        user = await scope.db.get(User, scope.owner_id)
        await wiki(scope.db, user, kb.id, "read")
    rows = (
        await scope.db.execute(
            select(Chunk.id, Chunk.document_id, Chunk.page, Chunk.ordinal, Chunk.text)
            .join(Document, Document.id == Chunk.document_id)
            .where(
                Chunk.kb_id == kb.id,
                Document.status == "indexed",
                Document.superseded_by.is_(None),
            )
            .order_by(Chunk.document_id, Chunk.ordinal)
        )
    ).all()
    by_doc: dict[str, list] = {}
    for row in rows:
        by_doc.setdefault(row.document_id, []).append(row)
    samples = pick_samples(by_doc)
    if not samples:
        raise HTTPException(status_code=422, detail=TOO_SHORT)

    app, owner = request.app, scope.owner_id
    capped = await jobs._cap_reached(app, owner)
    if capped:
        raise HTTPException(status_code=429, detail=capped)
    store = _store(request)
    base = await active_ontology(scope.db, store, owner)
    await scope.db.rollback()  # no transaction held open across the model call
    plaintext, token_id = await jobs.issue_job_token(app, owner, "ontology-draft")
    llm = jobs.LLM(base_url=app.state.settings.agent_gateway_url, token=plaintext)
    try:
        result = await draft_ontology(
            [text for _, _, text in samples],
            llm=llm,
            model=KnowledgeSettings().escalate_model,
            base=base,
        )
    except OntologyError as exc:
        raise _plain(exc) from None
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc) or GATEWAY_DOWN) from None
    finally:
        close = getattr(llm, "aclose", None)
        if close is not None:
            await close()
        await jobs.revoke_token(app, token_id)
    version = await store.save(owner, result.ontology)
    return {
        "version": version,
        "active": False,
        "cost_usd": result.cost_usd,
        "folded": result.folded,
        "sources": [{"document_id": d, "chunk_ids": ids} for d, ids, _ in samples],
        "ontology": _summary(result.ontology),
    }


# --- activate ------------------------------------------------------------------------------------


@router.post("/activate", dependencies=[Depends(require_json)])
async def activate(body: ActivateBody, scope: Scope, request: Request) -> dict:
    try:
        ont = await load_version(_store(request), scope.owner_id, body.version)
    except OntologyError:
        raise HTTPException(status_code=404, detail=NO_VERSION) from None
    await _set_active(scope.db, scope.owner_id, ont.version)
    await scope.db.commit()
    return {"active_version": ont.version}


# --- suggestions ---------------------------------------------------------------------------------


def _suggestion_json(s: OntologySuggestion) -> dict:
    return {
        "id": s.id,
        "kind": s.kind,
        "label": s.label,
        "count": s.count,
        "examples": s.examples or [],
        "status": s.status,
        "created_at": s.created_at.isoformat(),
    }


@router.get("/suggestions")
async def list_suggestions(scope: Scope) -> list[dict]:
    rows = await scope.db.scalars(
        select(OntologySuggestion)
        .where(OntologySuggestion.account_id == scope.owner_id)
        .order_by(OntologySuggestion.status, OntologySuggestion.count.desc(), OntologySuggestion.id)
    )
    return [_suggestion_json(s) for s in rows]


def _addition(s: OntologySuggestion, body: ReviewBody, current: Ontology) -> Ontology:
    if s.kind == "type":
        name = pascal_case(s.label)
        if not name or not name[0].isalpha():
            raise OntologyError(f"{s.label!r} can't be used as an entity type name.")
        aliases = [s.label] if s.label != name else []
        description = "Added from a suggestion; it appeared in your documents."
        return Ontology(
            entity_types={
                name: EntityType(
                    name=name,
                    description=description,
                    examples=list(s.examples or [])[:5],
                    aliases=aliases,
                )
            }
        )
    name = snake_case(s.label)
    if not body.source or not body.target:
        raise OntologyError(NO_RELATION_ENDS)
    for end in (body.source, body.target):
        if end not in current.entity_types:
            raise OntologyError(f"{end} is not an entity type in your ontology.")
    if not name:
        raise OntologyError(f"{s.label!r} can't be used as a relation name.")
    return Ontology(
        relation_types={
            name: RelationType(
                name=name,
                source=body.source,
                target=body.target,
                description="Added from a suggestion; it appeared in your documents.",
            )
        }
    )


def _like(label: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", label) + "%"


async def _requeue(
    scope: OwnerScope, request: Request, label: str
) -> tuple[list[dict], list[dict]]:
    """Queue extraction again for the documents of graph-enabled knowledge bases that mention the
    label. A document is re-read from its stored original (the newest finished upload, kept while
    the document is current); one whose original is gone is listed back to the owner instead."""
    db, owner = scope.db, scope.owner_id
    # Group collections under the owner's account count only where they still edit them.
    user = await db.get(User, owner)
    editable: list[str] = []
    for kb in await db.scalars(
        select(KnowledgeBase)
        .join(KbGroup, KbGroup.kb_id == KnowledgeBase.id)
        .where(KnowledgeBase.account_id == owner)
    ):
        level, readable = await wiki_access(db, user, kb)
        if readable and level in ("manage", "edit"):
            editable.append(kb.id)
    grouped = select(KbGroup.kb_id).where(KbGroup.kb_id == KnowledgeBase.id).exists()
    mention = (
        select(Chunk.id)
        .where(Chunk.document_id == Document.id, Chunk.text.ilike(_like(label), escape="\\"))
        .exists()
    )
    docs = (
        await db.execute(
            select(Document.id, Document.kb_id, Document.filename)
            .join(KnowledgeBase, KnowledgeBase.id == Document.kb_id)
            .join(KbSetting, KbSetting.kb_id == KnowledgeBase.id)
            .where(
                KnowledgeBase.account_id == owner,
                ~grouped | KnowledgeBase.id.in_(editable),
                KbSetting.graph_enabled.is_(True),
                Document.status == "indexed",
                Document.superseded_by.is_(None),
                mention,
            )
            .order_by(Document.id)
        )
    ).all()
    settings = request.app.state.settings
    queued: list[dict] = []
    skipped: list[dict] = []
    for d in docs:
        stored = await jobs.original_path(settings, db, d.id)
        if stored is None:
            skipped.append({"document_id": d.id, "filename": d.filename, "reason": CANT_REEXTRACT})
            continue
        # The package returns an existing document untouched when the bytes match. Giving the
        # current version a marker hash makes the same bytes count as a new version of the file:
        # the job replaces the old chunks and graph (and carries the switches) in one transaction.
        # If the job fails, the old version stays current and searchable.
        prior = await db.scalar(select(Document.sha256).where(Document.id == d.id))
        await db.execute(
            update(Document).where(Document.id == d.id).values(sha256=f"reextract-{new_id('rx')}")
        )
        job = await jobs.enqueue(
            db, owner, d.kb_id, stored, d.filename, settings=settings, commit=False
        )
        job.reextract_of, job.prior_sha256 = d.id, prior
        queued.append({"document_id": d.id, "filename": d.filename, "job_id": job.id})
    return queued, skipped


@router.post("/suggestions/{suggestion_id}", dependencies=[Depends(require_json)])
async def review_suggestion(
    suggestion_id: str, body: ReviewBody, scope: Scope, request: Request
) -> dict:
    db, owner = scope.db, scope.owner_id
    s = await db.scalar(
        select(OntologySuggestion)
        .where(OntologySuggestion.id == suggestion_id, OntologySuggestion.account_id == owner)
        .with_for_update()
    )
    if s is None:
        raise HTTPException(status_code=404, detail=NO_SUGGESTION)
    if s.status != "open":
        raise HTTPException(status_code=409, detail=NOT_OPEN)
    if body.action == "reject":
        s.status = "rejected"
        await db.commit()
        return {"suggestion": _suggestion_json(s)}

    store = _store(request)
    try:
        current = await active_ontology(db, store, owner)
        extended = extend(current, _addition(s, body, current))
        if extended.version == current.version:
            raise OntologyError(f"{s.label} is already in your ontology.")
        version = await store.save(owner, extended)
    except OntologyError as exc:
        raise _plain(exc) from None
    await _set_active(db, owner, version)
    s.status = "accepted"
    queued, skipped = await _requeue(scope, request, s.label)
    try:
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    if queued:
        jobs.kick(request.app)
    if skipped:
        message = (
            f"Added {s.label}. {len(skipped)} document(s) mention it but can't be read "
            "again here: upload them again to extract it."
        )
    else:
        message = f"Added {s.label} and made it active."
    return {
        "suggestion": _suggestion_json(s),
        "version": version,
        "active_version": version,
        "requeued": queued,
        "not_requeued": skipped,
        "message": message,
    }
