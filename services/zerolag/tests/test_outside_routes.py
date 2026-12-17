"""Outside access, Task 7: the public tasks API at `/employees/<slug>/…`, keyed, no session."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import Script
from test_employees import _employee
from test_memory_jobs import FINAL, _owner
from test_outside_tasks import gate

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.config import Settings
from zerolag.employees.models import Employee
from zerolag.ids import new_id
from zerolag.outside import keys
from zerolag.outside import routes as outside_routes
from zerolag.outside import tasks as ot
from zerolag.outside.models import EmployeeTask

DBOS_DB = side_db("zerolag_dbos_test_outside_routes")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
BAD_KEY = "That key isn't valid."
NOT_FOUND = "That AI employee wasn't found."
TOO_FAST = "Too many requests for this key. Try again in a minute."
NO_TASK = "There's no task with that id."
BAD_WEBHOOK = "The webhook URL must be a public https address."


@pytest.fixture(scope="module", autouse=True)
def _fresh_dbos_database():
    async def drop() -> None:
        admin = make_url(TEST_DB_URL).set(database="postgres")
        engine = create_async_engine(admin, isolation_level="AUTOCOMMIT")
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{DBOS_DB}" WITH (FORCE)'))
        await engine.dispose()

    asyncio.run(drop())


@pytest.fixture
def settings(settings: Settings, tmp_path) -> Settings:
    return settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "dbos_database_url": DBOS_URL.render_as_string(hide_password=False),
            "knowledge_dir": tmp_path / "k",
        }
    )


@pytest_asyncio.fixture
async def running_app(app) -> AsyncIterator:
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()


async def _new_key(app, employee: Employee, name: str = "Zapier"):
    async with app.state.sessionmaker() as db:
        key, plaintext = await keys.create_key(db, employee.owner_id, employee.project_id, name)
        await db.commit()
    return key, plaintext


@pytest_asyncio.fixture
async def outside_employee_key(app):
    """(employee, key row, the key's plaintext)."""
    owner, _ = await _owner(app)
    employee = await _employee(app, owner)
    async with app.state.sessionmaker() as db:
        await keys.enable(db, owner, employee.project_id, app.state.settings)
        await db.commit()
        employee = await keys.owned_employee(db, owner, employee.project_id)
    key, plaintext = await _new_key(app, employee)
    return employee, key, plaintext


@pytest.fixture
def settings_low_limits(app):
    app.state.settings = app.state.settings.model_copy(
        update={"outside_requests_per_minute": 3, "outside_tasks_per_hour": 2}
    )
    return app.state.settings


@pytest.fixture
def fast_streams(monkeypatch):
    monkeypatch.setattr(outside_routes, "POLL_S", 0.05)
    monkeypatch.setattr(outside_routes, "REAUTH_S", 0.2)


def _auth(plaintext: str) -> dict:
    return {"Authorization": f"Bearer {plaintext}"}


def _base(employee: Employee) -> str:
    return f"/employees/{employee.slug}"


def _assert_public_headers(r: httpx.Response) -> None:
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "no-referrer"


async def _until(client, url: str, headers: dict, *statuses: str, timeout: float = 15.0) -> dict:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        view = (await client.get(url, headers=headers)).json()
        if view["status"] in statuses:
            return view
        assert loop.time() < end, f"task is {view['status']}"
        await asyncio.sleep(0.05)


def _sse(body: str) -> list[tuple[int, str, dict]]:
    out = []
    for block in body.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if not line.startswith(":")
        )
        if "id" in fields:
            out.append((int(fields["id"]), fields["event"], json.loads(fields["data"])))
    return out


async def _queued_rows(app, employee, key, n: int, age: timedelta = timedelta(0)) -> None:
    sealed = jobs.seal({"input": "x", "data": None}, app.state.settings)
    async with app.state.sessionmaker() as db:
        for _ in range(n):
            db.add(
                EmployeeTask(
                    id=new_id("etk"),
                    employee_id=employee.id,
                    owner_id=employee.owner_id,
                    key_id=key.id,
                    input_json=sealed,
                    limits_json=ot.task_limits(None, app.state.settings),
                    created_at=datetime.now(UTC) - age,
                )
            )
        await db.commit()


async def test_start_get_and_list_a_task_over_rest(client, running_app, outside_employee_key):
    app = running_app
    employee, _key, plaintext = outside_employee_key
    h = _auth(plaintext)
    base = _base(employee)
    Script(app, [FINAL], [FINAL])
    r = await client.post(f"{base}/v1/tasks", json={"input": "Sort the new leads."}, headers=h)
    assert r.status_code == 202, r.text
    _assert_public_headers(r)
    first = r.json()
    assert first["id"].startswith("etk_") and first["status"] in ("queued", "running", "succeeded")
    done = await _until(client, f"{base}/v1/tasks/{first['id']}", h, "succeeded")
    assert done["result"] == {"text": "Done.", "data": None}
    second = (
        await client.post(f"{base}/v1/tasks", json={"input": "And the old ones."}, headers=h)
    ).json()
    await _until(client, f"{base}/v1/tasks/{second['id']}", h, "succeeded")

    r = await client.get(f"{base}/v1/tasks", headers=h)
    assert r.status_code == 200
    _assert_public_headers(r)
    listed = r.json()
    assert [t["id"] for t in listed["tasks"]] == [second["id"], first["id"]]  # newest first
    assert listed["next_cursor"] is None
    page = (await client.get(f"{base}/v1/tasks?limit=1", headers=h)).json()
    assert [t["id"] for t in page["tasks"]] == [second["id"]] and page["next_cursor"]
    rest = (
        await client.get(f"{base}/v1/tasks?limit=1&cursor={page['next_cursor']}", headers=h)
    ).json()
    assert [t["id"] for t in rest["tasks"]] == [first["id"]]
    none = (await client.get(f"{base}/v1/tasks?status=queued", headers=h)).json()
    assert none["tasks"] == []
    for bad in ("limit=0", "limit=101", "limit=x", "status=nope", "cursor=etk_nope"):
        r = await client.get(f"{base}/v1/tasks?{bad}", headers=h)
        assert r.status_code == 400, bad

    # A second key sees none of the first key's tasks.
    _other, other_plain = await _new_key(app, employee, "Make")
    oh = _auth(other_plain)
    assert (await client.get(f"{base}/v1/tasks", headers=oh)).json()["tasks"] == []
    r = await client.get(f"{base}/v1/tasks/{first['id']}", headers=oh)
    assert (r.status_code, r.json()) == (404, {"detail": NO_TASK})
    r = await client.post(f"{base}/v1/tasks/{first['id']}/cancel", headers=oh)
    assert r.status_code == 404
    r = await client.get(f"{base}/v1/tasks/{first['id']}/events", headers=oh)
    assert r.status_code == 404


async def test_every_route_but_health_needs_the_key(client, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    base = _base(employee)
    r = await client.get(f"{base}/health")
    assert (r.status_code, r.json()) == (200, {"ok": True})
    _assert_public_headers(r)
    routes = [
        ("POST", f"{base}/v1/tasks", {"input": "hi"}),
        ("GET", f"{base}/v1/tasks", None),
        ("GET", f"{base}/v1/tasks/etk_x", None),
        ("GET", f"{base}/v1/tasks/etk_x/events", None),
        ("POST", f"{base}/v1/tasks/etk_x/cancel", None),
    ]
    for bearer in (None, "Bearer nope", "Bearer zle_wrong", f"Basic {plaintext}", plaintext):
        headers = {"Authorization": bearer} if bearer else {}
        for method, url, body in routes:
            r = await client.request(method, url, json=body, headers=headers)
            assert (r.status_code, r.json()) == (401, {"detail": BAD_KEY}), (bearer, url)
            assert r.headers["www-authenticate"] == "Bearer"
            _assert_public_headers(r)
    for slug in ("nobody", "Bad_Slug", "-x"):
        r = await client.get(f"/employees/{slug}/health")
        assert (r.status_code, r.json()) == (404, {"detail": NOT_FOUND})
        r = await client.get(f"/employees/{slug}/v1/tasks", headers=_auth(plaintext))
        assert (r.status_code, r.json()) == (404, {"detail": NOT_FOUND})
    r = await client.get(f"{base}/v1/nothing", headers=_auth(plaintext))
    assert (r.status_code, r.json()) == (404, {"detail": NOT_FOUND})


async def test_a_key_revoked_mid_stream_closes_the_stream_and_401s_after(
    client, running_app, outside_employee_key, fast_streams
):
    app = running_app
    employee, key, plaintext = outside_employee_key
    h = _auth(plaintext)
    base = _base(employee)
    opened = gate(app, [FINAL])
    try:
        task = (await client.post(f"{base}/v1/tasks", json={"input": "Wait."}, headers=h)).json()
        url = f"{base}/v1/tasks/{task['id']}/events"
        stream = asyncio.create_task(client.get(url, headers=h))
        await asyncio.sleep(0.3)
        assert not stream.done()  # open: the task is still running
        assert app.state.outside_streams == {employee.id: 1}
        assert app.state.outside_key_streams == {key.id: 1}
        async with app.state.sessionmaker() as db:
            await keys.revoke_key(
                db, employee.owner_id, employee.project_id, key.id, app.state.settings
            )
            await db.commit()
        r = await asyncio.wait_for(stream, 5)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        assert "no-store" in r.headers["cache-control"]
        events = _sse(r.text)
        assert [e[1] for e in events][:1] == ["status"] and events[0][2]["status"] == "queued"
        assert all(e[2].get("status") not in ot.ENDED for e in events)
        assert app.state.outside_streams == {} and app.state.outside_key_streams == {}
        r = await client.get(f"{base}/v1/tasks/{task['id']}", headers=h)
        assert (r.status_code, r.json()) == (401, {"detail": BAD_KEY})
    finally:
        opened.set()  # never leave the job held: shutdown would wait on it


async def test_events_resume_after_last_event_id(
    client, running_app, outside_employee_key, fast_streams
):
    app = running_app
    employee, _key, plaintext = outside_employee_key
    h = _auth(plaintext)
    base = _base(employee)
    Script(app, [FINAL])
    task = (await client.post(f"{base}/v1/tasks", json={"input": "Go."}, headers=h)).json()
    url = f"{base}/v1/tasks/{task['id']}/events"
    r = await asyncio.wait_for(client.get(url, headers=h), 15)  # closes after the end event
    assert r.status_code == 200
    _assert_public_headers(r)
    events = _sse(r.text)
    assert [e[0] for e in events] == list(range(1, len(events) + 1))
    assert events[0][2]["status"] == "queued" and events[-1][2]["status"] == "succeeded"
    again = _sse((await client.get(url, headers=h | {"Last-Event-ID": "1"})).text)
    assert again == events[1:]
    last = str(events[-1][0])
    assert _sse((await client.get(url, headers=h | {"Last-Event-ID": last})).text) == []
    r = await client.get(url, headers=h | {"Last-Event-ID": "x"})
    assert r.status_code == 400


async def test_streams_are_capped_per_key_and_per_employee(client, outside_employee_key):
    app = client._transport.app
    employee, key, plaintext = outside_employee_key
    base = _base(employee)
    await _queued_rows(app, employee, key, 1)
    task = (await client.get(f"{base}/v1/tasks", headers=_auth(plaintext))).json()["tasks"][0]
    url = f"{base}/v1/tasks/{task['id']}/events"

    # One key holds at most 5 of the employee's 20.
    app.state.outside_key_streams[key.id] = outside_routes.MAX_KEY_STREAMS
    r = await client.get(url, headers=_auth(plaintext))
    assert (r.status_code, r.json()) == (429, {"detail": outside_routes.STREAMS_FULL})
    assert r.headers["retry-after"] == "60"
    assert app.state.outside_streams == {}  # the refusal took no employee slot
    # Another key still gets a stream (its task has ended, so the stream closes at once).
    other, other_plain = await _new_key(app, employee, "Other")
    await _queued_rows(app, employee, other, 1)
    oh = _auth(other_plain)
    mine = (await client.get(f"{base}/v1/tasks", headers=oh)).json()["tasks"][0]["id"]
    assert (await client.post(f"{base}/v1/tasks/{mine}/cancel", headers=oh)).status_code == 200
    r = await client.get(f"{base}/v1/tasks/{mine}/events", headers=oh)
    assert r.status_code == 200 and _sse(r.text)[-1][2]["status"] == "cancelled"
    assert other.id not in app.state.outside_key_streams and app.state.outside_streams == {}

    # The employee's 20 are full: refused, and the key's slot is given back.
    app.state.outside_key_streams.clear()
    app.state.outside_streams[employee.id] = outside_routes.MAX_STREAMS
    r = await client.get(url, headers=_auth(plaintext))
    assert (r.status_code, r.json()) == (429, {"detail": outside_routes.STREAMS_FULL})
    assert r.headers["retry-after"] == "60"
    assert app.state.outside_streams[employee.id] == outside_routes.MAX_STREAMS
    assert app.state.outside_key_streams == {}


async def test_a_key_opens_only_its_own_employee(client, outside_employee_key):
    app = client._transport.app
    employee_a, key_a, plaintext_a = outside_employee_key
    owner, _ = await _owner(app, email="other-owner@example.com")
    employee_b = await _employee(app, owner)
    async with app.state.sessionmaker() as db:
        employee_b = await keys.enable(db, owner, employee_b.project_id, app.state.settings)
        await db.commit()
    key_b, _plaintext_b = await _new_key(app, employee_b)
    await _queued_rows(app, employee_b, key_b, 1)
    async with app.state.sessionmaker() as db:
        task_b = await db.scalar(select(EmployeeTask.id).where(EmployeeTask.key_id == key_b.id))
    base_b = _base(employee_b)
    h = _auth(plaintext_a)
    for method, url, body in (
        ("POST", f"{base_b}/v1/tasks", {"input": "hi"}),
        ("GET", f"{base_b}/v1/tasks", None),
        ("GET", f"{base_b}/v1/tasks/{task_b}", None),
        ("GET", f"{base_b}/v1/tasks/{task_b}/events", None),
        ("POST", f"{base_b}/v1/tasks/{task_b}/cancel", None),
    ):
        r = await client.request(method, url, json=body, headers=h)
        assert (r.status_code, r.json()) == (401, {"detail": BAD_KEY}), url
    async with app.state.sessionmaker() as db:
        made = await db.scalar(
            select(func.count()).select_from(EmployeeTask).where(EmployeeTask.key_id == key_a.id)
        )
        status_b = await db.scalar(select(EmployeeTask.status).where(EmployeeTask.id == task_b))
    assert made == 0 and status_b == "queued"
    assert employee_a.id not in app.state.outside_streams


async def test_rate_limits_answer_429_with_retry_after(
    client, settings_low_limits, outside_employee_key
):
    app = client._transport.app
    employee, _key, plaintext = outside_employee_key
    base = _base(employee)
    h = _auth(plaintext)
    for _ in range(3):
        assert (await client.get(f"{base}/v1/tasks", headers=h)).status_code == 200
    r = await client.get(f"{base}/v1/tasks", headers=h)
    assert (r.status_code, r.json()) == (429, {"detail": TOO_FAST})
    assert r.headers["retry-after"] == "60"
    _assert_public_headers(r)

    # Tasks an hour, counted per key.
    hourly, hourly_plain = await _new_key(app, employee, "Hourly")
    await _queued_rows(app, employee, hourly, 2)
    r = await client.post(
        f"{base}/v1/tasks", json={"input": "one more"}, headers=_auth(hourly_plain)
    )
    assert (r.status_code, r.json()) == (429, {"detail": TOO_FAST})
    assert r.headers["retry-after"] == "60"

    # The queue: full at 50 waiting tasks.
    queue, queue_plain = await _new_key(app, employee, "Queue")
    await _queued_rows(app, employee, queue, ot.MAX_QUEUED, age=timedelta(hours=2))
    r = await client.post(
        f"{base}/v1/tasks", json={"input": "one more"}, headers=_auth(queue_plain)
    )
    assert (r.status_code, r.json()) == (429, {"detail": ot.QUEUE_FULL})
    assert r.headers["retry-after"] == "60"


async def test_the_daily_cap_refuses_new_tasks(client, outside_employee_key):
    app = client._transport.app
    employee, _key, plaintext = outside_employee_key
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(User).where(User.id == employee.owner_id).values(daily_cap_usd=Decimal(0))
        )
        await db.commit()
    r = await client.post(
        f"{_base(employee)}/v1/tasks", json={"input": "hi"}, headers=_auth(plaintext)
    )
    assert r.status_code == 429
    assert r.json()["detail"].startswith("You've reached your daily spending limit of $0.00.")


async def test_bodies_over_1mb_and_input_over_8000_are_refused(client, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    url = f"{_base(employee)}/v1/tasks"
    h = _auth(plaintext)
    r = await client.post(url, content=b"{" + b" " * (1024 * 1024) + b"}", headers=h)
    assert (r.status_code, r.json()) == (413, {"detail": "The request body is larger than 1 MB."})
    _assert_public_headers(r)
    for raw in (b"not json", b"[1]", b'{"input": NaN}'):
        r = await client.post(url, content=raw, headers=h | {"Content-Type": "application/json"})
        assert r.status_code == 400, raw
    bad_bodies = [
        {"input": "x" * 8001},
        {"input": ""},
        {"input": "   "},
        {"input": 5},
        {},
        {"input": "hi", "data": [1]},
        {"input": "hi", "data": {"x": "y" * (256 * 1024)}},
        {"input": "hi", "limits": {"max_steps": 0}},
        {"input": "hi", "limits": {"max_usd": "1"}},
        {"input": "hi", "limits": {"max_minutes": True}},
        {"input": "hi", "limits": {"max_steps": 1.5}},
        {"input": "hi", "limits": {"other": 1}},
        {"input": "hi", "limits": [1]},
    ]
    for body in bad_bodies:
        r = await client.post(url, json=body, headers=h)
        assert r.status_code == 422, (body, r.text)
    r = await client.post(url, json={"input": "hi", "extra": 1}, headers=h)
    assert r.status_code == 400
    for hook in (
        "http://hooks.example.com/z",
        "https://127.0.0.1/z",
        "https://10.0.0.1/z",
        "https://localhost/z",
        "https://user:pw@hooks.example.com/z",
        "https://hooks.example.com:8443/z",
        "https://",
        "https://hooks.example.com/" + "z" * 2000,
        5,
    ):
        r = await client.post(url, json={"input": "hi", "webhook_url": hook}, headers=h)
        assert (r.status_code, r.json()) == (422, {"detail": BAD_WEBHOOK}), hook
    r = await client.post(url, json={"input": "hi"}, headers=h | {"Idempotency-Key": "k" * 201})
    assert r.status_code == 400

    ok = {"input": "x" * 8000, "data": {"lead": 7}, "limits": {"max_steps": 3}}
    ok["webhook_url"] = "https://hooks.example.com:443/z"
    r = await client.post(url, json=ok, headers=h | {"Idempotency-Key": "k" * 200})
    assert r.status_code == 202, r.text
    again = await client.post(url, json=ok, headers=h | {"Idempotency-Key": "k" * 200})
    assert again.status_code == 202 and again.json()["id"] == r.json()["id"]


async def test_errors_never_echo_the_key_or_internal_ids(client, outside_employee_key):
    app = client._transport.app
    employee, key, plaintext = outside_employee_key
    other, other_plain = await _new_key(app, employee, "Other")
    await _queued_rows(app, employee, other, 1)
    other_task = (
        await client.get(f"{_base(employee)}/v1/tasks", headers=_auth(other_plain))
    ).json()["tasks"][0]["id"]
    base = _base(employee)
    wrong = plaintext[:-2] + "xx"
    secret_words = [plaintext, other_plain, wrong, key.id, other.id, employee.id]
    secret_words += [employee.owner_id, employee.project_id, "hooks.example.com"]
    replies = [
        await client.get(f"{base}/v1/tasks", headers=_auth(wrong)),
        await client.get(f"{base}/v1/tasks/{other_task}", headers=_auth(plaintext)),
        await client.post(f"{base}/v1/tasks/{other_task}/cancel", headers=_auth(plaintext)),
        await client.post(
            f"{base}/v1/tasks",
            json={"input": "hi", "webhook_url": "https://user:pw@hooks.example.com/"},
            headers=_auth(plaintext),
        ),
        await client.post(f"{base}/v1/tasks", json={"input": 5}, headers=_auth(plaintext)),
        await client.post(
            f"{base}/v1/tasks", json={"input": "hi", plaintext: 1}, headers=_auth(plaintext)
        ),
        await client.get(f"{base}/v1/tasks?cursor={other_task}", headers=_auth(plaintext)),
    ]
    for r in replies:
        assert r.status_code >= 400
        assert set(r.json()) == {"detail"}
        for word in secret_words:
            assert word not in r.text, (word, r.text)
        assert other_task not in r.text


async def test_a_paused_employee_answers_409(client, outside_employee_key):
    app = client._transport.app
    employee, _key, plaintext = outside_employee_key
    async with app.state.sessionmaker() as db:
        await db.execute(update(Employee).where(Employee.id == employee.id).values(status="paused"))
        await db.commit()
    base = _base(employee)
    for method, url in (("POST", f"{base}/v1/tasks"), ("GET", f"{base}/v1/tasks")):
        r = await client.request(method, url, json={"input": "hi"}, headers=_auth(plaintext))
        assert (r.status_code, r.json()) == (409, {"detail": "This AI employee is paused."})
    assert (await client.get(f"{base}/health")).status_code == 200


async def test_disabling_outside_access_answers_404(client, outside_employee_key):
    app = client._transport.app
    employee, _key, plaintext = outside_employee_key
    async with app.state.sessionmaker() as db:
        await keys.disable(db, employee.owner_id, employee.project_id, app.state.settings)
        await db.commit()
    base = _base(employee)
    for method, url in (
        ("GET", f"{base}/health"),
        ("POST", f"{base}/v1/tasks"),
        ("GET", f"{base}/v1/tasks"),
        ("GET", f"{base}/v1/tasks/etk_x/events"),
    ):
        r = await client.request(method, url, json={"input": "hi"}, headers=_auth(plaintext))
        assert (r.status_code, r.json()) == (404, {"detail": NOT_FOUND}), url
        _assert_public_headers(r)


def test_check_url_accepts_only_public_https_on_443():
    from zerolag.outside.webhooks import BadWebhookUrl, check_url

    assert check_url("https://hooks.example.com/z") == "https://hooks.example.com/z"
    assert check_url("https://8.8.8.8/z") == "https://8.8.8.8/z"
    for bad in ("https://[::1]/z", "https://169.254.169.254/", "https://x.internal/"):
        with pytest.raises(BadWebhookUrl):
            check_url(bad)


async def test_cancel_a_queued_task(client, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    h = _auth(plaintext)
    base = _base(employee)
    task = (await client.post(f"{base}/v1/tasks", json={"input": "hi"}, headers=h)).json()
    assert task["status"] == "queued"  # the job runtime isn't running here
    r = await client.post(f"{base}/v1/tasks/{task['id']}/cancel", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    _assert_public_headers(r)
    again = await client.post(f"{base}/v1/tasks/{task['id']}/cancel", headers=h)
    assert again.status_code == 200 and again.json()["status"] == "cancelled"
