"""Outside access plan 3, Task 2: personal tokens (`zlp_…`) and tasks a token starts."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from test_employees import _employee

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.config import Settings
from zerolag.employees.models import Employee
from zerolag.ids import new_id
from zerolag.outside import keys, permissions, tokens
from zerolag.outside import tasks as ot
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import EmployeeTask, PersonalToken, WebhookDelivery
from zerolag.proxy.tokens import hash_token

PW = "correct horse battery"
URL = "/api/personal-tokens"
NOT_YOURS = "Choose agents you own or that are shared with you."
BAD_TOKEN = "That token isn't valid."
NOT_FOUND = "That token wasn't found."
TOKEN_REVOKED = "This task was cancelled because its token was revoked."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _signed_in(app, email: str) -> httpx.AsyncClient:
    c = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Content-Type": "application/json"},
    )
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code < 300, r.text
    return c


async def _user_id(app, email: str) -> str:
    async with app.state.sessionmaker() as db:
        return await db.scalar(select(User.id).where(User.email == email))


@pytest_asyncio.fixture
async def owner(app) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """(client signed in as the owner, the owner's id)."""
    c = await _signed_in(app, "owner@example.com")
    yield c, await _user_id(app, "owner@example.com")
    await c.aclose()


@pytest_asyncio.fixture
async def two_owners(app):
    """((client A, A's employee), (client B, B's employee))."""
    a = await _signed_in(app, "a@example.com")
    b = await _signed_in(app, "b@example.com")
    emp_a = await _employee(app, await _user_id(app, "a@example.com"))
    emp_b = await _employee(app, await _user_id(app, "b@example.com"))
    yield (a, emp_a), (b, emp_b)
    await a.aclose()
    await b.aclose()


def _body() -> dict:
    return {"name": "Claude Code", "permissions": ["use"], "all_agents": True}


def _iso_in(days: float) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s)


async def _make(app, owner_id: str, **over) -> tuple[PersonalToken, str]:
    args = {
        "name": "Laptop",
        "permissions": ["read", "use"],  # `use` alone no longer implies `read`
        "all_agents": True,
        "project_ids": [],
        "daily_cap_usd": Decimal("10.00"),
        "confirm_risky": True,
        "expires_at": datetime.now(UTC) + timedelta(days=30),
        **over,
    }
    async with app.state.sessionmaker() as db:
        token, plaintext = await tokens.create(db, owner_id, **args)
        await db.commit()
    return token, plaintext


async def _auth(app, bearer: str | None, now: datetime | None = None) -> PersonalToken:
    async with app.state.sessionmaker() as db:
        token = await tokens.authenticate(db, bearer, now or datetime.now(UTC))
        await db.commit()
        return token


async def test_a_token_is_shown_once_stored_hashed_and_expires(app, owner):
    c, owner_id = owner
    r = await c.post(URL, json=_body())
    assert r.status_code == 201, r.text
    body = r.json()
    plaintext = body["plaintext"]
    assert plaintext.startswith("zlp_") and len(plaintext) > 40
    made = body["token"]
    assert made["id"].startswith("ptk")
    assert made["name"] == "Claude Code"
    assert made["all_agents"] is True and made["permissions"] == ["use"]
    expires = _parse(made["expires_at"])
    assert abs(expires - (datetime.now(UTC) + timedelta(days=90))) < timedelta(minutes=1)
    async with app.state.sessionmaker() as db:
        row = await db.get(PersonalToken, made["id"])
    assert row.token_hash == hash_token(plaintext) and row.owner_id == owner_id
    page = (await c.get(URL)).json()
    assert page["base_url"] == app.state.settings.public_base_url.rstrip("/")
    listed = page["tokens"]
    assert [t["id"] for t in listed] == [made["id"]]
    assert plaintext not in str(listed) and row.token_hash not in str(listed)
    assert "plaintext" not in listed[0] and "token_hash" not in listed[0]

    r = await c.post(
        URL, json={**_body(), "expires_in_days": 30, "permissions": ["use", "delegate"]}
    )
    assert r.status_code == 201, r.text
    expires = _parse(r.json()["token"]["expires_at"])
    assert abs(expires - (datetime.now(UTC) + timedelta(days=30))) < timedelta(minutes=1)
    assert r.json()["token"]["permissions"] == ["use", "delegate"]
    when = _iso_in(200)
    r = await c.post(URL, json={**_body(), "expires_at": when})
    assert r.status_code == 201, r.text
    assert abs(_parse(r.json()["token"]["expires_at"]) - _parse(when)) < timedelta(seconds=1)

    # The name: one line, 1-60 characters, cleaned like a key's name.
    r = await c.post(URL, json={**_body(), "name": "  My\nlaptop  "})
    assert r.status_code == 201 and r.json()["token"]["name"] == "My laptop"
    for bad in ("", "   ", "x" * 61):
        r = await c.post(URL, json={**_body(), "name": bad})
        assert r.status_code == 422 and isinstance(r.json()["detail"], str), bad
    assert (await c.delete(f"{URL}/{made['id']}")).status_code == 204
    assert made["id"] not in [t["id"] for t in (await c.get(URL)).json()["tokens"]]


async def test_expiry_must_be_future_and_within_a_year(app, owner):
    c, _ = owner
    refused = [
        {"expires_at": _iso_in(-1)},
        {"expires_at": _iso_in(366)},
        {"expires_in_days": 45},
        {"expires_in_days": 0},
        {"expires_in_days": 30, "expires_at": _iso_in(10)},
    ]
    for extra in refused:
        r = await c.post(URL, json={**_body(), **extra})
        assert r.status_code == 422, extra
        detail = r.json()["detail"]
        assert isinstance(detail, str) and detail.endswith("."), extra
    assert (await c.get(URL)).json()["tokens"] == []
    r = await c.post(URL, json={**_body(), "expires_at": _iso_in(364)})
    assert r.status_code == 201, r.text
    a_date = (datetime.now(UTC) + timedelta(days=9)).date().isoformat()
    r = await c.post(URL, json={**_body(), "expires_at": a_date})
    assert r.status_code == 201, r.text
    _, owner_id = owner
    for when in (datetime.now(UTC) - timedelta(seconds=1), datetime.now(UTC) + timedelta(days=366)):
        with pytest.raises(OutsideRefused) as refused_:
            await _make(app, owner_id, expires_at=when)
        assert refused_.value.status == 422


async def test_scope_takes_only_the_owners_employees(app, two_owners):
    (a, emp_a), (_b, emp_b) = two_owners
    for ids in ([emp_b.project_id], [emp_a.project_id, emp_b.project_id], ["prj_nope"], [emp_a.id]):
        r = await a.post(URL, json={**_body(), "all_agents": False, "project_ids": ids})
        assert r.status_code == 422, ids
        assert r.json()["detail"] == NOT_YOURS
    r = await a.post(URL, json={**_body(), "all_agents": False, "project_ids": [emp_a.project_id]})
    assert r.status_code == 201, r.text
    assert r.json()["token"]["project_ids"] == [emp_a.project_id]
    chosen = r.json()["plaintext"]
    r = await a.post(URL, json=_body())
    every = r.json()["plaintext"]
    # A second employee of A's, paused and without outside access: still reachable by "all".
    owner_a = emp_a.owner_id
    second = await _employee(app, owner_a)
    async with app.state.sessionmaker() as db:
        row = await db.get(Employee, second.id)
        row.status = "paused"
        await db.commit()
    async with app.state.sessionmaker() as db:
        token = await tokens.authenticate(db, chosen, datetime.now(UTC))
        assert [e.id for e in await tokens.reachable(db, token)] == [emp_a.id]
        token = await tokens.authenticate(db, every, datetime.now(UTC))
        assert {e.id for e in await tokens.reachable(db, token)} == {emp_a.id, second.id}
        assert emp_a.outside_enabled is False  # a token doesn't need the switch


async def test_an_expired_or_revoked_token_is_refused(app, owner):
    _, owner_id = owner
    token, plaintext = await _make(app, owner_id)
    ok = await _auth(app, plaintext)
    assert ok.id == token.id
    first_used = ok.last_used_at
    assert first_used is not None
    ok = await _auth(app, plaintext, datetime.now(UTC) + timedelta(seconds=20))
    assert ok.last_used_at == first_used  # at most once a minute
    later = datetime.now(UTC) + timedelta(minutes=2)
    assert (await _auth(app, plaintext, later)).last_used_at == later

    key_like = "zle_" + plaintext.removeprefix("zlp_")
    unknown = "zlp_" + "x" * 43
    expired_at = token.expires_at + timedelta(seconds=1)
    for bearer, now in (
        (None, None),
        ("", None),
        ("nonsense", None),
        (key_like, None),
        (unknown, None),
        (plaintext, expired_at),
    ):
        with pytest.raises(OutsideRefused) as refused:
            await _auth(app, bearer, now)
        assert (refused.value.status, refused.value.sentence) == (401, BAD_TOKEN)
        assert plaintext not in refused.value.sentence

    async with app.state.sessionmaker() as db:
        await tokens.revoke(db, app.state.settings, owner_id, token.id)
        await db.commit()
    with pytest.raises(OutsideRefused) as refused:
        await _auth(app, plaintext)
    assert (refused.value.status, refused.value.sentence) == (401, BAD_TOKEN)
    async with app.state.sessionmaker() as db:
        with pytest.raises(OutsideRefused) as refused:
            await tokens.revoke(db, app.state.settings, "someone-else", token.id)
    assert (refused.value.status, refused.value.sentence) == (404, NOT_FOUND)


async def _task(app, owner_id: str, *, employee_id=None, key_id=None, token_id=None, **over):
    async with app.state.sessionmaker() as db:
        row = EmployeeTask(
            id=new_id("etk"),
            owner_id=owner_id,
            employee_id=employee_id,
            key_id=key_id,
            token_id=token_id,
            input_json=jobs.seal({"input": "Do it.", "data": None}, app.state.settings),
            limits_json={},
            **over,
        )
        db.add(row)
        await db.commit()
        return row


async def _status(app, task_id: str) -> EmployeeTask:
    async with app.state.sessionmaker() as db:
        return await db.get(EmployeeTask, task_id)


async def test_revoking_cancels_queued_tasks(app, owner):
    c, owner_id = owner
    employee = await _employee(app, owner_id)
    async with app.state.sessionmaker() as db:
        await keys.enable(db, owner_id, employee.project_id, app.state.settings)
        await db.commit()
    async with app.state.sessionmaker() as db:
        key, _ = await keys.create_key(db, owner_id, employee.project_id, "Zapier")
        await db.commit()
    token, _ = await _make(app, owner_id)
    other, _ = await _make(app, owner_id, name="Other")
    hook = "https://hooks.example.com/x"
    mine = await _task(app, owner_id, employee_id=employee.id, token_id=token.id, webhook_url=hook)
    delegate = await _task(app, owner_id, token_id=token.id)  # a Delegate task: no employee
    running = await _task(
        app, owner_id, employee_id=employee.id, token_id=token.id, status="running"
    )
    kept = await _task(app, owner_id, employee_id=employee.id, token_id=other.id)
    keyed = await _task(app, owner_id, employee_id=employee.id, key_id=key.id)

    # The owner's views of key tasks still work with token task rows beside them.
    r = await c.get(f"/api/employees/{employee.project_id}/outside")
    assert r.status_code == 200, r.text
    assert (await c.get(f"/api/employees/{employee.id}")).status_code == 200

    r = await c.delete(f"{URL}/{token.id}")
    assert r.status_code == 204
    for t in (mine, delegate):
        row = await _status(app, t.id)
        assert row.status == "cancelled"
        assert jobs.unseal(row.result_json, app.state.settings)["error"] == TOKEN_REVOKED
    assert ot.TOKEN_REVOKED == TOKEN_REVOKED
    assert (await _status(app, running.id)).status == "running"  # running tasks carry on
    assert (await _status(app, kept.id)).status == "queued"  # another token's task waits on
    assert (await _status(app, keyed.id)).status == "queued"
    async with app.state.sessionmaker() as db:
        sent = await db.scalars(select(WebhookDelivery))
        assert list(sent) == []  # no webhook
    assert (await c.delete(f"{URL}/{token.id}")).status_code == 204  # again: still fine

    # Turning outside access off ends the key's queued tasks, never a token's.
    async with app.state.sessionmaker() as db:
        await keys.disable(db, owner_id, employee.project_id, app.state.settings)
        await db.commit()
    assert (await _status(app, keyed.id)).status == "cancelled"
    assert (await _status(app, kept.id)).status == "queued"
    await ot.drain(app, datetime.now(UTC))  # the queue isn't upset by token rows


async def test_a_task_row_needs_exactly_one_of_key_or_token(app, owner):
    _, owner_id = owner
    employee = await _employee(app, owner_id)
    async with app.state.sessionmaker() as db:
        await keys.enable(db, owner_id, employee.project_id, app.state.settings)
        await db.commit()
    async with app.state.sessionmaker() as db:
        key, _ = await keys.create_key(db, owner_id, employee.project_id, "Zapier")
        await db.commit()
    token, _ = await _make(app, owner_id)
    await _task(app, owner_id, employee_id=employee.id, key_id=key.id)
    await _task(app, owner_id, employee_id=employee.id, token_id=token.id)
    await _task(app, owner_id, token_id=token.id)  # Delegate
    for bad in (
        {"employee_id": employee.id, "key_id": key.id, "token_id": token.id},
        {"employee_id": employee.id},
        {"key_id": key.id},  # a key task always has its employee
        {},
    ):
        with pytest.raises(IntegrityError):
            await _task(app, owner_id, **bad)
    # One idempotency key per token, as per key.
    await _task(app, owner_id, token_id=token.id, idempotency_key="k1")
    await _task(app, owner_id, employee_id=employee.id, key_id=key.id, idempotency_key="k1")
    with pytest.raises(IntegrityError):
        await _task(app, owner_id, token_id=token.id, idempotency_key="k1")


async def test_another_owner_gets_404_on_every_token_route(app, two_owners):
    (a, _emp_a), (b, _emp_b) = two_owners
    r = await a.post(URL, json=_body())
    made = r.json()["token"]
    assert (await b.get(URL)).json()["tokens"] == []
    r = await b.delete(f"{URL}/{made['id']}")
    assert r.status_code == 404 and r.json()["detail"] == NOT_FOUND
    assert [t["id"] for t in (await a.get(URL)).json()["tokens"]] == [made["id"]]
    await _auth(app, (await a.post(URL, json=_body())).json()["plaintext"])  # A's still work
    async with app.state.sessionmaker() as db:
        row = await db.get(PersonalToken, made["id"])
    assert row.revoked_at is None


async def test_a_token_names_at_most_200_agents_and_only_offered_permissions(app, owner):
    c, owner_id = owner
    base = {**_body(), "all_agents": False}
    employee = await _employee(app, owner_id)
    r = await c.post(URL, json={**base, "project_ids": [employee.project_id] * 201})
    assert r.status_code == 422
    assert r.json()["detail"] == tokens.TOO_MANY_AGENTS
    r = await c.post(URL, json={**base, "project_ids": [employee.project_id] * 200})
    assert r.status_code == 201 and r.json()["token"]["project_ids"] == [employee.project_id]
    assert r.json()["token"]["daily_cap_usd"] == "10.00"
    assert r.json()["token"]["confirm_risky"] is True
    r = await c.post(URL, json={**base, "permissions": ["approve"]})  # only with use
    assert r.status_code == 422 and r.json()["detail"] == permissions.BAD_PERMISSIONS
    r = await c.post(URL, json={**base, "permissions": ["use", "approve"]})
    assert r.status_code == 201 and r.json()["token"]["permissions"] == ["use", "approve"]
    r = await c.post(URL, json={**base, "permissions": ["delegate"]})  # Delegate alone is fine
    assert r.status_code == 201, r.text


async def test_cancel_queued_needs_a_caller(app):
    async with app.state.sessionmaker() as db:
        with pytest.raises(ValueError):
            await ot.cancel_queued(db, app.state.settings)


async def test_a_bad_spending_cap_is_a_sentence_not_a_500(app, owner):
    c, _ = owner
    for bad in ("1e30", "0.499", "0.49"):
        r = await c.post(URL, json={**_body(), "daily_cap_usd": bad})
        assert r.status_code == 422, bad
        assert r.json()["detail"] == tokens.BAD_CAP, bad
