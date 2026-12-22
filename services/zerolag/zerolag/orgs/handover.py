"""Handing over a leaver's shared things: an organisation admin gives the agents, AI employees
and skills someone shared with the organisation to a current colleague, who owns them from
then on (and pays for them: deployed traffic, routines, builds).

Who gives: a member (before they are removed), or someone who has left and still owns things
shared with this organisation. For someone who has left, only shares to the organisation or
one of its departments count: those were certainly made while they were in it. Who receives:
a current, enabled member who isn't the giver. What: a thing the giver owns with a share in
this organisation; a lead AI employee brings its team members (the giver's).

What moves is the agent itself: its plan, builds, versions, tests, feedback, improvements,
autonomy, notices, runtime, its own knowledge base and its shares (`MOVES`); what it ran and
remembered inside Zerolag goes with it untouched (`FOLLOWS`). What is the
giver's own stays theirs: their threads, jobs, hand-offs, memory, approvals, standing
permissions, app connections and usage (`STAYS`). One transaction per handover, under the
organisation's lock and both people's handover locks. Functions flush but never commit."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, func, not_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantThread
from zerolag.autonomy.models import AgentAutonomy, DeployEvent, Notice, ReleaseWatch
from zerolag.builder.models import BuilderTurn, PrdVersion, Project
from zerolag.employees.models import Employee, EmployeeRoutine, EmployeeRoutinePerson
from zerolag.feedback.models import FeedbackItem
from zerolag.generate.models import Build
from zerolag.handoffs.models import CanAsk
from zerolag.improve.models import Improvement
from zerolag.orgs import service
from zerolag.orgs.models import Department, OrgMember, Share
from zerolag.orgs.service import NOT_FOUND, OrgError
from zerolag.outside.models import EmployeeKey, PersonalToken
from zerolag.proxy.tokens import ModelToken
from zerolag.runtime.models import AgentRuntime
from zerolag.sharing.models import ProjectCollaborator, ProjectInviteLink
from zerolag.skills.format import MAX_NAME
from zerolag.skills.library import pin_owner
from zerolag.skills.models import Skill
from zerolag.teams.models import TeamBuild
from zerolag.versions.models import AgentChange, AgentVersion, CaseRun, SavedCase
from zerolag_knowledge.models import KnowledgeBase

NOTHING_SHARED = "Nothing of theirs is shared with your organisation."
NOTHING_CHOSEN = "Choose what to hand over."
NOT_THEMSELVES = "Choose a colleague other than the person handing over."
DEPLOYING = "Wait for its deploy to finish, then hand it over."


def not_a_member(email: str) -> str:
    return f"{email} isn't a member of your organisation."


def being_changed(title: str) -> str:
    return f"{title} is being built or changed right now. Try again in a minute."


def handed_over(email: str) -> str:
    return f"Handed over to {email}."


# Every table with an owner and an agent column is in one of these three (a test checks it,
# so a new table can't be missed). MOVES: rewritten to the receiver for the moved agents.
MOVES: tuple[str, ...] = (
    "projects",
    "prd_versions",
    "builder_turns",
    "builds",
    "agent_versions",
    "agent_changes",
    "saved_cases",
    "case_runs",
    "agent_runtimes",
    "employees",
    "team_builds",
    "agent_autonomy",
    "deploy_events",
    "release_watch",
    "notices",
    "improvements",
    "feedback_items",
    "employee_can_ask",
    "model_tokens",  # the deployed agent's own (`agent`) tokens only: its traffic bills the owner
    "knowledge.knowledge_bases",  # the agent's own knowledge base
    "shares",  # only agent and skill shares; memory and connection shares stay the giver's
    "skills",
)
# STAYS: the person's own, untouched (or removed from them, as noted).
STAYS: dict[str, str] = {
    "app_calls": "the giver's own app calls (and the connection and its owner they ran on)",
    "approvals": "the giver's own approval cards, with their connection and approver",
    "browser_runs": "the giver's own browser runs",
    "standing_permissions": "the giver's own standing permissions; inert once they lose reach",
    "assistant_threads": "the giver's own conversations; the receiver gets a fresh chat thread",
    "assistant_jobs": "the giver's own jobs; those out of reach are stopped",
    "tool_events": "the giver's usage history",
    "usage_events": "the giver's usage history",
    "history_entries": "the giver's own history",
    "token_events": "the giver's personal tokens' audit log",
    "token_requests": "the giver's tokens' requests; answering re-checks ownership",
    "handoffs": "the trace of the giver's own jobs (sealed input and result)",
    "employee_tasks": "outside tasks the giver's keys started",
    "employee_keys": "the giver's outside-access keys: revoked, never moved",
    "employee_routine_people": "per-person routine state: the giver's and receiver's removed",
    "memories": "the giver's own memory (its source agent is only where it was learnt)",
    "personal_tokens": "the giver's own tokens: the moved agents are pruned from project_ids",
    "preview_sessions": "per-person previews: the giver's preview of a moved agent is stopped",
    "project_collaborators": "helper-mode collaborators keep their row; the receiver's goes",
    "project_invite_links": "the giver's unused invite links to a moved agent are revoked",
    "skill_prefs": "each person's own Delegate choice for a skill, the giver's included",
}
# FOLLOWS: keyed by the agent alone, so they go with it untouched. Their `user_id` is the
# deployed agent's own end user (X-User-Id), not a Zerolag person: never rewritten.
FOLLOWS: dict[str, str] = {
    "native_runs": "the agent's runs inside Zerolag; user_id is its own end user",
    "native_conversations": "the agent's conversations; user_id is its own end user",
    "native_memories": "what the agent remembers of its end users; user_id is theirs",
    "native_feedback": "its end users' feedback; user_id is theirs",
}

_GIVER_LOCK = "handover:"


@dataclass(frozen=True)
class Result:
    receiver_email: str
    project_ids: list[str]
    skill_ids: list[str]


def _in_org(org_id: str, *, people: bool):
    """Shares whose audience is this organisation, one of its departments, or (with
    `people`) one of its current members."""
    audiences = [
        and_(Share.audience_kind == "organisation", Share.audience_id == org_id),
        and_(
            Share.audience_kind == "department",
            Share.audience_id.in_(select(Department.id).where(Department.org_id == org_id)),
        ),
    ]
    if people:
        audiences.append(
            and_(
                Share.audience_kind == "person",
                Share.audience_id.in_(select(OrgMember.user_id).where(OrgMember.org_id == org_id)),
            )
        )
    return or_(*audiences)


def _live_owned(owner_id: str):
    """The shared thing exists and is still this person's."""
    agent = and_(
        Share.kind == "agent",
        Share.thing_id.in_(
            select(Project.id).where(Project.owner_id == owner_id, Project.kind == "agent")
        ),
    )
    skill = and_(
        Share.kind == "skill",
        Share.thing_id.in_(select(Skill.id).where(Skill.owner_id == owner_id)),
    )
    return or_(agent, skill)


async def _is_member(db: AsyncSession, org_id: str, user_id: str) -> bool:
    found = await db.scalar(
        select(OrgMember.user_id).where(OrgMember.org_id == org_id, OrgMember.user_id == user_id)
    )
    return found is not None


async def _shared_ids(db: AsyncSession, org_id: str, giver_id: str) -> tuple[set[str], set[str]]:
    """(agent ids, skill ids) the giver owns with a share in this organisation."""
    member = await _is_member(db, org_id, giver_id)
    rows = (
        await db.execute(
            select(Share.kind, Share.thing_id).where(
                Share.owner_id == giver_id,
                _live_owned(giver_id),
                _in_org(org_id, people=member),
            )
        )
    ).all()
    things = set(rows)
    if not member and things:
        # Someone who left: a thing they share in the organisation they are in now is in use
        # there, and isn't this organisation's to hand over.
        now_in = await db.scalar(select(OrgMember.org_id).where(OrgMember.user_id == giver_id))
        if now_in is not None:
            things -= set(
                (
                    await db.execute(
                        select(Share.kind, Share.thing_id).where(
                            Share.owner_id == giver_id, _in_org(now_in, people=True)
                        )
                    )
                ).all()
            )
    agents = {t for k, t in things if k == "agent"}
    skills = {t for k, t in things if k == "skill"}
    return agents, skills


async def _team(db: AsyncSession, owner_id: str, lead_id: str) -> list[str]:
    """The lead's team members the same person owns: its Can ask list and its drafted members."""
    listed = select(CanAsk.member_project_id).where(
        CanAsk.employee_project_id == lead_id, CanAsk.owner_id == owner_id
    )
    rows = await db.scalars(
        select(Project.id)
        .where(
            Project.owner_id == owner_id,
            Project.kind == "agent",
            Project.id != lead_id,
            or_(Project.id.in_(listed), Project.team_lead_id == lead_id),
        )
        .order_by(Project.title, Project.id)
    )
    return list(rows)


async def _candidates(db: AsyncSession, org_id: str, giver_id: str) -> dict[str, Any]:
    agent_ids, skill_ids = await _shared_ids(db, org_id, giver_id)
    if not agent_ids and not skill_ids:
        raise OrgError(404, NOTHING_SHARED)
    projects = (
        await db.scalars(
            select(Project).where(Project.id.in_(agent_ids)).order_by(Project.title, Project.id)
        )
    ).all()
    employees = set(
        await db.scalars(select(Employee.project_id).where(Employee.project_id.in_(agent_ids)))
    )
    agents = []
    for p in projects:
        team = await _team(db, giver_id, p.id)
        titles = (
            list(await db.scalars(select(Project.title).where(Project.id.in_(team))))
            if team
            else []
        )
        agents.append(
            {
                "id": p.id,
                "title": p.title,
                "kind": "employee" if p.id in employees else "agent",
                "team_members": sorted(titles),
            }
        )
    skills = (
        await db.scalars(select(Skill).where(Skill.id.in_(skill_ids)).order_by(Skill.name))
    ).all()
    return {"agents": agents, "skills": [{"id": s.id, "name": s.name} for s in skills]}


async def handover_candidates(db: AsyncSession, admin: User, giver_id: str) -> dict[str, Any]:
    """`{agents: [{id, title, kind, team_members: [title]}], skills: [{id, name}]}`: what of
    the giver's can be handed over. 404 (`NOTHING_SHARED`) when there is nothing."""
    m = await service._admin(db, admin)
    return await _candidates(db, m.org_id, giver_id)


async def former_members(db: AsyncSession, admin: User) -> list[dict[str, Any]]:
    """People no longer in the admin's organisation who still own things shared with it (with
    the organisation or one of its departments): `[{user_id, email, things}]`, by email."""
    m = await service._admin(db, admin)
    members = select(OrgMember.user_id).where(OrgMember.org_id == m.org_id)
    owners = await db.scalars(
        select(Share.owner_id)
        .distinct()
        .where(
            Share.kind.in_(("agent", "skill")),
            Share.owner_id.not_in(members),
            _in_org(m.org_id, people=False),
        )
    )
    out = []
    for owner_id in owners.all():
        agent_ids, skill_ids = await _shared_ids(db, m.org_id, owner_id)
        person = await db.get(User, owner_id)
        if (agent_ids or skill_ids) and person is not None:
            out.append(
                {"user_id": owner_id, "email": person.email, "things": len(agent_ids | skill_ids)}
            )
    return sorted(out, key=lambda r: r["email"])


async def _lock_people(db: AsyncSession, *user_ids: str) -> None:
    for uid in sorted(set(user_ids)):
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(_GIVER_LOCK + uid))))


async def hand_over(
    db: AsyncSession,
    admin: User,
    giver_id: str,
    receiver_id: str,
    project_ids: list[str],
    skill_ids: list[str],
    deploying: frozenset[str] = frozenset(),
) -> Result:
    """Hand the chosen things (and the chosen leads' teams) from the giver to the receiver.
    `deploying`: projects with a deploy in flight, refused (409) so a deploy finishing later
    can't issue the giver a token. Returns what moved."""
    m = await service._admin(db, admin)  # locks the organisation row
    await _lock_people(db, giver_id, receiver_id)
    agent_ids, shared_skills = await _shared_ids(db, m.org_id, giver_id)
    if not agent_ids and not shared_skills:
        raise OrgError(404, NOTHING_SHARED)
    receiver = await db.get(User, receiver_id)
    if receiver is None:
        raise OrgError(404, NOT_FOUND)
    if receiver_id == giver_id:
        raise OrgError(400, NOT_THEMSELVES)
    if receiver.disabled_at is not None or not await _is_member(db, m.org_id, receiver_id):
        raise OrgError(400, not_a_member(receiver.email))
    if not project_ids and not skill_ids:
        raise OrgError(400, NOTHING_CHOSEN)
    if not set(project_ids) <= agent_ids or not set(skill_ids) <= shared_skills:
        raise OrgError(404, NOT_FOUND)

    moved: list[str] = []
    for pid in dict.fromkeys(project_ids):
        for p in [pid, *await _team(db, giver_id, pid)]:
            if p not in moved:
                moved.append(p)
    if set(moved) & deploying:
        raise OrgError(409, DEPLOYING)
    locked = await _lock_projects(db, moved)
    if len(locked) != len(moved) or any(p.owner_id != giver_id for p in locked):
        raise OrgError(404, NOT_FOUND)  # changed since it was listed
    # Under the row lock a builder turn, an improver run or a team build takes to start: each
    # read here sees every start committed before the lock, and later ones wait for this.
    if (busy := await _busy(db, moved)) is not None:
        raise OrgError(409, being_changed(busy))
    giver = await db.get(User, giver_id)
    assert giver is not None  # they own the things above

    skills = list(dict.fromkeys(skill_ids))
    renamed = await _move_skills(db, giver, receiver, skills)
    if moved:
        await _move_agents(db, giver_id, receiver_id, moved, renamed)
    await _move_shares(db, m.org_id, receiver_id, moved, skills)
    await db.flush()
    # The giver's jobs on agents they no longer reach stop (a member keeps reaching what is
    # shared with the organisation, as anyone does).
    await service._stop_out_of_reach(db, [giver_id])
    return Result(receiver.email, moved, skills)


async def _lock_projects(db: AsyncSession, ids: list[str]) -> list[Project]:
    """The projects, row-locked in id order (as two handovers can't deadlock)."""
    rows = await db.scalars(
        select(Project)
        .where(Project.id.in_(ids))
        .order_by(Project.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return list(rows.all())


async def _busy(db: AsyncSession, ids: list[str]) -> str | None:
    """The title of a project with work in flight that writes its rows as the owner it
    started under: a build, a builder turn, an improver run or a team build. None if none.
    Called under the projects' row lock; the in-process build check is best-effort."""
    from zerolag.generate.build import build_running

    busy = {p for p in ids if build_running(p)}
    for col, table, active in (
        (BuilderTurn.project_id, BuilderTurn, BuilderTurn.status.in_(("queued", "running"))),
        (Improvement.project_id, Improvement, Improvement.status == "running"),
        (TeamBuild.lead_project_id, TeamBuild, TeamBuild.status == "building"),
    ):
        busy |= set(await db.scalars(select(col).where(col.in_(ids), active)))
    if not busy:
        return None
    return await db.scalar(
        select(Project.title).where(Project.id.in_(busy)).order_by(Project.title).limit(1)
    )


async def catch_up_shares(
    sessionmaker: Any,
    giver_id: str,
    receiver_id: str,
    project_ids: list[str],
    skill_ids: list[str],
) -> None:
    """After the handover committed, in a short transaction of its own: a share of a moved
    thing the giver made meanwhile (`shares.share` reads the thing without a lock) becomes the
    receiver's too; one with the receiver by name goes."""
    things = []
    if project_ids:
        things.append(and_(Share.kind == "agent", Share.thing_id.in_(project_ids)))
    if skill_ids:
        things.append(and_(Share.kind == "skill", Share.thing_id.in_(skill_ids)))
    if not things:
        return
    late = and_(or_(*things), Share.owner_id == giver_id)
    async with sessionmaker() as db:
        await db.execute(
            delete(Share).where(
                late, Share.audience_kind == "person", Share.audience_id == receiver_id
            )
        )
        await db.execute(
            update(Share).where(late).values(owner_id=receiver_id, created_by=receiver_id)
        )
        await db.commit()


def _renamed(name: str, giver_email: str, taken: set[str]) -> str:
    """A valid skill name for a moved skill that clashes with one of the receiver's:
    `<name>-from-<giver>`, numbered when that is taken too."""
    who = re.sub(r"[^a-z0-9]+", "-", giver_email.split("@")[0].lower()).strip("-") or "colleague"
    base = f"{name}-from-{who}"[:MAX_NAME].rstrip("-")
    candidate, n = base, 2
    while candidate in taken:
        suffix = f"-{n}"
        candidate = base[: MAX_NAME - len(suffix)].rstrip("-") + suffix
        n += 1
    return candidate


async def _move_skills(
    db: AsyncSession, giver: User, receiver: User, skill_ids: list[str]
) -> dict[str, str]:
    """Move the skills; returns {old name: new name} for every one moved."""
    if not skill_ids:
        return {}
    taken = set(await db.scalars(select(Skill.name).where(Skill.owner_id == receiver.id)))
    rows = (
        await db.scalars(
            select(Skill)
            .where(Skill.id.in_(skill_ids), Skill.owner_id == giver.id)
            .order_by(Skill.name)
            .with_for_update()
        )
    ).all()
    if len(rows) != len(skill_ids):
        raise OrgError(404, NOT_FOUND)
    out: dict[str, str] = {}
    for skill in rows:
        original = skill.name
        name = original if original not in taken else _renamed(original, giver.email, taken)
        taken.add(name)
        skill.previous_owner_id = giver.id
        skill.previous_name = original
        skill.owner_id = receiver.id
        skill.name = name
        out[original] = name
    await db.flush()
    return out


async def _move_agents(
    db: AsyncSession, giver_id: str, receiver_id: str, ids: list[str], renamed: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    for table in (
        PrdVersion,
        BuilderTurn,
        Build,
        AgentVersion,
        AgentChange,
        SavedCase,
        CaseRun,
        AgentRuntime,
        Employee,
        AgentAutonomy,
        DeployEvent,
        ReleaseWatch,
        Notice,
        Improvement,
        FeedbackItem,
    ):
        await db.execute(
            update(table)
            .where(table.project_id.in_(ids), table.owner_id == giver_id)
            .values(owner_id=receiver_id)
            .execution_options(synchronize_session=False)
        )
    await db.execute(
        update(TeamBuild)
        .where(TeamBuild.lead_project_id.in_(ids), TeamBuild.owner_id == giver_id)
        .values(owner_id=receiver_id)
    )
    await db.execute(
        update(Project)
        .where(Project.id.in_(ids))
        .values(owner_id=receiver_id)
        .execution_options(synchronize_session="fetch")
    )
    # A member moved without its lead is no longer drafted into that lead's team.
    await db.execute(
        update(Project)
        .where(
            Project.id.in_(ids),
            Project.team_lead_id.is_not(None),
            Project.team_lead_id.not_in(ids),
        )
        .values(team_lead_id=None, team_key=None)
    )
    # Can ask links between moved agents move; links to agents that stay are removed.
    lead_in, member_in = CanAsk.employee_project_id.in_(ids), CanAsk.member_project_id.in_(ids)
    await db.execute(
        delete(CanAsk).where(or_(and_(lead_in, not_(member_in)), and_(member_in, not_(lead_in))))
    )
    await db.execute(update(CanAsk).where(lead_in, member_in).values(owner_id=receiver_id))

    # The deployed agent's own tokens: its traffic bills the receiver; key and address stay.
    runtime_ids = select(AgentRuntime.id).where(AgentRuntime.project_id.in_(ids))
    await db.execute(
        update(ModelToken)
        .where(
            ModelToken.purpose == "agent",
            ModelToken.agent_id.in_(runtime_ids),
            ModelToken.owner_id == giver_id,
        )
        .values(owner_id=receiver_id)
    )
    # The agent's own knowledge base. Its graph rows keep the old account (graph mode is off
    # by default), so its documents keep working in text search.
    await db.execute(
        update(KnowledgeBase)
        .where(
            KnowledgeBase.level == "agent",
            KnowledgeBase.agent_id.in_(ids),
            KnowledgeBase.account_id == giver_id,
        )
        .values(account_id=receiver_id)
    )

    employees = (
        await db.scalars(
            select(Employee)
            .where(Employee.project_id.in_(ids))
            .execution_options(populate_existing=True)
        )
    ).all()
    for employee in employees:
        employee.chat_thread_id = await _receivers_chat(db, employee, receiver_id)
    employee_ids = [e.id for e in employees]
    if employee_ids:
        routine_ids = select(EmployeeRoutine.id).where(
            EmployeeRoutine.employee_id.in_(employee_ids)
        )
        # Routines are off for the receiver until they turn them on; a new-mail cursor was
        # the giver's mailbox.
        await db.execute(
            update(EmployeeRoutine)
            .where(EmployeeRoutine.employee_id.in_(employee_ids))
            .values(enabled=False, cursor_json=None, next_run_at=None)
        )
        await db.execute(
            delete(EmployeeRoutinePerson).where(
                EmployeeRoutinePerson.routine_id.in_(routine_ids),
                EmployeeRoutinePerson.owner_id.in_((giver_id, receiver_id)),
            )
        )
        # Outside addresses are the owner's alone: the giver's keys end.
        await db.execute(
            update(EmployeeKey)
            .where(
                EmployeeKey.employee_id.in_(employee_ids),
                EmployeeKey.owner_id == giver_id,
                EmployeeKey.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )

    # The giver's personal tokens stop naming the moved agents.
    tokens = (
        await db.scalars(select(PersonalToken).where(PersonalToken.owner_id == giver_id))
    ).all()
    for t in tokens:
        kept = [p for p in t.project_ids or [] if p not in ids]
        if kept != list(t.project_ids or []):
            t.project_ids = kept
    # The receiver owns it now: no longer its collaborator. Unused invite links end.
    await db.execute(
        delete(ProjectCollaborator).where(
            ProjectCollaborator.project_id.in_(ids), ProjectCollaborator.user_id == receiver_id
        )
    )
    await db.execute(
        update(ProjectInviteLink)
        .where(
            ProjectInviteLink.project_id.in_(ids),
            ProjectInviteLink.used_at.is_(None),
            ProjectInviteLink.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await _repin(db, giver_id, receiver_id, ids, renamed)


async def _receivers_chat(db: AsyncSession, employee: Employee, receiver_id: str) -> str:
    """The receiver's chat thread as the owner: their own live chat with it (they used it
    through a share), else a fresh one with the same name. Never the giver's thread."""
    title = ""
    if employee.chat_thread_id:
        title = (
            await db.scalar(
                select(AssistantThread.title).where(AssistantThread.id == employee.chat_thread_id)
            )
            or ""
        )
    mine = await db.scalar(
        select(AssistantThread.id)
        .where(
            AssistantThread.agent_id == employee.project_id,
            AssistantThread.owner_id == receiver_id,
            AssistantThread.routine_id.is_(None),
            AssistantThread.outside.is_(False),
            AssistantThread.handoff.is_(False),
            AssistantThread.helper_user_id.is_(None),
            AssistantThread.archived_at.is_(None),
        )
        .order_by(AssistantThread.created_at.desc(), AssistantThread.id)
        .limit(1)
    )
    if mine is not None:
        if title:
            await db.execute(
                update(AssistantThread).where(AssistantThread.id == mine).values(title=title)
            )
        return mine
    thread = AssistantThread(owner_id=receiver_id, title=title, agent_id=employee.project_id)
    db.add(thread)
    await db.flush()
    return thread.id


async def _repin(
    db: AsyncSession, giver_id: str, receiver_id: str, ids: list[str], renamed: dict[str, str]
) -> None:
    """The moved agents' plans keep pinning the same skills: a pin of the giver's own skill
    names it by its new name when it moved too, else by the giver (`ownerId`); a pin of the
    receiver's skill becomes a pin of their own."""
    kept = set(await db.scalars(select(Skill.name).where(Skill.owner_id == giver_id)))
    # Skills of theirs handed over before (to this receiver or someone else).
    earlier = {
        s.previous_name: s
        for s in await db.scalars(
            select(Skill)
            .where(Skill.previous_owner_id == giver_id)
            .order_by(Skill.updated_at, Skill.id)
        )
    }
    versions = (await db.scalars(select(PrdVersion).where(PrdVersion.project_id.in_(ids)))).all()
    for v in versions:
        data = v.data if isinstance(v.data, dict) else None
        refs = data.get("skills") if data else None
        if not isinstance(refs, list):
            continue
        out, changed = [], False
        for ref in refs:
            new = ref
            if isinstance(ref, dict) and isinstance(ref.get("name"), str):
                owner, name = pin_owner(ref), ref["name"]
                if owner is None and name in renamed:
                    new = {**ref, "name": renamed[name]}
                elif owner is None and name in kept:
                    new = {**ref, "ownerId": giver_id}
                elif owner is None and name in earlier:
                    before = earlier[name]
                    new = (
                        {**ref, "name": before.name}
                        if before.owner_id == receiver_id
                        else {**ref, "ownerId": giver_id}  # found by `library.find`'s fallback
                    )
                elif owner == receiver_id:
                    new = {k: x for k, x in ref.items() if k != "ownerId"}
            changed = changed or new != ref
            out.append(new)
        if changed:
            v.data = {**data, "skills": out}


async def _move_shares(
    db: AsyncSession, org_id: str, receiver_id: str, project_ids: list[str], skill_ids: list[str]
) -> None:
    """The moved things' shares become the receiver's. A share with the receiver by name goes
    (they own it now), as does one whose audience isn't in this organisation (it reached
    nobody: a share reaches only the owner's own organisation)."""
    things = []
    if project_ids:
        things.append(and_(Share.kind == "agent", Share.thing_id.in_(project_ids)))
    if skill_ids:
        things.append(and_(Share.kind == "skill", Share.thing_id.in_(skill_ids)))
    if not things:
        return
    moved = or_(*things)
    await db.execute(
        delete(Share).where(
            moved,
            or_(
                and_(Share.audience_kind == "person", Share.audience_id == receiver_id),
                not_(_in_org(org_id, people=True)),
            ),
        )
    )
    await db.execute(
        update(Share).where(moved).values(owner_id=receiver_id, created_by=receiver_id)
    )
