"""Every write to memory, and the owner's actions on it. Every query filters `owner_id`.

The trust rule is decided by the caller with `decide_status` and passed in as `status`. Saves for
one owner run one at a time (a per-owner advisory lock), so two jobs saving the same fact at once
leave one row.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import FastAPI
from sqlalchemy import delete as sql_delete
from sqlalchemy import func, or_, select, text, true, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantJob, AssistantMessage, AssistantStep, AssistantThread
from zerolag.assistant.runtime import post_message, seal, unseal
from zerolag.config import Settings
from zerolag.memory import checks, history
from zerolag.memory.embed import embed_text
from zerolag.memory.models import Memory, MemoryEvent, MemoryUse
from zerolag.orgs.models import Share

MEMORY_OFF = "Memory is off, so nothing was saved."
NEVER_SAVE = "Not saved: that looks like a number or secret Zerolag never stores."
INSTRUCTION = "Not saved: memories describe the person; they can't give agents instructions."
SENSITIVE_OFF = "Not saved: sensitive topics are off in Memory settings."
FULL = "Not saved: memory is full. Delete some memories on the Memory page."
WAITING_LIMIT = "Not saved: too many memories are already waiting for approval in this job."
LOCKED = "That memory was set by the person; ask them to change it on the Memory page."
DELETED_SINCE = "Not saved: the person deleted this after the job started."
STALE = "This memory has already changed."
TOO_LONG = "Not saved: keep a memory to one short fact (300 characters at most)."
GONE = "That memory no longer exists."

Status = Literal["active", "waiting"]

_DEFAULTS = Settings.model_fields


class Refused(Exception):
    """A save or action that was refused; `.sentence` is shown to the person or the agent."""

    def __init__(self, sentence: str):
        super().__init__(sentence)
        self.sentence = sentence


@dataclass
class SaveResult:
    memory_id: str
    status: Status
    duplicate: bool
    replaced_text: str | None
    warn_full: bool


def _now() -> datetime:
    return datetime.now(UTC)


def decide_status(*, routine_thread: bool, read_outside_data: bool) -> Status:
    """Only a chat job that has read nothing from outside saves active."""
    return "waiting" if routine_thread or read_outside_data else "active"


async def _lock(db: AsyncSession, owner_id: str) -> None:
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('memory:' || :owner))"), {"owner": owner_id}
    )


def _event(
    db: AsyncSession,
    owner_id: str,
    event: str,
    *,
    actor: str,
    memory_id: str | None = None,
    text_hash: str | None = None,
    job_id: str | None = None,
    thread_id: str | None = None,
) -> None:
    db.add(
        MemoryEvent(
            owner_id=owner_id,
            memory_id=memory_id,
            event=event,
            actor=actor,
            job_id=job_id,
            thread_id=thread_id,
            text_hash=text_hash,
        )
    )


def clean(text_: str) -> str:
    """One line: runs of whitespace (newlines too) become one space."""
    return " ".join(text_.split())


def _check_text(text_: str) -> None:
    if checks.never_save(text_):
        raise Refused(NEVER_SAVE)
    if checks.instruction_like(text_):
        raise Refused(INSTRUCTION)


def _check_length(text_: str, max_chars: int) -> None:
    # Never cut: cutting can change the meaning.
    if len(text_) > max_chars:
        raise Refused(TOO_LONG)


async def _active_count(db: AsyncSession, owner_id: str) -> int:
    return await db.scalar(
        select(func.count())
        .select_from(Memory)
        .where(Memory.owner_id == owner_id, Memory.status == "active")
    )


def shareable(row: Memory, now: datetime | None = None) -> bool:
    """Whether the owner may share this fact with colleagues: an active, unexpired fact they
    stated, not sensitive, about them always (not one agent or task). `orgs.access` applies the
    same rule on every read of a share."""
    now = now or _now()
    return (
        row.status == "active"
        and row.removes_id is None
        and row.basis == "stated"
        and not row.sensitive
        and row.applies_to == "always"
        and (row.expires_at is None or row.expires_at > now)
    )


async def unshare(db: AsyncSession, owner_id: str, memory_id: str, *, actor: str) -> bool:
    """Withdraw every share of the owner's fact (an `unshared` event when there was one)."""
    gone = await db.execute(
        sql_delete(Share)
        .where(Share.kind == "memory", Share.thing_id == memory_id, Share.owner_id == owner_id)
        .returning(Share.id)
    )
    if not gone.all():
        return False
    _event(db, owner_id, "unshared", actor=actor, memory_id=memory_id)
    return True


async def unshare_if_unfit(db: AsyncSession, row: Memory, *, actor: str) -> None:
    """A fact that can no longer be shared (closed, made sensitive, ...) stops being shared."""
    if not shareable(row):
        await unshare(db, row.owner_id, row.id, actor=actor)


async def _unshare_all(db: AsyncSession, owner_id: str, *, actor: str) -> None:
    gone = await db.execute(
        sql_delete(Share)
        .where(Share.kind == "memory", Share.owner_id == owner_id)
        .returning(Share.thing_id)
    )
    for memory_id in dict.fromkeys(gone.scalars().all()):
        _event(db, owner_id, "unshared", actor=actor, memory_id=memory_id)


async def _owned(db: AsyncSession, owner_id: str, memory_id: str) -> Memory:
    row = await db.scalar(
        select(Memory).where(Memory.id == memory_id, Memory.owner_id == owner_id).with_for_update()
    )
    if row is None:
        raise LookupError(memory_id)
    return row


def _owner_messages(owner_id: str):
    """The owner's `memory` chat messages."""
    threads = select(AssistantThread.id).where(AssistantThread.owner_id == owner_id)
    return select(AssistantMessage).where(
        AssistantMessage.kind == "memory",
        AssistantMessage.thread_id.in_(threads),
        AssistantMessage.memory_id.is_not(None),
    )


async def _redact(
    db: AsyncSession, owner_id: str, ids: list[str], settings: Settings | None
) -> None:
    """Erasure reaches chat (spec §3, ruling R7): the owner's `memory` messages about these
    memories become a bare "deleted" notice, and messages about facts that replaced them lose
    the old text ("was"). Runs before the rows go, in the caller's transaction."""
    if not ids:
        return
    msgs = list(
        await db.scalars(_owner_messages(owner_id).where(AssistantMessage.memory_id.in_(ids)))
    )
    successors = select(Memory.id).where(Memory.owner_id == owner_id, Memory.replaces_id.in_(ids))
    later = list(
        await db.scalars(
            _owner_messages(owner_id).where(
                AssistantMessage.memory_id.in_(successors), AssistantMessage.memory_id.not_in(ids)
            )
        )
    )
    if not msgs and not later:
        return
    if settings is None:
        raise RuntimeError("Redacting memory messages needs the app's settings.")
    for msg in msgs:
        msg.body_json = seal({"action": "deleted"}, settings)
        msg.memory_id = None
    for msg in later:
        body = unseal(msg.body_json, settings) or {}
        if body.get("was") is not None:
            msg.body_json = seal({**body, "was": None}, settings)
    await db.flush()


async def _purge(db: AsyncSession, row: Memory, settings: Settings | None = None) -> None:
    """Remove a row and its uses (waiting removals of it go by cascade), and redact the chat
    messages about them."""
    removals = list(
        await db.scalars(
            select(Memory.id).where(Memory.owner_id == row.owner_id, Memory.removes_id == row.id)
        )
    )
    await _redact(db, row.owner_id, [row.id, *removals], settings)
    await unshare(db, row.owner_id, row.id, actor="system")
    await db.execute(sql_delete(MemoryUse).where(MemoryUse.memory_id == row.id))
    await db.execute(
        sql_delete(Memory).where(
            Memory.owner_id == row.owner_id, or_(Memory.id == row.id, Memory.removes_id == row.id)
        )
    )


async def _duplicate(
    db: AsyncSession,
    owner_id: str,
    hash_: str,
    vector: list[float],
    applies_to: str,
    cosine: float,
    exclude_id: str | None,
) -> Memory | None:
    """An existing fact this one repeats. The fact being replaced never counts (ruling R4): a
    correction is close to what it corrects."""
    not_target = Memory.id != exclude_id if exclude_id is not None else true()
    same = await db.scalar(
        select(Memory)
        .where(
            Memory.owner_id == owner_id,
            Memory.text_hash == hash_,
            Memory.status.in_(("active", "waiting")),
            Memory.removes_id.is_(None),
            not_target,
        )
        .order_by(Memory.created_at)
        .limit(1)
    )
    if same is not None:
        return same
    distance = Memory.embedding.cosine_distance(vector)
    return await db.scalar(
        select(Memory)
        .where(
            Memory.owner_id == owner_id,
            Memory.status == "active",
            Memory.applies_to == applies_to,
            Memory.removes_id.is_(None),
            Memory.embedding.is_not(None),
            not_target,
            distance <= 1 - cosine,
        )
        .order_by(distance)
        .limit(1)
    )


async def _waiting_in_job(db: AsyncSession, owner_id: str, job_id: str) -> int:
    """Waiting saves and waiting removals from one job."""
    return await db.scalar(
        select(func.count())
        .select_from(Memory)
        .where(
            Memory.owner_id == owner_id,
            Memory.status == "waiting",
            Memory.source_job_id == job_id,
        )
    )


async def _deleted_since(
    db: AsyncSession, owner_id: str, hash_: str, thread_id: str | None, since: datetime
) -> bool:
    found = await db.scalar(
        select(MemoryEvent.id)
        .where(
            MemoryEvent.owner_id == owner_id,
            MemoryEvent.at > since,
            or_(
                (MemoryEvent.event == "deleted") & (MemoryEvent.text_hash == hash_),
                MemoryEvent.event.in_(("deleted_all", "memory_off")),
                (MemoryEvent.event == "deleted_thread")
                & (MemoryEvent.thread_id == thread_id)
                & (MemoryEvent.thread_id.is_not(None)),
            ),
        )
        .limit(1)
    )
    return found is not None


async def _close(db: AsyncSession, row: Memory, *, actor: str, job_id=None, thread_id=None) -> None:
    """Close a fact (kept as history); it stops being shared."""
    row.status = "closed"
    row.valid_to = _now()
    await unshare(db, row.owner_id, row.id, actor=actor)
    _event(
        db,
        row.owner_id,
        "closed",
        actor=actor,
        memory_id=row.id,
        text_hash=row.text_hash,
        job_id=job_id,
        thread_id=thread_id,
    )


async def save(
    db: AsyncSession,
    app: FastAPI,
    *,
    owner_id: str,
    text: str,
    kind: str,
    applies_to: str,
    basis: str,
    sensitive: bool,
    expires_at: datetime | None,
    replaces_id: str | None,
    status: Status,
    source_kind: str,
    agent_id: str | None,
    thread_id: str | None,
    job_id: str | None,
    job_started_at: datetime | None,
) -> SaveResult:
    """Save one fact for the owner, or refuse with a sentence. The caller commits."""
    settings: Settings = app.state.settings
    text = clean(text)
    await _lock(db, owner_id)
    user = await db.get(User, owner_id, populate_existing=True)
    if user is None or not user.memory_enabled:
        raise Refused(MEMORY_OFF)
    _check_text(text)
    if sensitive and not user.memory_sensitive:
        raise Refused(SENSITIVE_OFF)
    _check_length(text, settings.memory_fact_chars)

    hash_ = checks.text_hash(text)
    vector = await embed_text(app, text)
    # Duplicates first (ruling R1): re-saving a known fact returns it, even at the cap.
    dup = await _duplicate(
        db, owner_id, hash_, vector, applies_to, settings.memory_dup_cosine, replaces_id
    )
    active = await _active_count(db, owner_id)
    actor = agent_id or "system"
    if dup is not None:
        if (
            status == "active"
            and dup.status == "waiting"
            and active < settings.memory_max_count
            and await _promote(db, dup, actor=actor, job_id=job_id, thread_id=thread_id)
        ):
            active += 1
        return SaveResult(
            memory_id=dup.id,
            status=dup.status,
            duplicate=True,
            replaced_text=None,
            warn_full=active >= settings.memory_warn_count,
        )
    if active >= settings.memory_max_count:
        raise Refused(FULL)
    # Without a job (owner and API paths) there is no per-job limit.
    if (
        status == "waiting"
        and job_id is not None
        and await _waiting_in_job(db, owner_id, job_id) >= settings.memory_waiting_per_job
    ):
        raise Refused(WAITING_LIMIT)

    target: Memory | None = None
    if replaces_id is not None:
        target = await db.scalar(
            select(Memory)
            .where(Memory.id == replaces_id, Memory.owner_id == owner_id)
            .with_for_update()
        )
        if target is None or target.status != "active" or target.removes_id is not None:
            raise Refused(GONE)
        if target.locked:
            raise Refused(LOCKED)

    if job_started_at is not None and await _deleted_since(
        db, owner_id, hash_, thread_id, job_started_at
    ):
        raise Refused(DELETED_SINCE)

    row = Memory(
        owner_id=owner_id,
        text=text,
        kind=kind,
        applies_to=applies_to,
        basis=basis,
        sensitive=sensitive,
        source_kind=source_kind,
        source_agent_id=agent_id,
        source_thread_id=thread_id,
        source_job_id=job_id,
        status=status,
        expires_at=expires_at,
        replaces_id=replaces_id,
        text_hash=hash_,
        embedding=vector,
    )
    db.add(row)
    await db.flush()
    # The old text goes on the card either way; a waiting replacement leaves the old fact alone
    # until the person approves it.
    replaced_text = target.text if target is not None else None
    if target is not None and status == "active":
        await _close(db, target, actor=actor, job_id=job_id, thread_id=thread_id)
    _event(
        db,
        owner_id,
        "saved",
        actor=actor,
        memory_id=row.id,
        text_hash=hash_,
        job_id=job_id,
        thread_id=thread_id,
    )
    await db.flush()
    if status == "active":
        active += 1
    return SaveResult(
        memory_id=row.id,
        status=status,
        duplicate=False,
        replaced_text=replaced_text,
        warn_full=active >= settings.memory_warn_count,
    )


async def _promote(
    db: AsyncSession, row: Memory, *, actor: str, job_id: str | None, thread_id: str | None
) -> bool:
    """Ruling R8: the person says, in a clean chat, a fact that is waiting for approval: it
    becomes active. A waiting replacement whose target has changed or been locked since stays
    waiting for the person."""
    target = None
    if row.replaces_id is not None:
        target = await db.scalar(
            select(Memory)
            .where(Memory.id == row.replaces_id, Memory.owner_id == row.owner_id)
            .with_for_update()
        )
        if target is None or target.status != "active" or target.locked:
            return False
    now = _now()
    row.status = "active"
    row.decided_at = now
    row.valid_from = now
    if target is not None:
        await _close(db, target, actor=actor, job_id=job_id, thread_id=thread_id)
    _event(
        db,
        row.owner_id,
        "approved",
        actor=actor,
        memory_id=row.id,
        text_hash=row.text_hash,
        job_id=job_id,
        thread_id=thread_id,
    )
    await db.flush()
    return True


async def forget(
    db: AsyncSession,
    *,
    owner_id: str,
    query_ids: list[str],
    read_outside_data: bool,
    routine_thread: bool,
    agent_id: str | None,
    thread_id: str | None,
    job_id: str | None,
    waiting_limit: int = _DEFAULTS["memory_waiting_per_job"].default,
    settings: Settings | None = None,
) -> list[tuple[str, str, str]]:
    """Delete the owner's memories at once, or, after outside data or in a routine, ask the
    person with a waiting removal. Ids that aren't the owner's live memories are skipped.
    Returns (text, "deleted" or "removal_waiting", id): the deleted memory's id, or the waiting
    removal's.

    Waiting removals count toward the job's waiting limit. When the new ones would pass it, the
    whole call is refused and nothing is written. A target that already has a waiting removal
    reuses it."""
    await _lock(db, owner_id)
    trusted = decide_status(routine_thread=routine_thread, read_outside_data=read_outside_data)
    actor = agent_id or "system"
    rows: list[Memory] = []
    for memory_id in dict.fromkeys(query_ids):
        row = await db.scalar(
            select(Memory)
            .where(
                Memory.id == memory_id,
                Memory.owner_id == owner_id,
                Memory.removes_id.is_(None),
                Memory.status.in_(("active",) if trusted == "waiting" else ("active", "waiting")),
            )
            .with_for_update()
        )
        if row is not None:
            rows.append(row)

    pending: dict[str, str] = {}  # target id -> its waiting removal's id
    if trusted == "waiting" and rows:
        found = await db.execute(
            select(Memory.removes_id, Memory.id).where(
                Memory.owner_id == owner_id,
                Memory.status == "waiting",
                Memory.removes_id.in_([r.id for r in rows]),
            )
        )
        pending = {target: removal for target, removal in found.all()}
        new = sum(1 for r in rows if r.id not in pending)
        # Without a job (owner and API paths) there is no per-job limit.
        if (
            new
            and job_id is not None
            and await _waiting_in_job(db, owner_id, job_id) + new > waiting_limit
        ):
            raise Refused(WAITING_LIMIT)

    out: list[tuple[str, str, str]] = []
    for row in rows:
        memory_id = row.id
        if trusted == "active":
            # The person asked in their own words: locked rows go too.
            hash_ = row.text_hash
            await _purge(db, row, settings)
            _event(
                db,
                owner_id,
                "deleted",
                actor=actor,
                memory_id=memory_id,
                text_hash=hash_,
                job_id=job_id,
                thread_id=thread_id,
            )
            out.append((row.text, "deleted", memory_id))
        elif memory_id in pending:
            out.append((row.text, "removal_waiting", pending[memory_id]))
        else:
            removal = Memory(
                owner_id=owner_id,
                text=row.text,
                kind=row.kind,
                applies_to=row.applies_to,
                basis=row.basis,
                sensitive=row.sensitive,
                source_kind="outside",
                source_agent_id=agent_id,
                source_thread_id=thread_id,
                source_job_id=job_id,
                status="waiting",
                removes_id=row.id,
                text_hash=row.text_hash,
            )
            db.add(removal)
            await db.flush()
            _event(
                db,
                owner_id,
                "saved",
                actor=actor,
                memory_id=removal.id,
                text_hash=row.text_hash,
                job_id=job_id,
                thread_id=thread_id,
            )
            out.append((row.text, "removal_waiting", removal.id))
    await db.flush()
    return out


# --- Owner actions (from the Memory page or a card). Each raises LookupError for a row that
# isn't the owner's. ---------------------------------------------------------------------------


async def approve(
    db: AsyncSession, owner_id: str, memory_id: str, *, settings: Settings | None = None
) -> None:
    await _lock(db, owner_id)
    row = await _owned(db, owner_id, memory_id)
    if row.status != "waiting":
        raise Refused(STALE)
    now = _now()
    if row.removes_id is not None and row.closes:
        await _approve_close(db, row, settings)
        return
    if row.removes_id is not None:
        target = await db.scalar(
            select(Memory)
            .where(Memory.id == row.removes_id, Memory.owner_id == owner_id)
            .with_for_update()
        )
        _event(db, owner_id, "approved", actor="owner", memory_id=row.id)
        if target is not None:
            hash_ = target.text_hash
            target_id = target.id
            await _purge(db, target, settings)  # takes the removal with it (cascade)
            _event(db, owner_id, "deleted", actor="owner", memory_id=target_id, text_hash=hash_)
        else:
            await _purge(db, row, settings)
        await db.flush()
        return
    target = None
    if row.replaces_id is not None:
        target = await db.scalar(
            select(Memory)
            .where(Memory.id == row.replaces_id, Memory.owner_id == owner_id)
            .with_for_update()
        )
        # The fact it closes changed or was locked since the card was shown.
        if target is None or target.status != "active" or target.locked:
            raise Refused(STALE)
    row.status = "active"
    row.decided_at = now
    row.valid_from = now
    if target is not None:
        await _close(db, target, actor="owner")
    _event(db, owner_id, "approved", actor="owner", memory_id=row.id, text_hash=row.text_hash)
    await db.flush()


async def _approve_close(db: AsyncSession, row: Memory, settings: Settings | None) -> None:
    """A close suggestion: the older fact closes (kept as history) and the newer one it
    disagreed with is recorded as its successor."""
    owner_id = row.owner_id
    target = await db.scalar(
        select(Memory)
        .where(Memory.id == row.removes_id, Memory.owner_id == owner_id)
        .with_for_update()
    )
    if target is None or target.status != "active":
        raise Refused(STALE)
    related = None
    if row.related_id is not None:
        related = await db.scalar(
            select(Memory)
            .where(Memory.id == row.related_id, Memory.owner_id == owner_id)
            .with_for_update()
        )
    _event(db, owner_id, "approved", actor="owner", memory_id=row.id, text_hash=row.text_hash)
    await _close(db, target, actor="owner")
    if related is not None and related.status == "active" and related.replaces_id is None:
        related.replaces_id = target.id
    await db.flush()
    await _purge(db, row, settings)
    await db.flush()


async def reject(
    db: AsyncSession, owner_id: str, memory_id: str, *, settings: Settings | None = None
) -> None:
    row = await _owned(db, owner_id, memory_id)
    if row.status != "waiting":
        raise Refused(STALE)
    hash_ = row.text_hash
    row.status = "rejected"
    row.decided_at = _now()
    await db.flush()
    await _purge(db, row, settings)
    _event(db, owner_id, "rejected", actor="owner", memory_id=memory_id, text_hash=hash_)
    await db.flush()


async def delete(
    db: AsyncSession, owner_id: str, memory_id: str, *, settings: Settings | None = None
) -> None:
    row = await _owned(db, owner_id, memory_id)
    hash_ = row.text_hash
    await _purge(db, row, settings)
    _event(db, owner_id, "deleted", actor="owner", memory_id=memory_id, text_hash=hash_)
    await db.flush()


async def undo(
    db: AsyncSession, owner_id: str, memory_id: str, *, settings: Settings | None = None
) -> None:
    """Undo a just-saved fact: delete it and reopen the fact it replaced."""
    await _lock(db, owner_id)
    row = await _owned(db, owner_id, memory_id)
    if row.status != "active" or row.removes_id is not None:
        raise Refused(STALE)
    replaced_id, hash_ = row.replaces_id, row.text_hash
    await _purge(db, row, settings)
    # A `deleted` event, so the stale-run guard stops a running job saving it again.
    _event(db, owner_id, "deleted", actor="owner", memory_id=memory_id, text_hash=hash_)
    if replaced_id is not None:
        old = await db.scalar(
            select(Memory)
            .where(Memory.id == replaced_id, Memory.owner_id == owner_id)
            .with_for_update()
        )
        if old is not None and old.status == "closed":
            old.status = "active"
            old.valid_to = None
            _event(
                db, owner_id, "reopened", actor="owner", memory_id=old.id, text_hash=old.text_hash
            )
    await db.flush()


async def edit(db: AsyncSession, app: FastAPI, owner_id: str, memory_id: str, text: str) -> None:
    """The owner's change, in place: it stays locked."""
    settings: Settings = app.state.settings
    text = clean(text)
    row = await _owned(db, owner_id, memory_id)
    if row.status not in ("active", "waiting") or row.removes_id is not None:
        raise Refused(STALE)
    _check_text(text)
    _check_length(text, settings.memory_fact_chars)
    row.text = text
    row.text_hash = checks.text_hash(text)
    row.embedding = await embed_text(app, text)
    row.locked = True
    _event(db, owner_id, "edited", actor="owner", memory_id=row.id, text_hash=row.text_hash)
    # The "Noted" cards about this fact show the new text.
    for msg in await db.scalars(
        _owner_messages(owner_id).where(AssistantMessage.memory_id == row.id)
    ):
        body = unseal(msg.body_json, settings) or {}
        if "text" in body:
            msg.body_json = seal({**body, "text": text}, settings)
    await db.flush()


async def pin(db: AsyncSession, owner_id: str, memory_id: str, pinned: bool) -> None:
    row = await _owned(db, owner_id, memory_id)
    if pinned:
        row.locked = True
        _event(db, owner_id, "pinned", actor="owner", memory_id=row.id, text_hash=row.text_hash)
    elif row.source_kind != "owner":
        # What the owner wrote or edited stays locked.
        edited = await db.scalar(
            select(MemoryEvent.id)
            .where(
                MemoryEvent.owner_id == owner_id,
                MemoryEvent.memory_id == row.id,
                MemoryEvent.event == "edited",
            )
            .limit(1)
        )
        if edited is None:
            row.locked = False
    await db.flush()


async def add(db: AsyncSession, app: FastAPI, owner_id: str, text: str, kind: str) -> str:
    """A fact the owner wrote on the Memory page: active and locked."""
    settings: Settings = app.state.settings
    text = clean(text)
    await _lock(db, owner_id)
    _check_text(text)
    _check_length(text, settings.memory_fact_chars)
    if await _active_count(db, owner_id) >= settings.memory_max_count:
        raise Refused(FULL)
    hash_ = checks.text_hash(text)
    row = Memory(
        owner_id=owner_id,
        text=text,
        kind=kind,
        applies_to="always",
        basis="stated",
        source_kind="owner",
        status="active",
        locked=True,
        text_hash=hash_,
        embedding=await embed_text(app, text),
    )
    db.add(row)
    await db.flush()
    _event(db, owner_id, "saved", actor="owner", memory_id=row.id, text_hash=hash_)
    await db.flush()
    return row.id


async def delete_all(db: AsyncSession, owner_id: str, *, settings: Settings | None = None) -> int:
    """Everything goes; the trail is reduced to one `deleted_all` event, and every chat message
    about a memory becomes a bare "deleted" notice."""
    await _lock(db, owner_id)
    msgs = list(await db.scalars(_owner_messages(owner_id)))
    if msgs:
        if settings is None:
            raise RuntimeError("Redacting memory messages needs the app's settings.")
        await db.execute(
            update(AssistantMessage)
            .where(AssistantMessage.id.in_([m.id for m in msgs]))
            .values(body_json=seal({"action": "deleted"}, settings), memory_id=None)
        )
    ids = select(Memory.id).where(Memory.owner_id == owner_id).scalar_subquery()
    await db.execute(sql_delete(Share).where(Share.kind == "memory", Share.owner_id == owner_id))
    await db.execute(sql_delete(MemoryUse).where(MemoryUse.memory_id.in_(ids)))
    # Clear self-references first so the delete order doesn't matter.
    await db.execute(
        Memory.__table__.update()
        .where(Memory.owner_id == owner_id)
        .values(replaces_id=None, removes_id=None, related_id=None)
    )
    result = await db.execute(sql_delete(Memory).where(Memory.owner_id == owner_id))
    await db.execute(sql_delete(MemoryEvent).where(MemoryEvent.owner_id == owner_id))
    _event(db, owner_id, "deleted_all", actor="owner")
    await db.flush()
    db.expire_all()
    return result.rowcount


async def delete_thread(
    db: AsyncSession, owner_id: str, thread_id: str, *, settings: Settings | None = None
) -> int:
    """Delete what was learned from one of the owner's chats (another's thread: nothing)."""
    await _lock(db, owner_id)
    mine = await db.scalar(
        select(AssistantThread.id).where(
            AssistantThread.id == thread_id, AssistantThread.owner_id == owner_id
        )
    )
    if mine is None:
        return 0
    rows = list(
        await db.scalars(
            select(Memory).where(Memory.owner_id == owner_id, Memory.source_thread_id == thread_id)
        )
    )
    for memory_id in [r.id for r in rows]:
        row = await db.scalar(
            select(Memory).where(Memory.id == memory_id, Memory.owner_id == owner_id)
        )
        if row is not None:  # a waiting removal may have gone with its target
            await _purge(db, row, settings)
    _event(db, owner_id, "deleted_thread", actor="owner", thread_id=thread_id)
    await db.flush()
    return len(rows)


async def set_enabled(db: AsyncSession, owner_id: str, enabled: bool) -> None:
    await _lock(db, owner_id)
    user = await db.get(User, owner_id)
    if user is None:
        raise LookupError(owner_id)
    user.memory_enabled = enabled
    if not enabled:  # shared facts are withdrawn too, and stay so when memory is back on
        await history.drop_owner(db, owner_id)
        await _unshare_all(db, owner_id, actor="owner")
    _event(db, owner_id, "memory_on" if enabled else "memory_off", actor="owner")
    await db.flush()


async def expire(
    db: AsyncSession,
    now: datetime,
    *,
    waiting_days: int = _DEFAULTS["memory_waiting_days"].default,
    closed_days: int = _DEFAULTS["memory_closed_days"].default,
    settings: Settings | None = None,
) -> int:
    """Retention: unanswered waiting items after 14 days, closed history after 365 days."""
    waiting = list(
        await db.scalars(
            select(Memory).where(
                Memory.status == "waiting", Memory.created_at < now - timedelta(days=waiting_days)
            )
        )
    )
    closed = list(
        await db.scalars(
            select(Memory).where(
                Memory.status == "closed", Memory.valid_to < now - timedelta(days=closed_days)
            )
        )
    )
    n = 0
    for memory_id in [r.id for r in waiting + closed]:
        row = await db.scalar(select(Memory).where(Memory.id == memory_id))
        if row is None:  # already gone with an earlier one
            continue
        owner_id = row.owner_id
        await _purge(db, row, settings)
        _event(db, owner_id, "expired", actor="system", memory_id=memory_id)
        n += 1
    await db.flush()
    return n


async def propose_correction(
    db: AsyncSession, app: FastAPI, *, owner_id: str, approval_id: str, reason: str
) -> str | None:
    """Offer a declined approval's reason as a correction waiting for the person's answer.

    Only for an approval an Assistant or employee job asked for (a deployed agent's has no step),
    never in a private thread, and never when memory is off or the reason is refused: the decline
    itself stands either way. Returns the memory id, or None. The caller commits.
    """
    found = (
        await db.execute(
            select(AssistantJob, AssistantThread)
            .join(AssistantStep, AssistantStep.job_id == AssistantJob.id)
            .join(AssistantThread, AssistantThread.id == AssistantJob.thread_id)
            .where(
                AssistantStep.approval_id == approval_id,
                AssistantJob.owner_id == owner_id,
                AssistantThread.owner_id == owner_id,
            )
            .limit(1)
        )
    ).first()
    if found is None:
        return None
    from zerolag.connections.models import Approval

    if await db.scalar(select(Approval.connection_id).where(Approval.id == approval_id)):
        return None  # a card on a colleague's shared connection is never remembered
    job, thread = found
    if thread.private or thread.helper_user_id is not None:  # nothing from a helper thread
        return None
    try:
        result = await save(
            db,
            app,
            owner_id=owner_id,
            text=reason,
            kind="correction",
            applies_to=f"agent:{job.agent_id}",
            basis="stated",
            sensitive=False,
            expires_at=None,
            replaces_id=None,
            status="waiting",
            source_kind="decline",
            agent_id=job.agent_id,
            thread_id=thread.id,
            job_id=job.id,
            job_started_at=job.created_at,
        )
    except Refused:
        return None
    if not result.duplicate:
        row = await _owned(db, owner_id, result.memory_id)
        await post_message(
            db,
            app.state.settings,
            thread.id,
            "memory",
            {
                "action": "waiting",
                "memory_id": row.id,
                "text": row.text,
                "was": None,
                "from": "decline",
            },
            job_id=job.id,
            memory_id=row.id,
        )
    return result.memory_id
