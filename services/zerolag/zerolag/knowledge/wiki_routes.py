"""Collections at three levels in the knowledge API: the one access check every collection
route makes (`wiki`), the list of collections a person sees (`listing`), and the routes for a
collection's editors and for sharing a personal one.

Who may do what is decided in `orgs.access` (`wiki_access`); this module turns its answer into
a 404 (`That collection doesn't exist.`: no access, or an admin outside the department asking
for documents) or a 403 with a plain sentence (readable, but not at the level asked).

- `GET|PUT /api/knowledge/bases/{kb_id}/editors`, `DELETE …/editors/{user_id}`: `manage`
  (a personal collection's owner; a group collection's editor still in the group, or an admin
  of its organisation). An editor must be in the group (group collection) or in the owner's
  organisation (personal collection); at most 10; a group collection keeps at least one.
  Only editors still in the group (or organisation) count toward either rule.
- `GET|PUT /api/knowledge/bases/{kb_id}/shares`, `DELETE …/shares/{share_id}`: a personal
  collection's owner shares it for use with their organisation or one department (one at a
  time), through `orgs.shares`. A group collection isn't shared this way (not found).

Writes are committed before the response is sent."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.accounts.service import normalize_email
from zerolag.http import require_json
from zerolag.knowledge.models import KbEditor, KbGroup, KbSetting
from zerolag.knowledge.plan import name_key
from zerolag.orgs import shares
from zerolag.orgs.access import WikiLevel, readable_kb_ids, same_organisation, wiki_access
from zerolag.orgs.models import Department, DepartmentMember, Organisation, OrgMember, Share
from zerolag.orgs.service import OrgError
from zerolag.orgs.share_routes import AudienceIn, audience_view, set_audience
from zerolag_knowledge.models import Document, KnowledgeBase

router = APIRouter(prefix="/api/knowledge")
Person = Annotated[User, Depends(current_user)]
Json = Depends(require_json)

GONE = "That collection doesn't exist."
EDITORS_ONLY = "Only this collection's editors can change it."
DELETE_ONLY = "Only its editors or an admin can delete this collection."
OWNER_SHARES = "Only its owner can share this collection."
USE_ONLY = "A collection can be shared for use only."
NOT_IN_GROUP = "{email} isn't in {group}."
MAX_EDITORS = 10
TOO_MANY_EDITORS = "A collection can have at most 10 editors."
LAST_EDITOR = "A collection needs at least one editor."
NOT_AN_EDITOR = "That person isn't one of this collection's editors."

Need = Literal["read", "edit", "manage"]
Group = Literal["personal", "company", "department"]


def gone() -> HTTPException:
    return HTTPException(status_code=404, detail=GONE)


async def wiki(
    db: AsyncSession, user: User, kb_id: str, need: Need, refuse: str = EDITORS_ONLY
) -> tuple[KnowledgeBase, WikiLevel]:
    """The collection, when the person may do what `need` covers: `read` (list documents,
    search, connect), `edit` (upload, delete documents, rename, settings) or `manage`
    (editors, sharing, deleting). Not readable is a 404, except `manage` by an admin outside
    the department (they name editors and delete without seeing documents); readable but
    below the level asked is a 403 with `refuse`."""
    kb = await db.scalar(
        select(KnowledgeBase).where(KnowledgeBase.id == kb_id, KnowledgeBase.level == "company")
    )
    if kb is None:
        raise gone()
    level, readable = await wiki_access(db, user, kb)
    if level is None:
        raise gone()
    if need == "manage":
        if level != "manage":
            raise HTTPException(status_code=403, detail=refuse)
        return kb, level
    if not readable:
        raise gone()
    if need == "edit" and level == "use":
        raise HTTPException(status_code=403, detail=refuse)
    return kb, level


async def groups_of(db: AsyncSession, kb_ids: list[str]) -> dict[str, tuple[Group, dict | None]]:
    """Each collection's level and, for a department's, `{id, name}`. Missing ids are
    personal."""
    out: dict[str, tuple[Group, dict | None]] = {i: ("personal", None) for i in kb_ids}
    if not kb_ids:
        return out
    rows = await db.execute(
        select(KbGroup.kb_id, KbGroup.department_id, Department.name)
        .outerjoin(Department, Department.id == KbGroup.department_id)
        .where(KbGroup.kb_id.in_(kb_ids))
    )
    for kb_id, dep_id, dep_name in rows.all():
        if dep_id is None:
            out[kb_id] = ("company", None)
        else:
            out[kb_id] = ("department", {"id": dep_id, "name": dep_name or ""})
    return out


async def listing(db: AsyncSession, user: User, only: list[str] | None = None) -> list[dict]:
    """The collections the person sees, in section order (their own, the company's, each
    department's by name, then ones shared with them; by name within each): every one they
    may read, plus, for an admin, their organisation's department collections they aren't in
    (`can_read` false: name, department and count only). Set queries, never one check per
    collection."""
    readable = set(await db.scalars(readable_kb_ids(user.id)))
    me = await db.scalar(select(OrgMember).where(OrgMember.user_id == user.id))
    is_admin = me is not None and me.role == "admin"
    unread: set[str] = set()
    if is_admin:
        unread = set(
            await db.scalars(
                select(KbGroup.kb_id).where(
                    KbGroup.org_id == me.org_id, KbGroup.kb_id.not_in(readable_kb_ids(user.id))
                )
            )
        )
    ids = readable | unread
    if only is not None:
        ids &= set(only)
    if not ids:
        return []
    kbs = list(
        await db.scalars(
            select(KnowledgeBase).where(KnowledgeBase.id.in_(ids), KnowledgeBase.level == "company")
        )
    )
    kb_ids = [k.id for k in kbs]
    groups = await groups_of(db, kb_ids)
    edits = set(
        await db.scalars(
            select(KbEditor.kb_id).where(KbEditor.user_id == user.id, KbEditor.kb_id.in_(kb_ids))
        )
    )
    others = {k.account_id for k in kbs if groups[k.id][0] == "personal"} - {user.id}
    emails = (
        dict((await db.execute(select(User.id, User.email).where(User.id.in_(others)))).all())
        if others
        else {}
    )
    counts = dict(
        (
            await db.execute(
                select(Document.kb_id, func.count())
                .where(Document.kb_id.in_(kb_ids), Document.superseded_by.is_(None))
                .group_by(Document.kb_id)
            )
        ).all()
    )
    graph = set(
        await db.scalars(
            select(KbSetting.kb_id).where(
                KbSetting.kb_id.in_(kb_ids), KbSetting.graph_enabled.is_(True)
            )
        )
    )
    rows = []
    for kb in kbs:
        group, department = groups[kb.id]
        if group == "personal":
            own = kb.account_id == user.id
            access = "manage" if own else "edit" if kb.id in edits else "use"
            rank = 0 if own else 3
        else:
            # Readable group ones are in the person's organisation, so an admin manages them.
            access = "manage" if kb.id in edits or is_admin else "use"
            rank = 1 if group == "company" else 2
        entry = {
            "id": kb.id,
            "name": kb.name,
            "level": kb.level,
            "graph_enabled": kb.id in graph,
            "document_count": counts.get(kb.id, 0),
            "group": group,
            "department": department,
            "access": access,
            "can_read": kb.id not in unread,
            "owner_email": emails.get(kb.account_id) if group == "personal" else None,
        }
        dep_key = name_key(department["name"]) if department else ""
        rows.append(((rank, dep_key, name_key(kb.name), kb.id), entry))
    rows.sort(key=lambda r: r[0])
    return [entry for _, entry in rows]


# --- editors ------------------------------------------------------------------------------------


class EditorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=1, max_length=320)


async def _editors(db: AsyncSession, kb: KnowledgeBase) -> dict:
    """The editors who count (`_live_editors`): a row of someone who left isn't listed."""
    live = await _live_editors(db, kb)
    rows = await db.execute(
        select(KbEditor.user_id, User.email)
        .outerjoin(User, User.id == KbEditor.user_id)
        .where(KbEditor.kb_id == kb.id, KbEditor.user_id.in_(live))
        .order_by(KbEditor.created_at, KbEditor.user_id)
    )
    return {"editors": [{"user_id": uid, "email": email} for uid, email in rows.all()]}


async def _lock(db: AsyncSession, kb: KnowledgeBase) -> None:
    """One writer at a time per collection, so two adds can't both pass the cap."""
    await db.execute(select(KnowledgeBase.id).where(KnowledgeBase.id == kb.id).with_for_update())


async def _in_group(db: AsyncSession, kb: KnowledgeBase, person: User | None) -> tuple[bool, str]:
    """Whether the person (None: no such account) may be named an editor, and the group's
    name for the refusal: the department's, or the organisation's (for a personal
    collection, its owner's)."""
    group = await db.get(KbGroup, kb.id)
    if group is None:
        org_id = await db.scalar(select(OrgMember.org_id).where(OrgMember.user_id == kb.account_id))
        name = await db.scalar(select(Organisation.name).where(Organisation.id == org_id))
        ok = person is not None and await same_organisation(db, kb.account_id, person.id)
        return ok, name or ""
    if group.department_id is None:
        name = await db.scalar(select(Organisation.name).where(Organisation.id == group.org_id))
        found = select(OrgMember.user_id).where(OrgMember.org_id == group.org_id)
    else:
        name = await db.scalar(select(Department.name).where(Department.id == group.department_id))
        found = (
            select(DepartmentMember.user_id)
            .join(OrgMember, OrgMember.user_id == DepartmentMember.user_id)
            .where(
                DepartmentMember.department_id == group.department_id,
                OrgMember.org_id == group.org_id,
            )
        )
    ok = person is not None and (
        await db.scalar(found.where(OrgMember.user_id == person.id)) is not None
    )
    return ok, name or ""


async def _live_editors(db: AsyncSession, kb: KnowledgeBase) -> set[str]:
    """The editors who count: still in the group (group collection) or in the owner's
    organisation (personal collection). A row of someone who left counts for nothing."""
    group = await db.get(KbGroup, kb.id)
    if group is None:
        org_id = await db.scalar(select(OrgMember.org_id).where(OrgMember.user_id == kb.account_id))
        stmt = (
            select(KbEditor.user_id)
            .join(OrgMember, OrgMember.user_id == KbEditor.user_id)
            .where(KbEditor.kb_id == kb.id, OrgMember.org_id == org_id)
        )
    else:
        stmt = (
            select(KbEditor.user_id)
            .join(OrgMember, OrgMember.user_id == KbEditor.user_id)
            .where(KbEditor.kb_id == kb.id, OrgMember.org_id == group.org_id)
        )
        if group.department_id is not None:
            stmt = stmt.join(
                DepartmentMember,
                (DepartmentMember.user_id == KbEditor.user_id)
                & (DepartmentMember.department_id == group.department_id),
            )
    return set(await db.scalars(stmt))


@router.get("/bases/{kb_id}/editors")
async def get_editors(kb_id: str, db: Db, user: Person) -> dict:
    kb, _ = await wiki(db, user, kb_id, "manage")
    return await _editors(db, kb)


@router.put("/bases/{kb_id}/editors", dependencies=[Json])
async def add_editor(kb_id: str, body: EditorIn, db: Db, user: Person) -> dict:
    """Name a colleague (by email) an editor. Anyone not in the group, or with no account,
    gets the same sentence. Naming someone again, or a personal collection's owner, changes
    nothing."""
    kb, _ = await wiki(db, user, kb_id, "manage")
    await _lock(db, kb)
    email = normalize_email(body.email)
    person = await db.scalar(select(User).where(User.email == email, User.disabled_at.is_(None)))
    if person is not None and person.id == kb.account_id and await db.get(KbGroup, kb.id) is None:
        return await _editors(db, kb)  # a personal collection's owner manages it already
    ok, group_name = await _in_group(db, kb, person)
    if person is None or not ok:
        raise HTTPException(
            status_code=400, detail=NOT_IN_GROUP.format(email=email, group=group_name)
        )
    if await db.get(KbEditor, (kb.id, person.id)) is None:
        if len(await _live_editors(db, kb)) >= MAX_EDITORS:
            raise HTTPException(status_code=400, detail=TOO_MANY_EDITORS)
        db.add(KbEditor(kb_id=kb.id, user_id=person.id, added_by=user.id))
        await db.flush()
    out = await _editors(db, kb)
    await db.commit()
    return out


@router.delete("/bases/{kb_id}/editors/{user_id}", status_code=204, dependencies=[Json])
async def remove_editor(kb_id: str, user_id: str, db: Db, user: Person) -> Response:
    kb, _ = await wiki(db, user, kb_id, "manage")
    await _lock(db, kb)
    row = await db.get(KbEditor, (kb.id, user_id))
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_AN_EDITOR)
    if await db.get(KbGroup, kb.id) is not None:
        live = await _live_editors(db, kb)
        if user_id in live and len(live) <= 1:  # a row of someone who left can always go
            raise HTTPException(status_code=400, detail=LAST_EDITOR)
    await db.delete(row)
    await db.commit()
    return Response(status_code=204)


# --- sharing a personal collection ---------------------------------------------------------------


async def _personal_owned(db: AsyncSession, user: User, kb_id: str) -> KnowledgeBase:
    """A personal collection the person owns. A group one, or one they can't read: not found.
    One they read or edit but don't own: 403."""
    kb, level = await wiki(db, user, kb_id, "read")
    if await db.get(KbGroup, kb.id) is not None:
        raise gone()
    if level != "manage":
        raise HTTPException(status_code=403, detail=OWNER_SHARES)
    return kb


def _refuse(e: OrgError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.detail)


@router.get("/bases/{kb_id}/shares")
async def get_shares(kb_id: str, db: Db, user: Person) -> dict:
    kb = await _personal_owned(db, user, kb_id)
    try:
        return await audience_view(db, user, "wiki", kb.id)
    except OrgError as e:
        raise _refuse(e) from None


@router.put("/bases/{kb_id}/shares", dependencies=[Json])
async def set_shares(kb_id: str, body: AudienceIn, db: Db, user: Person) -> dict:
    """Share it for use with the organisation or one department, replacing an earlier one;
    `only_me` withdraws it. Its readers search it at once, and lose it at once."""
    kb = await _personal_owned(db, user, kb_id)
    if body.level != "use":
        raise HTTPException(status_code=400, detail=USE_ONLY)
    await _lock(db, kb)
    try:
        await set_audience(db, user, "wiki", kb.id, body)
        out = await audience_view(db, user, "wiki", kb.id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return out


@router.delete("/bases/{kb_id}/shares/{share_id}", status_code=204, dependencies=[Json])
async def delete_share(kb_id: str, share_id: str, db: Db, user: Person) -> Response:
    kb = await _personal_owned(db, user, kb_id)
    s = await db.get(Share, share_id)
    if s is None or s.kind != "wiki" or s.thing_id != kb.id:
        raise gone()
    try:
        await shares.withdraw(db, user, share_id)
    except OrgError as e:
        raise _refuse(e) from None
    await db.commit()
    return Response(status_code=204)
