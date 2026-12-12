"""/api/memory: the Memory page's list, edits and exports. Session only (a model or agent
token never reaches it), every row scoped to the signed-in owner, writes committed before
the response is sent."""

import json
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import func, select

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.identity import KIND as ASSISTANT_KIND
from zerolag.assistant.identity import SHOWN_NAME
from zerolag.assistant.models import AssistantJob
from zerolag.builder.models import Project
from zerolag.http import require_json
from zerolag.memory import store
from zerolag.memory.models import Memory, MemoryEvent, MemoryUse

NOT_FOUND = "That memory doesn't exist."
# A job with no agent is the Assistant's, which people know as Delegate.
ASSISTANT = SHOWN_NAME
USED_BY_MAX = 5

router = APIRouter(prefix="/api/memory", tags=["memory"], dependencies=[Depends(require_json)])
Owner = Annotated[User, Depends(current_user)]
Kind = Literal["preference", "person", "fact", "correction"]
KIND_HEADINGS = {
    "preference": "Preferences",
    "person": "People",
    "fact": "Facts",
    "correction": "Corrections",
}


class NewMemory(BaseModel):
    text: str
    kind: Kind


class MemoryChange(BaseModel):
    text: str | None = None
    pinned: bool | None = None


def _iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _day(dt: datetime | None) -> str | None:
    return None if dt is None else f"{dt.astimezone(UTC):%Y-%m-%d}"


async def _done(db: Db, action) -> None:
    """Run an owner action: its refusals become sentences, then commit before the response."""
    try:
        await action
    except LookupError:
        await db.rollback()
        raise HTTPException(404, NOT_FOUND) from None
    except store.Refused as exc:
        await db.rollback()
        status = 409 if exc.sentence == store.STALE else 422
        raise HTTPException(status, exc.sentence) from None
    await db.commit()


async def _agent_names(db: Db, owner_id: str, ids: set[str]) -> tuple[dict[str, str], set[str]]:
    """The shown name of each of the owner's agents, and which of them are AI employees
    (every agent but the Assistant)."""
    if not ids:
        return {}, set()
    rows = (
        await db.execute(
            select(Project.id, Project.title, Project.kind).where(
                Project.owner_id == owner_id, Project.id.in_(ids)
            )
        )
    ).all()
    names = {pid: SHOWN_NAME if kind == ASSISTANT_KIND else title for pid, title, kind in rows}
    return names, {pid for pid, _, kind in rows if kind != ASSISTANT_KIND}


async def _shape(db: Db, owner: User, rows: list[Memory]) -> list[dict[str, Any]]:
    ids = [r.id for r in rows]
    uses: dict[str, list[tuple[str | None, datetime]]] = {}
    if ids:
        found = await db.execute(
            select(MemoryUse.memory_id, AssistantJob.agent_id, MemoryUse.at)
            .join(AssistantJob, AssistantJob.id == MemoryUse.job_id, isouter=True)
            .where(MemoryUse.memory_id.in_(ids))
            .order_by(MemoryUse.at.desc())
        )
        for memory_id, agent_id, at in found.all():
            uses.setdefault(memory_id, []).append((agent_id, at))
    wanted = {r.source_agent_id for r in rows if r.source_agent_id}
    wanted |= {r.applies_to.split(":", 1)[1] for r in rows if r.applies_to.startswith("agent:")}
    wanted |= {a for lst in uses.values() for a, _ in lst if a}
    names, employees = await _agent_names(db, owner.id, wanted)
    edited: set[str] = set()
    if ids:
        edited = set(
            (
                await db.scalars(
                    select(MemoryEvent.memory_id).where(
                        MemoryEvent.owner_id == owner.id,
                        MemoryEvent.memory_id.in_(ids),
                        MemoryEvent.event == "edited",
                    )
                )
            ).all()
        )

    # The text of the facts waiting replacements would close and of the facts close suggestions
    # conflict with (owner-scoped, one query).
    replaced: dict[str, str] = {}
    wanted_old = {r.replaces_id for r in rows if r.replaces_id}
    wanted_old |= {r.related_id for r in rows if r.related_id}
    if wanted_old:
        found_old = await db.execute(
            select(Memory.id, Memory.text).where(
                Memory.owner_id == owner.id, Memory.id.in_(wanted_old)
            )
        )
        replaced = {mid: text for mid, text in found_old.all()}

    def name_of(agent_id: str | None) -> str:
        return names.get(agent_id or "", ASSISTANT)

    out = []
    for r in rows:
        used = uses.get(r.id, [])
        if r.applies_to == "always":
            label = "Everywhere"
        elif r.applies_to.startswith("agent:"):
            label = names.get(r.applies_to.split(":", 1)[1], "One agent")
        else:
            label = "One task"
        seen: list[dict[str, Any]] = []
        for agent_id, at in used:
            who = name_of(agent_id)
            if who not in {u["agent"] for u in seen}:
                seen.append({"agent": who, "at": _iso(at)})
        out.append(
            {
                "id": r.id,
                "text": r.text,
                "kind": r.kind,
                "applies_to": r.applies_to,
                "applies_label": label,
                "basis": r.basis,
                "sensitive": r.sensitive,
                "status": r.status,
                "locked": r.locked,
                # Pinned by the person on something an agent saved; written or edited
                # memories are locked too, but unpinning them does nothing.
                "pinned": r.locked and r.source_kind != "owner" and r.id not in edited,
                "source_kind": r.source_kind,
                "agent": "You"
                if r.source_kind == "owner"
                else (names.get(r.source_agent_id) if r.source_agent_id else None),
                # Set only when an AI employee saved it: its thread is that employee's
                # conversation, not a Delegate task.
                "agent_id": r.source_agent_id if r.source_agent_id in employees else None,
                "thread_id": r.source_thread_id,
                "removes_id": r.removes_id,
                "replaces_text": replaced.get(r.replaces_id) if r.replaces_id else None,
                "closes": r.closes,
                "conflicts_with": replaced.get(r.related_id) if r.related_id else None,
                "created_at": _iso(r.created_at),
                "valid_from": _iso(r.valid_from),
                "valid_to": _iso(r.valid_to),
                "last_used_at": _iso(used[0][1]) if used else None,
                "used_by": seen[:USED_BY_MAX],
            }
        )
    return out


@router.get("")
async def list_memories(
    request: Request,
    db: Db,
    owner: Owner,
    status: Annotated[Literal["active", "waiting", "closed", "rejected"] | None, Query()] = None,
    kind: Annotated[Kind | None, Query()] = None,
) -> dict[str, Any]:
    stmt = select(Memory).where(Memory.owner_id == owner.id)
    if status:
        stmt = stmt.where(Memory.status == status)
    if kind:
        stmt = stmt.where(Memory.kind == kind)
    rows = list((await db.scalars(stmt.order_by(Memory.created_at.desc(), Memory.id))).all())
    active = await db.scalar(
        select(func.count())
        .select_from(Memory)
        .where(Memory.owner_id == owner.id, Memory.status == "active")
    )
    return {
        "memories": await _shape(db, owner, rows),
        "count_active": active,
        "warn_full": active >= request.app.state.settings.memory_warn_count,
    }


@router.post("", status_code=201)
async def add_memory(request: Request, db: Db, owner: Owner, body: NewMemory) -> dict[str, str]:
    box: list[str] = []

    async def run() -> None:
        box.append(await store.add(db, request.app, owner.id, body.text, body.kind))

    await _done(db, run())
    return {"id": box[0]}


@router.get("/export")
async def export(
    db: Db, owner: Owner, format: Annotated[Literal["json", "md"], Query()] = "json"
) -> Response:
    rows = list(
        (
            await db.scalars(
                select(Memory)
                .where(Memory.owner_id == owner.id, Memory.status.in_(("active", "closed")))
                .order_by(Memory.kind, Memory.valid_from, Memory.id)
            )
        ).all()
    )
    shaped = await _shape(db, owner, rows)
    headers = {"Content-Disposition": f'attachment; filename="zerolag-memory.{format}"'}
    if format == "json":
        items = [
            {
                "text": m["text"],
                "kind": m["kind"],
                "basis": m["basis"],
                "status": m["status"],
                "valid_from": m["valid_from"],
                "valid_to": m["valid_to"],
                "agent": m["agent"],
            }
            for m in shaped
        ]
        return Response(
            json.dumps({"memories": items}, indent=2),
            media_type="application/json",
            headers=headers,
        )
    lines = ["# Zerolag memory", ""]
    for kind, heading in KIND_HEADINGS.items():
        group = [m for m in shaped if m["kind"] == kind]
        if not group:
            continue
        lines += [f"## {heading}", ""]
        for m in group:
            span = _day(_parse(m["valid_from"]))
            if m["valid_to"]:
                span += f" to {_day(_parse(m['valid_to']))}"
            source = f", from {m['agent']}" if m["agent"] else ""
            lines.append(f"- {' '.join(m['text'].split())} ({m['basis']}, {span}{source})")
        lines.append("")
    return Response("\n".join(lines), media_type="text/markdown; charset=utf-8", headers=headers)


def _parse(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


@router.patch("/{memory_id}")
async def change_memory(memory_id: str, request: Request, db: Db, owner: Owner, body: MemoryChange):
    async def run() -> None:
        owned = await db.scalar(
            select(Memory.id).where(Memory.id == memory_id, Memory.owner_id == owner.id)
        )
        if owned is None:
            raise LookupError(memory_id)
        if body.text is not None:
            await store.edit(db, request.app, owner.id, memory_id, body.text)
        if body.pinned is not None:
            await store.pin(db, owner.id, memory_id, body.pinned)

    await _done(db, run())
    return {"id": memory_id}


@router.delete("/{memory_id}")
async def delete_memory(memory_id: str, request: Request, db: Db, owner: Owner) -> dict[str, str]:
    await _done(db, store.delete(db, owner.id, memory_id, settings=request.app.state.settings))
    return {"id": memory_id}


@router.post("/{memory_id}/undo")
async def undo_memory(memory_id: str, request: Request, db: Db, owner: Owner) -> dict[str, str]:
    await _done(db, store.undo(db, owner.id, memory_id, settings=request.app.state.settings))
    return {"id": memory_id}


@router.post("/{memory_id}/approve")
async def approve_memory(memory_id: str, request: Request, db: Db, owner: Owner) -> dict[str, str]:
    await _done(db, store.approve(db, owner.id, memory_id, settings=request.app.state.settings))
    return {"id": memory_id}


@router.post("/{memory_id}/reject")
async def reject_memory(memory_id: str, request: Request, db: Db, owner: Owner) -> dict[str, str]:
    await _done(db, store.reject(db, owner.id, memory_id, settings=request.app.state.settings))
    return {"id": memory_id}


@router.delete("")
async def delete_memories(
    request: Request,
    db: Db,
    owner: Owner,
    thread_id: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
) -> dict[str, int]:
    box: list[int] = []
    settings = request.app.state.settings

    async def run() -> None:
        if thread_id is not None:
            box.append(await store.delete_thread(db, owner.id, thread_id, settings=settings))
        else:
            box.append(await store.delete_all(db, owner.id, settings=settings))

    await _done(db, run())
    return {"deleted": box[0]}
