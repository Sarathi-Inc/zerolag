"""The public tasks API of an AI employee: `/employees/<slug>/…` on the API host.

No Zerolag login applies here: an employee key (`Authorization: Bearer zle_…`) does, checked
on every request (and every REAUTH_S on an open event stream). Its shape follows the `task`
template's, so a caller who knows one knows the other:

- `GET /health` (no key): `{"ok": true}` while outside access is on.
- `POST /v1/tasks` `{input, data?, limits?, webhook_url?}` (+ `Idempotency-Key`) → 202 task.
- `GET /v1/tasks?status=&limit=&cursor=`: this key's tasks, newest first.
- `GET /v1/tasks/{id}`, `POST /v1/tasks/{id}/cancel`: one of this key's tasks.
- `GET /v1/tasks/{id}/events`: the task's events as Server-Sent Events, resumable with
  `Last-Event-ID`; it closes after the end event or once the key stops working.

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
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import func, select
from starlette.background import BackgroundTask

from zerolag.accounts.models import User
from zerolag.employees.models import Employee
from zerolag.outside import tasks as ot
from zerolag.outside.keys import NOT_FOUND, OutsideRefused, authenticate
from zerolag.outside.models import EmployeeKey, EmployeeTask, EmployeeTaskEvent
from zerolag.outside.webhooks import BAD_WEBHOOK_URL, BadWebhookUrl, check_url
from zerolag.proxy.limits import spend_refusal
from zerolag.proxy.tokens import ModelToken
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

MAX_INPUT = 8000
MAX_DATA = 256 * 1024  # bytes of `data` as JSON
MAX_IDEMPOTENCY_KEY = 200
MAX_STREAMS = 20  # per employee: event streams open at once
MAX_KEY_STREAMS = 5  # per key, within the employee's: one key can't hold every slot
RETRY_AFTER_S = 60
WINDOW_S = 60.0
POLL_S = 1.0  # an event stream looks for new events this often
REAUTH_S = 15.0  # and checks its key again this often
KEEPALIVE_S = 15.0  # a comment after this long without an event
EVENTS_PAGE = 100
FIELDS = frozenset({"input", "data", "limits", "webhook_url"})
LIMIT_FIELDS = {"max_steps": int, "max_usd": float, "max_minutes": int}
STATUSES = (*ot.OPEN, *ot.ENDED)

TOO_FAST = "Too many requests for this key. Try again in a minute."
STREAMS_FULL = "Too many event streams are open for this AI employee. Try again in a minute."
TASK_NOT_FOUND = "There's no task with that id."
BAD_BODY = "The request body must be a JSON object."
UNKNOWN_FIELD = "The request body has a field that isn't allowed."
BAD_INPUT = "The input must be text of 1 to 8,000 characters."
BAD_DATA = "The data must be a JSON object of at most 256 KB."
BAD_LIMITS = "Limits must be an object with max_steps, max_usd or max_minutes."
BAD_LIMIT = "Each limit must be a number more than zero (max_steps and max_minutes whole)."
BAD_IDEMPOTENCY_KEY = "The Idempotency-Key header must be at most 200 characters."
BAD_PAGE_LIMIT = "The limit must be a whole number from 1 to 100."
BAD_CURSOR = "That cursor isn't valid; use next_cursor from the last page."
BAD_STATUS = "The status must be one of: " + ", ".join(STATUSES) + "."
BAD_EVENT_ID = "Last-Event-ID must be a whole number."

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


# --- who is asking ---------------------------------------------------------------------------


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" and value.strip() else None


async def _authenticate(app: FastAPI, slug: str, bearer: str | None):
    """(employee, key), with the key's last use committed. Raises OutsideRefused."""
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


async def _caller(request: Request, slug: str) -> tuple[Employee, EmployeeKey]:
    app = request.app
    employee, key = await _authenticate(app, slug, _bearer(request))
    if not _rate_ok(app, key.id):
        raise OutsideRefused(429, TOO_FAST, RETRY_AFTER_S)
    return employee, key


async def _own_task(app: FastAPI, key: EmployeeKey, task_id: str) -> EmployeeTask:
    async with app.state.sessionmaker() as db:
        task = await db.scalar(
            select(EmployeeTask).where(EmployeeTask.id == task_id, EmployeeTask.key_id == key.id)
        )
    if task is None:
        raise OutsideRefused(404, TASK_NOT_FOUND)
    return task


# --- the request body ------------------------------------------------------------------------


async def _body(request: Request) -> dict[str, Any]:
    try:
        async with asyncio.timeout(BODY_TIMEOUT_S):
            raw = await _read_body(request, MAX_BODY)
    except _TooLarge:
        raise OutsideRefused(413, TOO_LARGE_MESSAGE) from None
    except TimeoutError:
        raise OutsideRefused(408, SLOW_BODY_MESSAGE) from None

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
    if any(name not in FIELDS for name in body):
        raise OutsideRefused(400, UNKNOWN_FIELD)
    return body


def _input(body: dict) -> str:
    value = body.get("input")
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_INPUT:
        raise OutsideRefused(422, BAD_INPUT)
    return value


def _data(body: dict) -> dict | None:
    value = body.get("data")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise OutsideRefused(422, BAD_DATA)
    if len(json.dumps(value, ensure_ascii=False).encode()) > MAX_DATA:
        raise OutsideRefused(422, BAD_DATA)
    return value


def _limits(body: dict) -> dict | None:
    value = body.get("limits")
    if value is None:
        return None
    if not isinstance(value, dict) or any(name not in LIMIT_FIELDS for name in value):
        raise OutsideRefused(422, BAD_LIMITS)
    for name, kind in LIMIT_FIELDS.items():
        given = value.get(name)
        if given is None:
            continue
        number = isinstance(given, int | float) and not isinstance(given, bool)
        if not number or given <= 0 or (kind is int and not isinstance(given, int)):
            raise OutsideRefused(422, BAD_LIMIT)
    return value


def _webhook(body: dict) -> str | None:
    value = body.get("webhook_url")
    if value is None:
        return None
    try:
        return check_url(value)
    except BadWebhookUrl:
        raise OutsideRefused(422, BAD_WEBHOOK_URL) from None


# --- checks before a task is made ------------------------------------------------------------


async def _check_can_start(app: FastAPI, employee: Employee, key: EmployeeKey) -> None:
    """Tasks an hour for this key, then the owner's spending limits (the agents' share
    included, as for the employee's own model calls)."""
    settings = app.state.settings
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as db:
        made = await db.scalar(
            select(func.count())
            .select_from(EmployeeTask)
            .where(
                EmployeeTask.key_id == key.id, EmployeeTask.created_at > now - timedelta(hours=1)
            )
        )
        if (made or 0) >= settings.outside_tasks_per_hour:
            raise OutsideRefused(429, TOO_FAST, RETRY_AFTER_S)
        user = await db.get(User, employee.owner_id)
        if user is None:
            raise OutsideRefused(404, NOT_FOUND)
        # Not stored: only its purpose and owner decide which limits apply.
        token = ModelToken(owner_id=employee.owner_id, purpose="employee")
        refusal = await spend_refusal(db, token, user, settings, now)
    if refusal is not None:  # the status the model gateway answers deployed agents with
        raise OutsideRefused(429, refusal.sentence)


async def _existing(app: FastAPI, key: EmployeeKey, idem: str | None) -> EmployeeTask | None:
    if idem is None:
        return None
    async with app.state.sessionmaker() as db:
        return await db.scalar(
            select(EmployeeTask).where(
                EmployeeTask.key_id == key.id, EmployeeTask.idempotency_key == idem
            )
        )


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
        idem = request.headers.get("idempotency-key") or None
        if idem is not None and len(idem) > MAX_IDEMPOTENCY_KEY:
            raise OutsideRefused(400, BAD_IDEMPOTENCY_KEY)
        body = await _body(request)
        input_, data, limits, webhook = _input(body), _data(body), _limits(body), _webhook(body)
        task = await _existing(app, key, idem)  # a retry gets its task back, never refused
        if task is None:
            await _check_can_start(app, employee, key)
            task = await ot.create_task(
                app,
                employee,
                key,
                input=input_,
                data=data,
                limits=limits,
                webhook_url=webhook,
                idempotency_key=idem,
            )
    except OutsideRefused as exc:
        return _refused(exc)
    return _json(await ot.view(app, task), 202)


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
        _employee, key = await _caller(request, slug)
        if status and status not in STATUSES:
            raise OutsideRefused(400, BAD_STATUS)
        try:
            size = int(limit)
        except ValueError:
            size = 0
        if not 1 <= size <= 100:
            raise OutsideRefused(400, BAD_PAGE_LIMIT)
        query = select(EmployeeTask).where(EmployeeTask.key_id == key.id)
        if status:
            query = query.where(EmployeeTask.status == status)
        async with app.state.sessionmaker() as db:
            if cursor:
                after = await db.scalar(
                    select(EmployeeTask.created_at).where(
                        EmployeeTask.id == cursor, EmployeeTask.key_id == key.id
                    )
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
                        query.order_by(
                            EmployeeTask.created_at.desc(), EmployeeTask.id.desc()
                        ).limit(size + 1)
                    )
                ).all()
            )
    except OutsideRefused as exc:
        return _refused(exc)
    page = rows[:size]
    next_cursor = page[-1].id if len(rows) > size else None
    return _json({"tasks": [await ot.view(app, t) for t in page], "next_cursor": next_cursor})


@router.get(PREFIX + "/v1/tasks/{task_id}")
async def get_task(slug: str, task_id: str, request: Request) -> Response:
    try:
        _employee, key = await _caller(request, slug)
        task = await _own_task(request.app, key, task_id)
    except OutsideRefused as exc:
        return _refused(exc)
    return _json(await ot.view(request.app, task))


@router.post(PREFIX + "/v1/tasks/{task_id}/cancel")
async def cancel_task(slug: str, task_id: str, request: Request) -> Response:
    app = request.app
    try:
        _employee, key = await _caller(request, slug)
        task = await ot.cancel(app, await _own_task(app, key, task_id))
    except OutsideRefused as exc:
        return _refused(exc)
    return _json(await ot.view(app, task))


@router.get(PREFIX + "/v1/tasks/{task_id}/events")
async def task_events(slug: str, task_id: str, request: Request) -> Response:
    app = request.app
    try:
        employee, key = await _caller(request, slug)
        task = await _own_task(app, key, task_id)
        raw = request.headers.get("last-event-id", "").strip()
        try:
            after = int(raw) if raw else 0
        except ValueError:
            raise OutsideRefused(400, BAD_EVENT_ID) from None
    except OutsideRefused as exc:
        return _refused(exc)
    release_key = _take(app.state.outside_key_streams, key.id, MAX_KEY_STREAMS)
    if release_key is None:
        return _error(429, STREAMS_FULL, RETRY_AFTER_S)
    release_employee = _take(app.state.outside_streams, employee.id, MAX_STREAMS)
    if release_employee is None:
        release_key()
        return _error(429, STREAMS_FULL, RETRY_AFTER_S)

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


@router.api_route(PREFIX + "/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def unknown(slug: str, path: str) -> Response:
    return _error(404, NOT_FOUND)
