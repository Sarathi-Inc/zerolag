"""The public tasks API of an AI employee: `/employees/<slug>/…` on the API host.

No Zerolag login applies here: an employee key (`Authorization: Bearer zle_…`) does, or the
owner's use token (`zlp_…` with `use`, reaching this employee), checked on every request (and
every REAUTH_S on an open event stream). A token's tasks are its own (as a key's are), it sends
no webhook, and each of its calls is in its audit log (as on `/mcp`). Its shape follows the `task`
template's, so a caller who knows one knows the other:

- `GET /health` (no key): `{"ok": true}` while outside access is on.
- `POST /v1/tasks` `{input, data?, limits?, webhook_url?}` (+ `Idempotency-Key`) → 202 task.
- `GET /v1/tasks?status=&limit=&cursor=`: this key's tasks, newest first.
- `GET /v1/tasks/{id}`, `POST /v1/tasks/{id}/cancel`: one of this key's tasks.
- `GET /v1/tasks/{id}/events`: the task's events as Server-Sent Events, resumable with
  `Last-Event-ID`; it closes after the end event or once the key stops working.
- `POST /v1/approvals/{id}/decision` `{approve, fingerprint, approver}`: a use token with
  `approve` answers the card a task it started waits on (a key never can).

Every answer carries the agent proxy's security headers and is never cached. Errors are
`{"detail": "<plain sentence>"}` (the agent proxy's and the template's shape) and never hold
the key, a URL or an id that isn't the caller's. Limits per key: requests a minute (in
memory: one API process), new tasks an hour (counted from the tasks) and open event streams
(5, within the employee's 20). The owner's spending limits are checked before a task is made.

The stream's timings are read when a request comes in, so tests can shorten them.
"""

import asyncio
import json
import math
from collections import deque
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import select
from starlette.background import BackgroundTask

from zerolag.connections import approvals
from zerolag.connections.models import Approval
from zerolag.employees.models import Employee
from zerolag.outside import audit, intake
from zerolag.outside import tasks as ot
from zerolag.outside.intake import (
    RETRY_AFTER_S,
    TOO_FAST,
    TOO_FAST_TOKEN,
)
from zerolag.outside.keys import NOT_FOUND, OutsideRefused, authenticate
from zerolag.outside.models import EmployeeKey, EmployeeTask, EmployeeTaskEvent, PersonalToken
from zerolag.runtime.proxy import (
    BODY_TIMEOUT_S,
    CHALLENGE,
    MAX_BODY,
    PRIVATE,
    SECURITY_HEADERS,
    SLOW_BODY_MESSAGE,
    SLUG,
    TOO_LARGE_MESSAGE,
    _read_body,
    _take,
    _TooLarge,
)

MAX_IDEMPOTENCY_KEY = 200
MAX_STREAMS = 20  # per employee: event streams open at once
MAX_KEY_STREAMS = 5  # per key, within the employee's: one key can't hold every slot
WINDOW_S = 60.0
POLL_S = 1.0  # an event stream looks for new events this often
REAUTH_S = 15.0  # and checks its key again this often
KEEPALIVE_S = 15.0  # a comment after this long without an event
EVENTS_PAGE = 100
STATUSES = (*ot.OPEN, *ot.ENDED)

STREAMS_FULL = "Too many event streams are open for this AI employee. Try again in a minute."
BAD_BODY = "The request body must be a JSON object."
BAD_IDEMPOTENCY_KEY = "The Idempotency-Key header must be at most 200 characters."
BAD_PAGE_LIMIT = "The limit must be a whole number from 1 to 100."
BAD_CURSOR = "That cursor isn't valid; use next_cursor from the last page."
BAD_STATUS = "The status must be one of: " + ", ".join(STATUSES) + "."
BAD_EVENT_ID = "Last-Event-ID must be a whole number."
KEY_CANT_APPROVE = "Approvals are answered with a use token that has the approve permission."

PREFIX = "/employees/{slug}"
router = APIRouter(tags=["outside"], include_in_schema=False)


def init_state(app: FastAPI) -> None:
    app.state.outside_hits = {}  # key id -> times of its requests in the last minute
    app.state.outside_streams = {}  # employee id -> event streams open
    app.state.outside_key_streams = {}  # key id -> event streams open


# --- answers ---------------------------------------------------------------------------------


def _headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    return {**dict(SECURITY_HEADERS), "cache-control": PRIVATE, **(extra or {})}


def _json(body: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=_headers())


def _error(status: int, sentence: str, retry_after: int | None = None) -> JSONResponse:
    extra: dict[str, str] = {}
    if status == 401:
        extra["www-authenticate"] = CHALLENGE
    if retry_after is not None:
        extra["retry-after"] = str(retry_after)
    return JSONResponse({"detail": sentence}, status_code=status, headers=_headers(extra))


def _refused(exc: OutsideRefused) -> JSONResponse:
    return _error(exc.status, exc.sentence, exc.retry_after)


Caller = EmployeeKey | PersonalToken


async def audited(
    app: FastAPI,
    caller: Caller,
    call: str,
    employee: Employee,
    status: int,
    detail: str | None = None,
) -> None:
    """A use token's call is recorded in its audit log (named as `/mcp`'s), committed before
    the answer; a key's isn't."""
    if isinstance(caller, PersonalToken):
        outcome = "done" if status < 400 else "refused" if status < 500 else "failed"
        await audit.record_call(app, caller, call, outcome, status, employee.project_id, detail)


async def _answer(
    app: FastAPI,
    caller: Caller,
    call: str,
    employee: Employee,
    answer: Response,
    detail: str | None = None,
) -> Response:
    await audited(app, caller, call, employee, answer.status_code, detail)
    return answer


# --- who is asking ---------------------------------------------------------------------------


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" and value.strip() else None


async def _authenticate(app: FastAPI, slug: str, bearer: str | None):
    """(employee, key or use token), with its last use committed. Raises OutsideRefused."""
    if not SLUG.fullmatch(slug):
        raise OutsideRefused(404, NOT_FOUND)
    async with app.state.sessionmaker() as db:
        employee, key = await authenticate(db, slug, bearer)
        await db.commit()
    return employee, key


def _rate_ok(app: FastAPI, key_id: str) -> bool:
    """A sliding minute per key: True (and counted) while under the limit. Refused requests
    aren't counted, so a refused caller waits a minute at most."""
    hits: dict[str, deque[float]] = app.state.outside_hits
    now = asyncio.get_running_loop().time()
    for kid in [k for k, times in hits.items() if not times or now - times[-1] >= WINDOW_S]:
        hits.pop(kid)  # nothing in the window: forget the key
    times = hits.setdefault(key_id, deque())
    while times and now - times[0] >= WINDOW_S:
        times.popleft()
    if len(times) >= app.state.settings.outside_requests_per_minute:
        return False
    times.append(now)
    return True


async def _caller(request: Request, slug: str) -> tuple[Employee, Caller]:
    app = request.app
    employee, key = await _authenticate(app, slug, _bearer(request))
    if not _rate_ok(app, key.id):  # ids differ by prefix: one count with `/mcp`'s is safe
        token = isinstance(key, PersonalToken)
        raise OutsideRefused(429, TOO_FAST_TOKEN if token else TOO_FAST, RETRY_AFTER_S)
    return employee, key


# --- the request body ------------------------------------------------------------------------


async def _raw_body(request: Request) -> bytes:
    """The whole body, at most 1 MB, arriving within BODY_TIMEOUT_S. Raises OutsideRefused."""
    try:
        async with asyncio.timeout(BODY_TIMEOUT_S):
            return await _read_body(request, MAX_BODY)
    except _TooLarge:
        raise OutsideRefused(413, TOO_LARGE_MESSAGE) from None
    except TimeoutError:
        raise OutsideRefused(408, SLOW_BODY_MESSAGE) from None


async def _body(request: Request) -> dict[str, Any]:
    raw = await _raw_body(request)

    def no_constants(name: str) -> None:
        raise ValueError(name)

    def finite(text: str) -> float:
        value = float(text)
        if not math.isfinite(value):
            raise ValueError(text)
        return value

    try:
        body = json.loads(raw, parse_constant=no_constants, parse_float=finite)
    except ValueError:  # also UnicodeDecodeError
        raise OutsideRefused(400, BAD_BODY) from None
    if not isinstance(body, dict):
        raise OutsideRefused(400, BAD_BODY)
    return body


# --- routes ----------------------------------------------------------------------------------


@router.get(PREFIX + "/health")
async def health(slug: str, request: Request) -> Response:
    if SLUG.fullmatch(slug):
        async with request.app.state.sessionmaker() as db:
            on = await db.scalar(select(Employee.outside_enabled).where(Employee.slug == slug))
        if on:
            return _json({"ok": True})
    return _error(404, NOT_FOUND)


@router.post(PREFIX + "/v1/tasks")
async def create(slug: str, request: Request) -> Response:
    app = request.app
    try:
        employee, key = await _caller(request, slug)
    except OutsideRefused as exc:
        return _refused(exc)
    try:
        idem = request.headers.get("idempotency-key") or None
        if idem is not None and len(idem) > MAX_IDEMPOTENCY_KEY:
            raise OutsideRefused(400, BAD_IDEMPOTENCY_KEY)
        body = await _body(request)
        task = await intake.start(app, employee, key, body, idem)
    except OutsideRefused as exc:
        return await _answer(app, key, "ask_employee", employee, _refused(exc))
    return await _answer(app, key, "ask_employee", employee, _json(await ot.view(app, task), 202))


async def page_tasks(
    app: FastAPI, key: Caller, statuses: list[str] | None, size: int, cursor: str | None
) -> tuple[list[EmployeeTask], str | None]:
    """A page of this key's (or use token's) tasks, newest first, and the cursor of the next
    page (None on the last). `cursor` is a task id of the caller's from the page before; any
    other is refused."""
    column = EmployeeTask.token_id if isinstance(key, PersonalToken) else EmployeeTask.key_id
    query = select(EmployeeTask).where(column == key.id)
    if statuses:
        query = query.where(EmployeeTask.status.in_(statuses))
    async with app.state.sessionmaker() as db:
        if cursor:
            after = await db.scalar(
                select(EmployeeTask.created_at).where(EmployeeTask.id == cursor, column == key.id)
            )
            if after is None:
                raise OutsideRefused(400, BAD_CURSOR)
            query = query.where(
                (EmployeeTask.created_at < after)
                | ((EmployeeTask.created_at == after) & (EmployeeTask.id < cursor))
            )
        rows = list(
            (
                await db.scalars(
                    query.order_by(EmployeeTask.created_at.desc(), EmployeeTask.id.desc()).limit(
                        size + 1
                    )
                )
            ).all()
        )
    page = rows[:size]
    return page, (page[-1].id if len(rows) > size else None)


@router.get(PREFIX + "/v1/tasks")
async def list_tasks(
    slug: str,
    request: Request,
    status: str | None = None,
    limit: str = "20",
    cursor: str | None = None,
) -> Response:
    app = request.app
    try:
        employee, key = await _caller(request, slug)
    except OutsideRefused as exc:
        return _refused(exc)
    try:
        if status and status not in STATUSES:
            raise OutsideRefused(400, BAD_STATUS)
        try:
            size = int(limit)
        except ValueError:
            size = 0
        if not 1 <= size <= 100:
            raise OutsideRefused(400, BAD_PAGE_LIMIT)
        page, next_cursor = await page_tasks(app, key, [status] if status else None, size, cursor)
    except OutsideRefused as exc:
        return await _answer(app, key, "list_tasks", employee, _refused(exc))
    answer = _json({"tasks": [await ot.view(app, t) for t in page], "next_cursor": next_cursor})
    return await _answer(app, key, "list_tasks", employee, answer)


@router.get(PREFIX + "/v1/tasks/{task_id}")
async def get_task(slug: str, task_id: str, request: Request) -> Response:
    app = request.app
    try:
        employee, key = await _caller(request, slug)
    except OutsideRefused as exc:
        return _refused(exc)
    try:
        task = await intake.own_task(app, key, task_id)
    except OutsideRefused as exc:
        return await _answer(app, key, "get_task", employee, _refused(exc))
    return await _answer(app, key, "get_task", employee, _json(await ot.view(app, task)))


@router.post(PREFIX + "/v1/tasks/{task_id}/cancel")
async def cancel_task(slug: str, task_id: str, request: Request) -> Response:
    app = request.app
    try:
        employee, key = await _caller(request, slug)
    except OutsideRefused as exc:
        return _refused(exc)
    try:
        task = await ot.cancel(app, await intake.own_task(app, key, task_id))
    except OutsideRefused as exc:
        return await _answer(app, key, "cancel_task", employee, _refused(exc))
    return await _answer(app, key, "cancel_task", employee, _json(await ot.view(app, task)))


@router.get(PREFIX + "/v1/tasks/{task_id}/events")
async def task_events(slug: str, task_id: str, request: Request) -> Response:
    app = request.app
    try:
        employee, key = await _caller(request, slug)
    except OutsideRefused as exc:
        return _refused(exc)
    try:
        task = await intake.own_task(app, key, task_id)
        raw = request.headers.get("last-event-id", "").strip()
        try:
            after = int(raw) if raw else 0
        except ValueError:
            raise OutsideRefused(400, BAD_EVENT_ID) from None
    except OutsideRefused as exc:
        return await _answer(app, key, "get_task", employee, _refused(exc))
    release_key = _take(app.state.outside_key_streams, key.id, MAX_KEY_STREAMS)
    if release_key is None:
        return await _answer(
            app, key, "get_task", employee, _error(429, STREAMS_FULL, RETRY_AFTER_S)
        )
    release_employee = _take(app.state.outside_streams, employee.id, MAX_STREAMS)
    if release_employee is None:
        release_key()
        return await _answer(
            app, key, "get_task", employee, _error(429, STREAMS_FULL, RETRY_AFTER_S)
        )
    try:
        await audited(app, key, "get_task", employee, 200)
    except BaseException:
        release_employee()
        release_key()
        raise

    def release() -> None:  # once each, however often it is called
        release_employee()
        release_key()

    poll_s, reauth_s, keepalive_s = POLL_S, REAUTH_S, KEEPALIVE_S
    bearer = _bearer(request)

    async def stream() -> AsyncIterator[str]:
        seen = after
        loop = asyncio.get_running_loop()
        checked = quiet = loop.time()
        try:
            while True:
                # The status first: an end read here was committed with its event, so the
                # events read next include it.
                async with app.state.sessionmaker() as db:
                    status = await db.scalar(
                        select(EmployeeTask.status).where(EmployeeTask.id == task.id)
                    )
                    rows = (
                        await db.execute(
                            select(
                                EmployeeTaskEvent.seq,
                                EmployeeTaskEvent.kind,
                                EmployeeTaskEvent.body_json,
                            )
                            .where(
                                EmployeeTaskEvent.task_id == task.id,
                                EmployeeTaskEvent.seq > seen,
                            )
                            .order_by(EmployeeTaskEvent.seq)
                            .limit(EVENTS_PAGE)
                        )
                    ).all()
                for seq, kind, body in rows:
                    data = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
                    yield f"id: {seq}\nevent: {kind}\ndata: {data}\n\n"
                    seen = seq
                    if kind == "status" and body.get("status") in ot.ENDED:
                        return
                if len(rows) == EVENTS_PAGE:
                    continue  # more to replay
                if status is None or status in ot.ENDED:
                    return
                now = loop.time()
                if rows:
                    quiet = now
                elif now - quiet >= keepalive_s:
                    quiet = now
                    yield ": keep-alive\n\n"
                if now - checked >= reauth_s:
                    checked = now
                    try:
                        await _authenticate(app, slug, bearer)
                    except OutsideRefused:
                        return  # revoked, switched off or paused: the stream ends
                await asyncio.sleep(poll_s)
        finally:
            release()

    try:
        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers=_headers({"x-accel-buffering": "no"}),
            background=BackgroundTask(release),  # also when the stream never started
        )
    except BaseException:
        release()
        raise


@router.post(PREFIX + "/v1/approvals/{approval_id}/decision")
async def decide_approval(slug: str, approval_id: str, request: Request) -> Response:
    """A use token with `approve` answers a card of a task it started on this employee, as
    `POST /v1/approvals/{id}/decision` does (`public_api.routes_approve`)."""
    from zerolag.public_api import routes_approve  # import cycle: `/v1` builds on this module

    app = request.app
    try:
        employee, key = await _caller(request, slug)
    except OutsideRefused as exc:
        return _refused(exc)
    if not isinstance(key, PersonalToken):
        return _error(403, KEY_CANT_APPROVE)
    call = routes_approve.DECIDE
    try:
        body = await _body(request)
        async with app.state.sessionmaker() as db:
            agent_id = await db.scalar(select(Approval.agent_id).where(Approval.id == approval_id))
            if agent_id is None or agent_id != employee.project_id:
                raise OutsideRefused(404, approvals.MSG_NOT_FOUND)
            settings = app.state.settings
            decided = await routes_approve.decide(db, settings, key, approval_id, body)
            answer = routes_approve.view(decided)
            detail = routes_approve.detail_of(decided, body)
            await db.commit()
    except OutsideRefused as exc:
        return await _answer(app, key, call, employee, _refused(exc))
    response = await _answer(app, key, call, employee, _json(answer), detail)
    routes_approve.run_later(app, answer)
    return response


@router.api_route(PREFIX + "/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def unknown(slug: str, path: str) -> Response:
    return _error(404, NOT_FOUND)
