"""/api/projects/{id}/feedback: the owner's own ratings from the Try and Runs tabs (chat
and io agents), and from an AI employee's chat and routine runs.

Open to the agent's collaborators, who act as the owner (`sharing.access`); a stranger's
request is a 404.

/api/employees/{project_id}/feedback: someone using a shared AI employee rates their own runs
and lists their own ratings. Their item lands in the owner's inbox as a "user" item holding
only their comment and the step that went wrong (`employee_feedback.failing_step`).
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select

from zerolag.accounts.models import User
from zerolag.assistant.routes import session_only
from zerolag.builder.models import Project
from zerolag.builder.routes import CurrentUser, Json
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees import feedback as employee_feedback
from zerolag.employees import who
from zerolag.feedback import sorter, store, sync
from zerolag.feedback.models import STATUSES, FeedbackItem
from zerolag.http import require_json
from zerolag.proxy.limits import json_for_collaborator
from zerolag.runtime import activity
from zerolag.sharing.access import (
    Agent,
    AgentAccess,
    OwnerAgent,
    actor_id_of,
    actor_of,
    employee_helper,
    helper_job_ids,
    not_owner,
    payer_id_of,
)
from zerolag.versions import cases as saved

router = APIRouter(prefix="/api/projects", tags=["feedback"])
shared_router = APIRouter(
    prefix="/api/employees",
    tags=["feedback"],
    dependencies=[Depends(session_only), Depends(require_json)],
)

CORRECTION_MAX = 2000


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str = Field(alias="runId", pattern=r"^[A-Za-z0-9_-]{1,128}$")
    rating: Literal["up", "down"]
    correction: str | None = Field(default=None, max_length=CORRECTION_MAX)
    origin: Literal["test", "activity", "chat", "routine"] = Field(alias="from")


EMPLOYEE_ORIGINS = ("chat", "routine")  # an AI employee's; "test" and "activity" are agents'


@router.post("/{project_id}/feedback", status_code=201)
async def rate_run(
    _user: CurrentUser, _json: Json, access: Agent, body: FeedbackBody, request: Request
) -> dict[str, Any]:
    scope, project, project_id = access.scope, access.project, access.project.id
    app, db, settings = request.app, scope.db, request.app.state.settings
    plan = await saved.plan_data(db, project.id)
    template = plan.get("template")
    if template not in saved.SAVED_TEMPLATES or (
        (template == "employee") != (body.origin in EMPLOYEE_ORIGINS)
    ):
        raise HTTPException(status_code=409, detail=saved.WRONG_TEMPLATE)
    owner_id, pid = project.owner_id, project.id
    editor = access.role == "editor"
    # A co-editor never reads the owner's real runs (Activity): they rate test runs, and an
    # AI employee's answers to them (their own chats and routine runs).
    if editor and body.origin == "activity":
        raise HTTPException(status_code=404, detail=activity.NO_RUN_MESSAGE)
    # Helper mode: a collaborator rates only answers from their own test conversations.
    if await employee_helper(access) and (
        await db.scalar(helper_job_ids(access, body.run_id)) is None
    ):
        raise HTTPException(status_code=404, detail=activity.NO_RUN_MESSAGE)
    await db.commit()  # hold no connection while the agent answers
    correction = (body.correction or "").strip() or None
    own_run: dict[str, Any] | None = None  # a co-editor's own AI employee run, whole
    if template == "employee":
        try:
            person = access.user.id if editor else owner_id  # only their own job, read whole
            job = await employee_feedback.read_job(app, pid, person, body.run_id)
            found = (
                await employee_feedback.failing_step(app, pid, person, body.run_id)
                if editor and job is not None
                else None
            )
        except employee_feedback.NotFinished:
            raise HTTPException(status_code=409, detail=employee_feedback.FINISHED_ONLY) from None
        except ConnectionsError as e:  # its plain sentence
            raise HTTPException(status_code=409, detail=str(e)) from None
        except ValueError:  # a sealed row that doesn't hold JSON: never the decoder's text
            raise HTTPException(status_code=502, detail=activity.UNREADABLE_MESSAGE) from None
        if job is None:
            raise HTTPException(status_code=404, detail=activity.NO_RUN_MESSAGE)
        content = {"correction": correction, **job, "userId": None}
        if editor:
            # The co-editor's own run (their apps, their mail): the owner and everyone else
            # read only the comment and the step, as with someone using it; they read it whole.
            step = (found or {}).get("step")
            own_run = {**content, "step": step}
            content = {"correction": correction, "step": step, "userId": None}
    else:
        try:
            # a test run is read from the rater's own test session
            tester = payer_id_of(access) or owner_id
            read = await activity.read_run(app, pid, body.run_id, body.origin, tester)
        except activity.NoSource:
            raise HTTPException(status_code=409, detail=activity.NO_SOURCE_MESSAGE) from None
        except activity._Unreadable:
            raise HTTPException(status_code=502, detail=activity.UNREADABLE_MESSAGE) from None
        if read is None:
            raise HTTPException(status_code=404, detail=activity.NO_RUN_MESSAGE)
        run, history = read
        content = {
            "correction": correction,
            "input": run["input"],
            "output": run["output"],
            "history": history,
            "userId": None,  # the owner's own rating; the run's user is never sent anywhere
        }
    try:
        sealed = store.seal_content(content, settings)
        rater_sealed = store.seal_content(own_run, settings) if own_run is not None else None
    except ConnectionsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    project = await scope.get(Project, project_id)
    await db.refresh(project, with_for_update=True)  # one writer at a time: the cap holds
    # A collaborator's rating is theirs: it never counts as the owner's own. A co-editor's
    # ("editor") is trusted like the owner's, and kept as theirs (`rater_id`), also when their
    # personal token gave it ("token"): their own run stays readable by them.
    source = actor_of(access)
    rater_id = access.user.id if access.role == "editor" else None
    item = await store.owner_item(db, pid, body.run_id, source, rater_id=rater_id)
    resort = False
    if item is None:
        if not await store.make_room(db, pid):
            raise HTTPException(status_code=409, detail=store.OVER_CAP)
        item = FeedbackItem(
            project_id=pid,
            owner_id=owner_id,
            source=source,
            rater_id=rater_id,
            origin=body.origin,
            run_id=body.run_id,
            rating=body.rating,
            content_ciphertext=sealed,
            rater_ciphertext=rater_sealed,
        )
        db.add(item)
        resort = body.rating == "down"
    else:
        # A second rating on the same run replaces the first. A case already made from it stays.
        item.rating, item.content_ciphertext = body.rating, sealed
        item.rater_ciphertext = rater_sealed
        if item.case_id is None:
            item.origin = body.origin
            store.reset_unsorted(item)  # up or down, the old label no longer fits
        resort = body.rating == "down" and item.case_id is None
    await db.flush()
    await db.refresh(item)
    out = _out(item, settings, access)
    await db.commit()
    if resort:
        sorter.start(app, item.id)
    return out


# --- the inbox ----------------------------------------------------------------------------------

PAGE_MAX = 200
REASON_MAX = 300
NO_DRAFT = "This feedback has no test case to add."
ALREADY_MADE = "A test case was already made from this feedback."
SORTING = "This feedback is already being sorted."
UP_NOT_SORTED = "Only thumbs-down feedback is sorted."
BAD_CURSOR = "That page marker isn't valid."
ADDED_SUMMARY = store.ADDED_SUMMARY
SAVED_NOTE = "Saved to their memory."
EMPLOYEE_NO_PREFERENCE = "An AI employee's feedback can't be saved as a preference."

IN_A_VERSION = "This feedback is part of a version, so it can't be dismissed."
NO_CONVERSATION = "This feedback has no conversation to test with."
VERSION_STATUSES = ("proposed", "live", "reverted")

Status = Literal[
    "received",
    "case_waiting",
    "case_added",
    "preference",
    "duplicate",
    "dismissed",
    "proposed",
    "live",
    "reverted",
]
Label = Literal["fix", "preference", "duplicate", "suspicious", "unlabelled"]
SETTABLE = Literal["fix", "preference", "duplicate", "suspicious"]


class AcceptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case: dict[str, Any] | None = None


class DismissBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(default=None, max_length=REASON_MAX)


class LabelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: SETTABLE


async def _inbox_project(access: AgentAccess) -> tuple[Project, dict[str, Any]]:
    scope, project = access.scope, access.project
    plan = await saved.plan_data(scope.db, project.id)
    if plan.get("template") not in saved.SAVED_TEMPLATES:
        raise HTTPException(status_code=409, detail=saved.WRONG_TEMPLATE)
    return project, plan


async def _shown(access: AgentAccess) -> list[Any]:
    """The inbox's items for this person: all the agent's, but for a collaborator on an AI
    employee (helper mode) only those rating their own test conversations' answers; the
    owner's ratings of their chats and routine runs are left out entirely."""
    where: list[Any] = [FeedbackItem.project_id == access.project.id]
    if await employee_helper(access):
        where.append(FeedbackItem.run_id.in_(helper_job_ids(access)))
    return where


async def _item(access: AgentAccess, project: Project, fid: str) -> FeedbackItem:
    item = await access.scope.get(FeedbackItem, fid)
    if item.project_id != project.id:
        raise HTTPException(status_code=404, detail="Not found")
    if await employee_helper(access) and (
        await access.scope.db.scalar(helper_job_ids(access, item.run_id)) is None
    ):
        raise HTTPException(status_code=404, detail="Not found")
    return item


def _plain(e: ConnectionsError) -> HTTPException:
    return HTTPException(status_code=409, detail=str(e))


def _whole(access: AgentAccess, item: FeedbackItem) -> bool:
    return store.whole_for(item, access.role, access.user.id)


def _json(access: AgentAccess, item: FeedbackItem, settings: Any) -> dict[str, Any]:
    """The item as `access` sees it: a co-editor or a collaborator never reads the owner's
    spending limit, and a co-editor sees a run they didn't rate only as its correction and
    step (`store.whole_for`). Raises ConnectionsError."""
    out = store.item_json(
        item, settings, _whole(access, item), access.role == "owner", access.user.id
    )
    return json_for_collaborator(out) if not_owner(access) else out


def _out(item: FeedbackItem, settings: Any, access: AgentAccess) -> dict[str, Any]:
    try:
        return _json(access, item, settings)
    except ConnectionsError as e:
        raise _plain(e) from None


async def _finish(request: Request, access: AgentAccess, item: FeedbackItem) -> dict[str, Any]:
    """Commit, tell a caller's agent the new status, and answer with the item as it now is."""
    app, db = request.app, access.scope.db
    iid, caller = item.id, item.source == "caller"
    await db.commit()
    if caller:
        await store.write_back(app, iid)
    fresh = await db.get(FeedbackItem, iid, populate_existing=True)
    if fresh is None:
        raise HTTPException(status_code=404, detail="Not found")
    out = _out(fresh, app.state.settings, access)
    await db.commit()
    return out


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _cursor_of(item: FeedbackItem) -> str:
    """URL-safe page marker: microseconds since the epoch, a dot, the item id."""
    return f"{(item.created_at - _EPOCH) // timedelta(microseconds=1)}.{item.id}"


def _cursor(value: str) -> tuple[datetime, str]:
    micros, _, iid = value.partition(".")
    try:
        return _EPOCH + timedelta(microseconds=int(micros)), iid
    except (ValueError, OverflowError):
        raise HTTPException(status_code=422, detail=BAD_CURSOR) from None


@router.get("/{project_id}/feedback")
async def list_feedback(
    access: Agent,
    request: Request,
    status: Status | None = None,
    label: Label | None = None,
    cursor: Annotated[str | None, Query(max_length=100)] = None,
) -> dict[str, Any]:
    scope = access.scope
    _project, _plan = await _inbox_project(access)
    db, settings = scope.db, request.app.state.settings
    shown = await _shown(access)
    where = list(shown)
    if status is not None:
        where.append(FeedbackItem.status == status)
    if label is not None:
        where.append(FeedbackItem.label == label)
    if cursor is not None:
        at, iid = _cursor(cursor)
        where.append(
            or_(
                FeedbackItem.created_at < at,
                (FeedbackItem.created_at == at) & (FeedbackItem.id < iid),
            )
        )
    rows = list(
        await db.scalars(
            select(FeedbackItem)
            .where(*where)
            .order_by(FeedbackItem.created_at.desc(), FeedbackItem.id.desc())
            .limit(PAGE_MAX + 1)
        )
    )
    more = len(rows) > PAGE_MAX
    rows = rows[:PAGE_MAX]
    counts = dict.fromkeys(STATUSES, 0)
    counted = await db.execute(
        select(FeedbackItem.status, func.count()).where(*shown).group_by(FeedbackItem.status)
    )
    counts.update({k: n for k, n in counted.all()})
    items, unreadable = [], 0
    for r in rows:
        try:
            items.append(_json(access, r, settings))
        except ConnectionsError:
            unreadable += 1  # sealed under another key: skipped, not a failure of the list
    last = rows[-1] if more else None
    return {
        "items": items,
        "unreadable": unreadable,
        "counts": counts,
        "nextCursor": _cursor_of(last) if last else None,
    }


@router.post("/{project_id}/feedback/{fid}/accept")
async def accept_feedback(
    fid: str, _user: CurrentUser, _json: Json, access: Agent, body: AcceptBody, request: Request
) -> dict[str, Any]:
    scope = access.scope
    project, plan = await _inbox_project(access)
    item = await _item(access, project, fid)
    db, settings = scope.db, request.app.state.settings
    if store.private_run(item) or not _whole(access, item):
        # only a comment and a step (for a co-editor, a run they didn't rate): nothing to
        # replay or check
        raise HTTPException(status_code=409, detail=NO_CONVERSATION)
    if item.case_id is not None:
        raise HTTPException(status_code=409, detail=ALREADY_MADE)
    try:
        if body.case is not None:
            try:
                draft = saved.check_case(body.case, plan)
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e)) from None
            item.draft_ciphertext = store.seal_content(draft, settings)
        else:
            draft = store.draft_of(item, settings)
        if draft is None:
            raise HTTPException(status_code=409, detail=NO_DRAFT)
        try:
            await store.add_as_test(
                db,
                settings,
                project,
                item,
                draft,
                actor=actor_of(access),
                actor_id=actor_id_of(access),
            )
        except saved.CaseRefused as e:
            raise HTTPException(status_code=409, detail=str(e)) from None
    except ConnectionsError as e:
        raise _plain(e) from None
    return await _finish(request, access, item)


@router.post("/{project_id}/feedback/{fid}/dismiss")
async def dismiss_feedback(
    fid: str, _user: CurrentUser, _json: Json, access: Agent, body: DismissBody, request: Request
) -> dict[str, Any]:
    project, _plan = await _inbox_project(access)
    item = await _item(access, project, fid)
    if item.status in VERSION_STATUSES:  # undone by discarding the proposal or reverting
        raise HTTPException(status_code=409, detail=IN_A_VERSION)
    store.set_status(item, "dismissed", (body.reason or "").strip() or None)
    return await _finish(request, access, item)


@router.post("/{project_id}/feedback/{fid}/label")
async def relabel_feedback(
    fid: str, _user: CurrentUser, _json: Json, access: Agent, body: LabelBody, request: Request
) -> dict[str, Any]:
    project, _plan = await _inbox_project(access)
    item = await _item(access, project, fid)
    item.label, item.label_reason, item.duplicate_of = body.label, None, None
    if item.case_id is None:  # a case already added stays added; nothing is ever auto-added here
        status = {
            "preference": "preference",
            "duplicate": "duplicate",
            "fix": "case_waiting" if item.draft_ciphertext is not None else "received",
        }.get(body.label, "received")
        store.set_status(item, status)
    return await _finish(request, access, item)


@router.post("/{project_id}/feedback/{fid}/sort")
async def sort_feedback(
    fid: str, _user: CurrentUser, _json: Json, access: Agent, request: Request
) -> dict[str, Any]:
    scope = access.scope
    project, _plan = await _inbox_project(access)
    item = await _item(access, project, fid)
    if item.rating != "down":
        raise HTTPException(status_code=409, detail=UP_NOT_SORTED)
    if item.case_id is not None:
        raise HTTPException(status_code=409, detail=ALREADY_MADE)
    if sorter.is_sorting(fid):
        raise HTTPException(status_code=409, detail=SORTING)
    before = sorter.previous_of(item)
    store.reset_unsorted(item)
    await scope.db.commit()
    if not await sorter.sort_now(request.app, fid, before):
        raise HTTPException(status_code=409, detail=SORTING)
    fresh = await scope.db.get(FeedbackItem, fid, populate_existing=True)
    if fresh is None:
        raise HTTPException(status_code=404, detail="Not found")
    return _out(fresh, request.app.state.settings, access)


@router.post("/{project_id}/feedback/{fid}/save-preference")
async def save_preference(
    fid: str, _user: CurrentUser, _json: Json, access: OwnerAgent, request: Request
) -> dict[str, Any]:
    """Owner-only: it writes into a live deployed agent's memory of a real caller."""
    scope = access.scope
    project, plan = await _inbox_project(access)
    if plan.get("template") == "employee":
        raise HTTPException(status_code=409, detail=EMPLOYEE_NO_PREFERENCE)
    item = await _item(access, project, fid)
    await sync.save_preference(request.app, scope.db, item)  # commits first; raises 409 or 502
    item = await _item(access, project, fid)
    item.status_note = SAVED_NOTE
    return await _finish(request, access, item)


# --- someone using a shared AI employee ---------------------------------------------------------


async def _shared_with(db: Any, user: User, project_id: str) -> Project:
    """The project of an AI employee shared with `user` for use (never their own: the owner
    rates on the inbox route). 404 without such a share; 409 once the share they used it
    through was withdrawn."""
    try:
        _employee, reach = await who.employee_for(db, user, project_id)
    except who.SharedAway:
        raise HTTPException(status_code=409, detail=who.SHARED_AWAY) from None
    except LookupError:
        raise HTTPException(status_code=404, detail="Not found") from None
    project = await db.get(Project, project_id)
    if reach == "owner" or project is None:
        raise HTTPException(status_code=404, detail="Not found")
    return project


@shared_router.post("/{project_id}/feedback", status_code=201)
async def rate_shared_run(
    project_id: str, user: CurrentUser, body: FeedbackBody, request: Request
) -> dict[str, Any]:
    """Rate your own finished run of a shared AI employee. The owner's inbox gets your comment
    and the step that went wrong, never what you asked, the answer or your apps' data."""
    app, settings = request.app, request.app.state.settings
    async with app.state.sessionmaker() as db:
        project = await _shared_with(db, user, project_id)
        owner_id = project.owner_id
        await db.commit()  # hold no connection while the job is read
    if body.origin not in EMPLOYEE_ORIGINS:
        raise HTTPException(status_code=409, detail=saved.WRONG_TEMPLATE)
    try:
        found = await employee_feedback.failing_step(app, project_id, user.id, body.run_id)
    except employee_feedback.NotFinished:
        raise HTTPException(status_code=409, detail=employee_feedback.FINISHED_ONLY) from None
    except ConnectionsError as e:  # its plain sentence
        raise HTTPException(status_code=409, detail=str(e)) from None
    except ValueError:
        raise HTTPException(status_code=502, detail=activity.UNREADABLE_MESSAGE) from None
    if found is None:
        raise HTTPException(status_code=404, detail=activity.NO_RUN_MESSAGE)
    correction = (body.correction or "").strip() or None
    try:
        sealed = store.seal_content({"correction": correction, "step": found["step"]}, settings)
    except ConnectionsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    async with app.state.sessionmaker() as db:
        project = await _shared_with(db, user, project_id)  # still shared with them
        await db.refresh(project, with_for_update=True)  # one writer at a time: the cap holds
        item = await store.owner_item(db, project_id, body.run_id, "user", rater_id=user.id)
        resort = False
        if item is None:
            if not await store.make_room(db, project_id):
                raise HTTPException(status_code=409, detail=store.OVER_CAP)
            item = FeedbackItem(
                project_id=project_id,
                owner_id=owner_id,
                source="user",
                rater_id=user.id,
                origin=body.origin,
                run_id=body.run_id,
                rating=body.rating,
                content_ciphertext=sealed,
            )
            db.add(item)
            resort = body.rating == "down"
        else:
            # A second rating on the same run replaces the first, and is sorted only if it
            # never was (a first thumbs-up): each sort is the owner's cost, so re-rating a
            # run never sorts it again.
            never_sorted = item.rating == "up" and item.label == "unlabelled"
            item.rating, item.content_ciphertext = body.rating, sealed
            item.origin = body.origin
            resort = body.rating == "down" and never_sorted
        await db.flush()
        await db.refresh(item)
        out, item_id = store.raters_item_json(item, settings), item.id
        await db.commit()
    if resort:
        sorter.start(app, item_id)
    return out


@shared_router.get("/{project_id}/feedback")
async def my_shared_feedback(project_id: str, user: CurrentUser, request: Request) -> dict:
    """Your own ratings of a shared AI employee's runs, newest first; never anyone else's."""
    settings = request.app.state.settings
    async with request.app.state.sessionmaker() as db:
        await _shared_with(db, user, project_id)
        rows = list(
            await db.scalars(
                select(FeedbackItem)
                .where(
                    FeedbackItem.project_id == project_id,
                    FeedbackItem.source == "user",
                    FeedbackItem.rater_id == user.id,
                )
                .order_by(FeedbackItem.created_at.desc(), FeedbackItem.id.desc())
                .limit(PAGE_MAX)
            )
        )
        items, unreadable = [], 0
        for r in rows:
            try:
                items.append(store.raters_item_json(r, settings))
            except ConnectionsError:
                unreadable += 1
        await db.commit()
    return {"items": items, "unreadable": unreadable}
