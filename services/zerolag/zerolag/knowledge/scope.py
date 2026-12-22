"""An agent's checklist scope: which documents it may see."""

from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import Project
from zerolag.ids import new_id
from zerolag.knowledge.models import (
    AgentConnection,
    AgentKnowledge,
    DocumentSwitch,
    IngestJob,
    KbEditor,
    KbGroup,
    KbSetting,
)
from zerolag.orgs.access import readable_kb_ids
from zerolag.orgs.models import Share
from zerolag_knowledge.graph.store import delete_document
from zerolag_knowledge.models import Document, KnowledgeBase
from zerolag_knowledge.scope import Scope


async def ensure_agent_kb(db: AsyncSession, owner_id: str, agent_id: str) -> KnowledgeBase:
    """The agent's own knowledge base, created on first use. The caller owns the agent.

    Safe under concurrency: migration 0011 adds the unique index `uq_knowledge_bases_agent`
    on knowledge_bases (account_id, agent_id) where level = 'agent', so two racing calls
    insert once (ON CONFLICT DO NOTHING) and both re-select the same row."""
    project = await db.scalar(
        select(Project).where(Project.id == agent_id, Project.owner_id == owner_id)
    )
    if project is None:
        raise LookupError("That agent doesn't exist.")
    await db.execute(
        insert(KnowledgeBase)
        .values(
            id=new_id("kb"),
            account_id=owner_id,
            name=project.title,
            level="agent",
            agent_id=agent_id,
        )
        .on_conflict_do_nothing(
            index_elements=["account_id", "agent_id"], index_where=text("level = 'agent'")
        )
    )
    kb = await db.scalar(
        select(KnowledgeBase).where(
            KnowledgeBase.account_id == owner_id,
            KnowledgeBase.level == "agent",
            KnowledgeBase.agent_id == agent_id,
        )
    )
    await db.execute(
        insert(AgentKnowledge)
        .values(agent_id=agent_id, kb_id=kb.id)
        .on_conflict_do_update(index_elements=["agent_id"], set_={"kb_id": kb.id})
    )
    return kb


async def carry_switches(db: AsyncSession, old_document_id: str, new_document_id: str) -> None:
    """Copy every agent's switch for a document to the version that supersedes it, so a
    document the user switched off stays off after a re-upload.

    The ingest job runner (Task 6) must call this, in the same transaction that marks the old
    document superseded, whenever a new version supersedes an old one."""
    rows = (
        await db.execute(
            select(DocumentSwitch.agent_id, DocumentSwitch.enabled).where(
                DocumentSwitch.document_id == old_document_id
            )
        )
    ).all()
    for agent_id, enabled in rows:
        await db.execute(
            insert(DocumentSwitch)
            .values(agent_id=agent_id, document_id=new_document_id, enabled=enabled)
            .on_conflict_do_update(
                index_elements=["agent_id", "document_id"], set_={"enabled": enabled}
            )
        )


async def delete_kb(db: AsyncSession, kb: KnowledgeBase) -> None:
    """Delete a collection (the caller has checked the person may): its documents (through
    the package's provenance-safe delete), the base, then every connection, switch, own-agent
    link, group, editor, share and queued job that pointed at it. Every scope drops it at once."""
    kb_id = kb.id
    doc_ids = list(await db.scalars(select(Document.id).where(Document.kb_id == kb_id)))
    for doc_id in doc_ids:
        await delete_document(db, doc_id, commit=False)
    await db.execute(delete(Document).where(Document.kb_id == kb_id))
    await db.execute(delete(KnowledgeBase).where(KnowledgeBase.id == kb_id))
    await db.execute(delete(AgentConnection).where(AgentConnection.kb_id == kb_id))
    if doc_ids:
        await db.execute(delete(DocumentSwitch).where(DocumentSwitch.document_id.in_(doc_ids)))
    await db.execute(delete(AgentKnowledge).where(AgentKnowledge.kb_id == kb_id))
    await db.execute(delete(KbSetting).where(KbSetting.kb_id == kb_id))
    await db.execute(delete(KbGroup).where(KbGroup.kb_id == kb_id))
    await db.execute(delete(KbEditor).where(KbEditor.kb_id == kb_id))
    await db.execute(delete(Share).where(Share.kind == "wiki", Share.thing_id == kb_id))
    await db.execute(
        delete(IngestJob).where(IngestJob.kb_id == kb_id, IngestJob.status == "queued")
    )
    await db.execute(
        update(IngestJob)
        .where(IngestJob.kb_id == kb_id, IngestJob.status == "running")
        .values(status="failed", error="The collection was deleted.")
    )
    await db.flush()


async def scope_for_agent(db: AsyncSession, agent_id: str) -> Scope:
    """The agent's own switched-on documents plus those of its connected, enabled collections
    that its owner can read now (`readable_kb_ids`): a connection to a collection the owner
    lost (left the department, share withdrawn), or one elsewhere or deleted, adds nothing.
    Documents default to on."""
    owner_id = await db.scalar(select(Project.owner_id).where(Project.id == agent_id))
    if owner_id is None:
        return Scope.of([])

    own_kbs = select(KnowledgeBase.id).where(
        KnowledgeBase.account_id == owner_id,
        KnowledgeBase.level == "agent",
        KnowledgeBase.agent_id == agent_id,
    )
    company_kbs = (
        select(KnowledgeBase.id)
        .join(AgentConnection, AgentConnection.kb_id == KnowledgeBase.id)
        .where(
            AgentConnection.agent_id == agent_id,
            AgentConnection.enabled.is_(True),
            KnowledgeBase.id.in_(readable_kb_ids(owner_id)),
        )
    )
    off = select(DocumentSwitch.document_id).where(
        DocumentSwitch.agent_id == agent_id, DocumentSwitch.enabled.is_(False)
    )
    ids = await db.scalars(
        select(Document.id).where(
            Document.kb_id.in_(own_kbs.union(company_kbs)),
            Document.status == "indexed",
            Document.superseded_by.is_(None),
            Document.id.not_in(off),
        )
    )
    return Scope.of(ids.all())


def readable_document_ids(owner_id: str):
    """A select of every indexed, current document the person may read: their agents' own
    documents and every collection `readable_kb_ids` gives (their personal ones, their
    organisation's and departments' group ones, and those shared with them)."""
    own_agents = select(KnowledgeBase.id).where(
        KnowledgeBase.account_id == owner_id, KnowledgeBase.level == "agent"
    )
    return select(Document.id).where(
        Document.kb_id.in_(own_agents.union(readable_kb_ids(owner_id))),
        Document.status == "indexed",
        Document.superseded_by.is_(None),
    )


async def scope_for_owner(db: AsyncSession, owner_id: str) -> Scope:
    """Every indexed, current document the person may read (`readable_document_ids`). Delegate
    searches all of it."""
    ids = await db.scalars(readable_document_ids(owner_id))
    return Scope.of(ids.all())
