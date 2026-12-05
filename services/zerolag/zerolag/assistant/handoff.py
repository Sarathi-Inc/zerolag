"""Hand-off from the Assistant to the builder: an `employee` message proposes an AI employee;
the person's click creates the builder project, with the request as its first message.

Idempotent: the created project's id is stored on the message body, so a second click
(or a double click) returns the same project. The message row is locked while the project
is created, so two requests at once make one project.
"""

from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import select

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantMessage, AssistantThread
from zerolag.builder.loop import run_turn
from zerolag.builder.models import Project
from zerolag.builder.routes import UNTITLED, _start_from, _title_of
from zerolag.scoped import OwnerScope

MSG_NOT_FOUND = "That suggestion wasn't found."
MAX_REQUEST = 8000  # the builder's message limit


async def propose_employee(ctx: jobs.JobContext, name: str, why: str, request: str) -> str:
    """Post the proposal card to the job's thread. Returns the message id."""
    return await ctx.post(
        "employee", {"name": name.strip(), "why": why.strip(), "request": request.strip()}
    )


async def create_employee(request: Request, scope: OwnerScope, message_id: str) -> str:
    """Create (once) the builder project for an employee message; returns its id."""
    settings = request.app.state.settings
    db = scope.db
    row = await db.scalar(
        select(AssistantMessage)
        .join(AssistantThread, AssistantThread.id == AssistantMessage.thread_id)
        .where(
            AssistantMessage.id == message_id,
            AssistantThread.owner_id == scope.owner_id,
            AssistantMessage.kind == "employee",
        )
        .with_for_update(of=AssistantMessage)
    )
    if row is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    body: dict[str, Any] = jobs.unseal(row.body_json, settings) or {}
    if body.get("project_id"):
        return str(body["project_id"])
    text = str(body.get("request") or "").strip()[:MAX_REQUEST]
    if not text:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    # The same as Studio's "New" with a first message.
    project = scope.add(
        Project(title=_title_of(text) or UNTITLED, prompt=text, status="conversing")
    )
    await db.flush()
    row.body_json = jobs.seal({**body, "project_id": project.id}, settings)
    project_id = project.id
    await db.commit()  # releases the row lock; run_turn works on a committed project
    await run_turn(request.app, db, project, text, _start_from(text))
    return project_id
