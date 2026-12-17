"""What an ended job left behind for whoever started it (an outside caller, a hand-off's
caller): its final `result` message, or the `question` it ended with (`ask_person`)."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantMessage


async def final_of(
    db: AsyncSession, job: AssistantJob, settings: Any
) -> tuple[dict | None, str | None]:
    """The job's final message: its `result` as `{text, data}`, or the `question` it ended
    with (`ask_person`). (None, None) when it left neither."""
    found = (
        await db.execute(
            select(AssistantMessage.kind, AssistantMessage.body_json)
            .where(
                AssistantMessage.job_id == job.id,
                AssistantMessage.kind.in_(("result", "question")),
            )
            .order_by(AssistantMessage.created_at.desc(), AssistantMessage.id.desc())
            .limit(1)
        )
    ).first()
    if found is None:
        return None, None
    text = (jobs.unseal(found.body_json, settings) or {}).get("text")
    if not isinstance(text, str):
        return None, None
    if found.kind == "question":
        return None, text
    return {"text": text, "data": None}, None
