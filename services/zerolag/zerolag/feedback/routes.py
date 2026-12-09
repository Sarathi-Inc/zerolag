"""/api/projects/{id}/feedback: the owner's own ratings from the Test and Activity tabs.

Owner-scoped through `OwnerScope`: another person's project is a 404. Chat and io agents only.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from zerolag.builder.models import Project
from zerolag.builder.routes import Json
from zerolag.connections.crypto import ConnectionsError
from zerolag.feedback import sorter, store
from zerolag.feedback.models import FeedbackItem
from zerolag.runtime import activity
from zerolag.scoped import OwnerScope, owner_scope
from zerolag.versions import cases as saved

router = APIRouter(prefix="/api/projects", tags=["feedback"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]
CORRECTION_MAX = 2000


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str = Field(alias="runId", pattern=r"^[A-Za-z0-9_-]{1,128}$")
    rating: Literal["up", "down"]
    correction: str | None = Field(default=None, max_length=CORRECTION_MAX)
    origin: Literal["test", "activity"] = Field(alias="from")


@router.post("/{project_id}/feedback", status_code=201)
async def rate_run(
    project_id: str, body: FeedbackBody, request: Request, scope: Scope, _json: Json
) -> dict[str, Any]:
    app, db, settings = request.app, scope.db, request.app.state.settings
    project = await scope.get(Project, project_id)
    plan = await saved.plan_data(db, project.id)
    if plan.get("template") not in saved.SAVED_TEMPLATES:
        raise HTTPException(status_code=409, detail=saved.WRONG_TEMPLATE)
    owner_id, pid = project.owner_id, project.id
    await db.commit()  # hold no connection while the agent answers
    try:
        read = await activity.read_run(app, pid, body.run_id, body.origin)
    except activity.NoSource:
        raise HTTPException(status_code=409, detail=activity.NO_SOURCE_MESSAGE) from None
    except activity._Unreadable:
        raise HTTPException(status_code=502, detail=activity.UNREADABLE_MESSAGE) from None
    if read is None:
        raise HTTPException(status_code=404, detail=activity.NO_RUN_MESSAGE)
    run, history = read
    correction = (body.correction or "").strip() or None
    content = {
        "correction": correction,
        "input": run["input"],
        "output": run["output"],
        "history": history,
        "userId": None,  # the owner's own rating; the run's user is never sent anywhere
    }
    try:
        sealed = store.seal_content(content, settings)
    except ConnectionsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    project = await scope.get(Project, project_id)
    await db.refresh(project, with_for_update=True)  # one writer at a time: the cap holds
    item = await store.owner_item(db, pid, body.run_id)
    resort = False
    if item is None:
        if not await store.make_room(db, pid):
            raise HTTPException(status_code=409, detail=store.OVER_CAP)
        item = FeedbackItem(
            project_id=pid,
            owner_id=owner_id,
            source="owner",
            run_id=body.run_id,
            rating=body.rating,
            content_ciphertext=sealed,
        )
        db.add(item)
        resort = body.rating == "down"
    else:
        # A second rating on the same run replaces the first. A case already made from it stays.
        item.rating, item.content_ciphertext = body.rating, sealed
        resort = body.rating == "down" and item.case_id is None
        if resort:
            item.label, item.label_reason, item.duplicate_of = "unlabelled", None, None
            item.status, item.status_note, item.draft_ciphertext = "received", None, None
    await db.flush()
    await db.refresh(item)
    out = store.item_json(item, settings)
    await db.commit()
    if resort:
        sorter.start(app, item.id)
    return out
