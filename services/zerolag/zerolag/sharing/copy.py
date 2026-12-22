"""Making your own copy of an agent or AI employee you can use (Level 10, plan 2c).

The copy is the copier's: a new project with its own id (so a fresh slug, keys and webhook
secret come only when they deploy it or turn outside access on). It carries the title, the
current plan, the pinned skills the copier can use and the saved test cases that came from the
build. Routines come as definitions turned off; the plan's apps act only through the copier's
own connections, with no standing permission. A chat, io or task agent is built again on the
copier's account (they pay); an AI employee is activated for them.

It never carries the builder transcript, feedback, saved cases from feedback or the owner,
memory, approvals, standing permissions, connections, runs, version history, autonomy or
auto-approve settings, outside access, the Can ask list, team members or the agent's own
documents. Of the collections the agent is connected to, the copy is connected only to those
the copier can read now (`orgs.access.readable_kb_ids`: a company collection, a department's
they are in, one shared with them); the others are left out of the plan and listed as the
owner's knowledge. What a copier might miss is listed back.
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.employees.identity import activate
from zerolag.employees.models import Employee
from zerolag.generate.build import start_build
from zerolag.handoffs.models import CanAsk
from zerolag.knowledge.models import AgentConnection
from zerolag.knowledge.plan import name_key
from zerolag.orgs.access import readable_kb_ids, share_level
from zerolag.skills import library
from zerolag.versions import cases as saved
from zerolag.versions.cases import plan_data
from zerolag_knowledge.models import Document, KnowledgeBase

NOT_FOUND = "Not found"
NOTHING_TO_COPY = "This agent has no approved plan to copy yet."
CANT_COPY = "This agent's plan can't be copied."
OWN_DOCUMENTS = "its own documents"
OWNER_KNOWLEDGE = "the owner's knowledge"
TEAM_MEMBERS = "team members"
CAN_ASK = "the agents it can ask"


def skills_line(n: int) -> str:
    return f"{n} skill{'' if n == 1 else 's'} not shared with you"


async def _source_plan(db: AsyncSession, project: Project) -> dict[str, Any] | None:
    """The plan the agent runs now: an AI employee's active plan, else the current build's
    or the latest approved one. None when it has no approved plan."""
    employee = await db.scalar(select(Employee).where(Employee.project_id == project.id))
    if employee is not None:
        data = await db.scalar(
            select(PrdVersion.data).where(
                PrdVersion.project_id == project.id, PrdVersion.version == employee.prd_version
            )
        )
        return data if isinstance(data, dict) else None
    approved = await db.scalar(
        select(PrdVersion.id).where(
            PrdVersion.project_id == project.id, PrdVersion.approved_at.is_not(None)
        )
    )
    if approved is None:
        return None
    data = await plan_data(db, project.id)
    return data or None


async def _usable_pins(
    db: AsyncSession, owner_id: str, person: User, pins: list[Any]
) -> tuple[list[Any], int]:
    """The pins the copier can use (a Zerolag starter, their own skill, or one shared with
    them now), and how many were left out. A pin resolves as when the agent runs: in the
    agent owner's library, or the colleague's it names (`ownerId`); a skill of the copier's
    of the same name is a different skill and never stands in for it. A kept pin of someone
    else's skill names its owner, so it resolves in their library for the copier too."""
    kept: list[Any] = []
    dropped = 0
    for pin in pins:
        name = pin.get("name") if isinstance(pin, dict) else None
        skill = (
            await library.get(db, owner_id, name, library.pin_owner(pin))
            if isinstance(name, str)
            else None
        )
        if skill is None:
            dropped += 1
        elif skill.owner_id in (None, person.id):
            kept.append({k: v for k, v in pin.items() if k != "ownerId"})
        elif await library.find(db, person.id, name, skill.owner_id) is not None:
            kept.append({**pin, "ownerId": skill.owner_id})
        else:
            dropped += 1
    return kept, dropped


async def _has_own_documents(db: AsyncSession, project: Project) -> bool:
    found = await db.scalar(
        select(Document.id)
        .join(KnowledgeBase, KnowledgeBase.id == Document.kb_id)
        .where(
            KnowledgeBase.account_id == project.owner_id,
            KnowledgeBase.level == "agent",
            KnowledgeBase.agent_id == project.id,
            Document.superseded_by.is_(None),
        )
        .limit(1)
    )
    return found is not None


async def _connections(
    db: AsyncSession, source: Project, person: User
) -> tuple[list[tuple[KnowledgeBase, bool]], bool]:
    """The source's connected collections the copier can read now, each with whether the
    connection is on; and whether any connected collection is one they can't read."""
    rows = (
        await db.execute(
            select(KnowledgeBase, AgentConnection.enabled)
            .join(AgentConnection, AgentConnection.kb_id == KnowledgeBase.id)
            .where(AgentConnection.agent_id == source.id)
            .order_by(KnowledgeBase.id)
        )
    ).all()
    readable = set(
        await db.scalars(
            select(KnowledgeBase.id).where(
                KnowledgeBase.id.in_([kb.id for kb, _ in rows]),
                KnowledgeBase.id.in_(readable_kb_ids(person.id)),
            )
        )
    )
    kept = [(kb, on) for kb, on in rows if kb.id in readable]
    return kept, len(kept) < len(rows)


def _names(value: Any) -> list[str]:
    return [n for n in value if isinstance(n, str)] if isinstance(value, list) else []


async def _stripped(
    db: AsyncSession,
    source: Project,
    person: User,
    data: dict[str, Any],
    readable: list[tuple[KnowledgeBase, bool]],
    unreadable: bool,
) -> tuple[dict[str, Any], list[str]]:
    """The plan for the copy (version 1), and what was left out of it, in the order shown.
    The plan keeps only the knowledge names of `readable` (the source's connected collections
    the copier can read)."""
    plan = dict(data)
    dropped: list[str] = []
    if await _has_own_documents(db, source):
        dropped.append(OWN_DOCUMENTS)
    keep = {name_key(kb.name) for kb, _ in readable}
    owner_knowledge = unreadable
    knowledge = plan.get("knowledge")
    if isinstance(knowledge, dict) and knowledge.get("companyKnowledge"):
        names = _names(knowledge.get("companyKnowledge"))
        kept = [n for n in names if name_key(n) in keep]
        owner_knowledge = owner_knowledge or len(kept) < len(names)
        plan["knowledge"] = {**knowledge, "companyKnowledge": kept}
        if not kept:  # a knowledge agent keeps its purpose: it answers from documents added
            plan["knowledge"]["ownDocuments"] = True
    employee = plan.get("employee")
    if isinstance(employee, dict) and employee.get("knowledgeBases"):
        names = _names(employee.get("knowledgeBases"))
        kept = [n for n in names if name_key(n) in keep]
        owner_knowledge = owner_knowledge or len(kept) < len(names)
        plan["employee"] = {**employee, "knowledgeBases": kept}
    if owner_knowledge:
        dropped.append(OWNER_KNOWLEDGE)
    pins = plan.get("skills") if isinstance(plan.get("skills"), list) else []
    plan["skills"], skills_dropped = await _usable_pins(db, source.owner_id, person, pins)
    if skills_dropped:
        dropped.append(skills_line(skills_dropped))
    if plan.get("team") is not None:
        plan["team"] = None
        dropped.append(TEAM_MEMBERS)
    can_ask = select(CanAsk.member_project_id).where(CanAsk.employee_project_id == source.id)
    if await db.scalar(can_ask.limit(1)) is not None:
        dropped.append(CAN_ASK)
    plan["version"], plan["changed"] = 1, []
    view = PrdView.model_validate(plan)
    return view.model_dump(by_alias=True, mode="json"), dropped


async def copy_agent(
    app: FastAPI, db: AsyncSession, person: User, project_id: str
) -> tuple[Project, list[str]]:
    """Make `person`'s own copy of the agent; (the new project, what was not copied). Raises
    HTTPException 404 unless they own it or a share reaches them (an outside collaborator,
    in helper mode, finds nothing; nobody finds a disabled owner's agent), 409 when the agent
    has no approved plan (or one that no longer validates). Commits."""
    source = await db.scalar(
        select(Project).where(Project.id == project_id, Project.kind == "agent")
    )
    # The owner, or a share reaching the person (use or edit). Never a collaborator by that
    # alone: helper mode lets an outside person work on the owner's agent, not take it away.
    owner = await db.get(User, source.owner_id) if source is not None else None
    level = (
        await share_level(db, person, "agent", source.owner_id, source.id)
        if source is not None and owner is not None and owner.disabled_at is None
        else None
    )
    if source is None or level is None:  # a disabled owner's agent is found by nobody
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    data = await _source_plan(db, source)
    if data is None:
        raise HTTPException(status_code=409, detail=NOTHING_TO_COPY)
    readable, unreadable = await _connections(db, source, person)
    try:
        plan, dropped = await _stripped(db, source, person, data, readable, unreadable)
    except ValueError:  # a stored plan that no longer validates
        raise HTTPException(status_code=409, detail=CANT_COPY) from None
    project = Project(owner_id=person.id, title=source.title, prompt="", status="approved")
    db.add(project)
    await db.flush()
    db.add(
        PrdVersion(
            project_id=project.id,
            owner_id=person.id,
            version=1,
            data=plan,
            approved_at=datetime.now(UTC),
        )
    )
    for kb, on in readable:  # the collections the copier can read, as they were connected
        db.add(AgentConnection(agent_id=project.id, kb_id=kb.id, enabled=on))
    await db.flush()
    await saved.copy_build_source_cases(db, source.id, project.id, person.id)
    if plan.get("template") == "employee":
        # activated for the copier, never built; its routines wait for them to turn them on
        await activate(db, project, 1, routines_on=False)
        project.status = "ready"
        await db.commit()
        from zerolag.autonomy import pools  # pools run agents, which import this module

        pools.after_plan_version(app, project.id, person.id)
    else:
        # built again on the copier's account: its model calls are theirs (commits)
        await start_build(app, db, project, 1)
    return project, dropped
