"""An agent's checklist scope: which documents it may see."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import Project
from zerolag.ids import new_id
from zerolag.knowledge.models import AgentConnection, AgentKnowledge, DocumentSwitch
from zerolag_knowledge.models import Document, KnowledgeBase
from zerolag_knowledge.scope import Scope


async def ensure_agent_kb(db: AsyncSession, owner_id: str, agent_id: str) -> KnowledgeBase:
    """The agent's own knowledge base, created on first use. The caller owns the agent."""
    link = await db.get(AgentKnowledge, agent_id)
    if link is not None:
        kb = await db.get(KnowledgeBase, link.kb_id)
        if kb is not None and kb.account_id == owner_id:
            return kb
        if kb is not None:
            raise LookupError("That agent doesn't exist.")
    project = await db.scalar(
        select(Project).where(Project.id == agent_id, Project.owner_id == owner_id)
    )
    if project is None:
        raise LookupError("That agent doesn't exist.")
    kb = KnowledgeBase(
        id=new_id("kb"), account_id=owner_id, name=project.title, level="agent", agent_id=agent_id
    )
    db.add(kb)
    await db.flush()
    if link is None:
        db.add(AgentKnowledge(agent_id=agent_id, kb_id=kb.id))
    else:
        link.kb_id = kb.id
    await db.flush()
    return kb


async def scope_for_agent(db: AsyncSession, agent_id: str) -> Scope:
    """The agent's own switched-on documents plus those of its connected, enabled company
    knowledge bases. Everything is limited to the agent owner's account: a switch or connection
    row that points elsewhere (or at something deleted) adds nothing. Documents default to on."""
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
            KnowledgeBase.account_id == owner_id,
            KnowledgeBase.level == "company",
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
