"""History search: an index over the person's past chat messages, so the Assistant and AI
employees can find something said in an earlier conversation.

Only each message's embedding is stored (`HistoryEntry`); the text stays in the sealed message and
is read back at search time. Private threads are never indexed, and are filtered again at query
time in case a thread became private after it was indexed.
"""

import re
from datetime import datetime

from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantMessage, AssistantThread, message_text
from zerolag.assistant.runtime import unseal
from zerolag.builder.models import Project
from zerolag.config import Settings
from zerolag.ids import new_id
from zerolag.memory.embed import embed_query, embed_text
from zerolag.memory.models import HistoryEntry

_TOP = 40
_RRF_K = 60
_WORD = re.compile(r"[a-z0-9]{3,}")
KINDS = ("text", "result")


def _text(app: FastAPI, message: AssistantMessage) -> str:
    return message_text(message.kind, unseal(message.body_json, app.state.settings) or {})


async def index_batch(app: FastAPI, *, limit: int) -> int:
    """Index up to `limit` unindexed messages, oldest first. A message with no text gets an entry
    with no embedding, so it isn't scanned again. Returns the rows written."""
    settings: Settings = app.state.settings
    written = 0
    async with app.state.sessionmaker() as db:
        rows = (
            await db.execute(
                select(AssistantMessage, AssistantThread)
                .join(AssistantThread, AssistantThread.id == AssistantMessage.thread_id)
                .join(User, User.id == AssistantThread.owner_id)
                .outerjoin(HistoryEntry, HistoryEntry.message_id == AssistantMessage.id)
                .where(
                    HistoryEntry.id.is_(None),
                    AssistantMessage.kind.in_(KINDS),
                    AssistantThread.private.is_(False),
                    User.memory_enabled.is_(True),
                )
                .order_by(AssistantMessage.created_at, AssistantMessage.id)
                .limit(limit)
            )
        ).all()
        for message, thread in rows:
            text = _text(app, message)[: settings.history_embed_chars]
            vector = await embed_text(app, text) if text else None
            result = await db.execute(
                insert(HistoryEntry)
                .values(
                    id=new_id("hst"),
                    owner_id=thread.owner_id,
                    thread_id=thread.id,
                    message_id=message.id,
                    agent_id=thread.agent_id,
                    at=message.created_at,
                    embedding=vector,
                )
                .on_conflict_do_nothing(constraint="uq_history_entries_message_id")
            )
            written += result.rowcount
        await db.commit()
    return written


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


async def search(
    db: AsyncSession,
    app: FastAPI,
    *,
    owner_id: str,
    exclude_thread_id: str,
    query: str,
    limit: int,
) -> list[dict]:
    settings: Settings = app.state.settings
    vector = await embed_query(app, query)
    rows = (
        await db.execute(
            select(HistoryEntry, AssistantMessage, AssistantThread)
            .join(AssistantMessage, AssistantMessage.id == HistoryEntry.message_id)
            .join(AssistantThread, AssistantThread.id == HistoryEntry.thread_id)
            .where(
                HistoryEntry.owner_id == owner_id,
                HistoryEntry.embedding.is_not(None),
                AssistantThread.private.is_(False),
                HistoryEntry.thread_id != exclude_thread_id,
            )
            .order_by(HistoryEntry.embedding.cosine_distance(vector))
            .limit(_TOP)
        )
    ).all()
    if not rows:
        return []
    texts = [_text(app, message) for _, message, _ in rows]
    wanted = _words(query)
    hits = [len(wanted & _words(t)) for t in texts]
    by_keyword = sorted((i for i, n in enumerate(hits) if n), key=lambda i: (-hits[i], i))
    score: dict[int, float] = {}
    for ranked in (range(len(rows)), by_keyword):
        for rank, i in enumerate(ranked, start=1):
            score[i] = score.get(i, 0.0) + 1.0 / (_RRF_K + rank)
    top = sorted(score, key=lambda i: (-score[i], i))[: min(limit, settings.history_search_max)]
    agent_ids = {rows[i][2].agent_id for i in top if rows[i][2].agent_id}
    names: dict[str, str] = {}
    if agent_ids:
        named = await db.execute(select(Project.id, Project.title).where(Project.id.in_(agent_ids)))
        names = {pid: title for pid, title in named.all()}
    out = []
    for i in top:
        entry, message, thread = rows[i]
        at: datetime = entry.at
        out.append(
            {
                "thread": thread.title,
                "agent": names.get(thread.agent_id, "Assistant")
                if thread.agent_id
                else "Assistant",
                "who": "you" if message.role == "user" else "agent",
                "date": f"{at:%Y-%m-%d}",
                "text": texts[i][: settings.history_snippet_chars],
            }
        )
    return out


async def drop_owner(db: AsyncSession, owner_id: str) -> None:
    await db.execute(delete(HistoryEntry).where(HistoryEntry.owner_id == owner_id))
