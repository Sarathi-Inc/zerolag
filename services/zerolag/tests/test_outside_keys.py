"""Outside access, Task 2: switching it on, the slug, and keys (owner routes and `authenticate`)."""

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_employees import _employee, _owner

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.builder.models import Project
from zerolag.config import Settings
from zerolag.employees.models import Employee
from zerolag.outside import keys
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import EmployeeKey

PW = "correct horse battery"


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
async def employee(app):
    """(client signed in as the owner, the employee)."""
    c = await _signed_in(app, "owner@example.com")
    emp = await _employee(app, await _user_id(app, "owner@example.com"))
    yield c, emp
    await c.aclose()


def _url(emp: Employee, tail: str = "") -> str:
    return f"/api/employees/{emp.project_id}/outside{tail}"


async def _auth(app, slug: str, bearer: str | None):
    async with app.state.sessionmaker() as db:
        out = await keys.authenticate(db, slug, bearer)
        await db.commit()
        return out


async def test_enable_gives_a_slug_that_never_changes_on_rename(app, employee):
    c, emp = employee
    r = await c.post(_url(emp, "/enable"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] is True
    assert body["slug"] == "inbox-helper"
    assert body["base_url"] == "http://localhost:8000/employees/inbox-helper"
    assert body["webhook_secret"].startswith("whsec_")
    assert body["has_webhook_secret"] is True
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, emp.project_id)
        project.title = "Something else"
        await db.commit()
    await c.post(_url(emp, "/disable"))
    again = (await c.post(_url(emp, "/enable"))).json()
    assert again["slug"] == "inbox-helper"
    assert "webhook_secret" not in again
    got = (await c.get(_url(emp))).json()
    assert got["recent_tasks"] == []


async def test_the_webhook_secret_is_stored_sealed_and_rotates(app, employee):
    c, emp = employee
    first = (await c.post(_url(emp, "/enable"))).json()["webhook_secret"]
    async with app.state.sessionmaker() as db:
        stored = (await db.get(Employee, emp.id)).webhook_secret
    assert stored != first
    assert jobs.unseal(stored, app.state.settings) == first
    new = (await c.post(_url(emp, "/webhook-secret"))).json()["webhook_secret"]
    assert new.startswith("whsec_") and new != first


async def test_a_key_is_shown_once_and_stored_hashed(app, employee):
    c, emp = employee
    await c.post(_url(emp, "/enable"))
    r = await c.post(_url(emp, "/keys"), json={"name": "CRM"})
    assert r.status_code == 201, r.text
    plaintext = r.json()["plaintext"]
    assert plaintext.startswith("zle_")
    async with app.state.sessionmaker() as db:
        row = await db.scalar(select(EmployeeKey))
    assert row.key_hash != plaintext
    got = await c.get(_url(emp))
    assert plaintext not in got.text
    assert [k["name"] for k in got.json()["keys"]] == ["CRM"]


async def test_a_key_opens_only_its_own_employee(app, employee):
    c, emp = employee
    other = await _employee(app, await _user_id(app, "owner@example.com"))
    await c.post(_url(emp, "/enable"))
    mine = (await c.post(_url(emp, "/keys"), json={"name": "a"})).json()["plaintext"]
    theirs = await c.post(_url(other, "/enable"))
    other_slug = theirs.json()["slug"]
    assert other_slug != "inbox-helper"
    got, key = await _auth(app, "inbox-helper", mine)
    assert got.id == emp.id and key.name == "a"
    with pytest.raises(OutsideRefused) as e:
        await _auth(app, other_slug, mine)
    assert (e.value.status, e.value.sentence) == (401, keys.BAD_KEY)
    for bad in (None, "", "zle_nope", "Bearer x"):
        with pytest.raises(OutsideRefused) as e:
            await _auth(app, "inbox-helper", bad)
        assert e.value.status == 401


async def test_unknown_disabled_and_paused_employees(app, employee):
    c, emp = employee
    with pytest.raises(OutsideRefused) as e:
        await _auth(app, "nobody", "zle_x")
    assert (e.value.status, e.value.sentence) == (404, keys.NOT_FOUND)
    await c.post(_url(emp, "/enable"))
    plaintext = (await c.post(_url(emp, "/keys"), json={"name": "a"})).json()["plaintext"]
    await c.post(f"/api/employees/{emp.id}/pause")
    with pytest.raises(OutsideRefused) as e:
        await _auth(app, "inbox-helper", plaintext)
    assert (e.value.status, e.value.sentence) == (409, keys.PAUSED)
    with pytest.raises(OutsideRefused) as e:  # no key: a paused status isn't revealed
        await _auth(app, "inbox-helper", None)
    assert e.value.status == 401
    await c.post(f"/api/employees/{emp.id}/resume")
    await c.post(_url(emp, "/disable"))
    with pytest.raises(OutsideRefused) as e:
        await _auth(app, "inbox-helper", plaintext)
    assert e.value.status == 404


async def test_a_revoked_key_fails_at_once(app, employee):
    c, emp = employee
    await c.post(_url(emp, "/enable"))
    made = (await c.post(_url(emp, "/keys"), json={"name": "a"})).json()
    await _auth(app, "inbox-helper", made["plaintext"])
    assert (await c.delete(_url(emp, f"/keys/{made['key']['id']}"))).status_code == 204
    with pytest.raises(OutsideRefused) as e:
        await _auth(app, "inbox-helper", made["plaintext"])
    assert e.value.status == 401
    assert (await c.get(_url(emp))).json()["keys"] == []


async def test_last_used_is_updated_at_most_once_a_minute(app, employee):
    c, emp = employee
    await c.post(_url(emp, "/enable"))
    plaintext = (await c.post(_url(emp, "/keys"), json={"name": "a"})).json()["plaintext"]
    _, k1 = await _auth(app, "inbox-helper", plaintext)
    first = k1.last_used_at
    assert first is not None
    _, k2 = await _auth(app, "inbox-helper", plaintext)
    assert k2.last_used_at == first


async def test_disable_revokes_every_key(app, employee):
    c, emp = employee
    await c.post(_url(emp, "/enable"))
    plaintexts = [
        (await c.post(_url(emp, "/keys"), json={"name": n})).json()["plaintext"] for n in "ab"
    ]
    assert (await c.post(_url(emp, "/disable"))).status_code == 200
    got = (await c.get(_url(emp))).json()
    assert got["enabled"] is False and got["keys"] == []
    await c.post(_url(emp, "/enable"))
    for p in plaintexts:
        with pytest.raises(OutsideRefused) as e:
            await _auth(app, "inbox-helper", p)
        assert e.value.status == 401


async def test_an_eleventh_key_is_refused(employee):
    c, emp = employee
    await c.post(_url(emp, "/enable"))
    for i in range(keys.MAX_KEYS):
        assert (await c.post(_url(emp, "/keys"), json={"name": f"k{i}"})).status_code == 201
    r = await c.post(_url(emp, "/keys"), json={"name": "one more"})
    assert r.status_code == 409
    assert r.json()["detail"] == keys.TOO_MANY_KEYS


async def test_another_owner_cannot_see_or_change_outside_access(app, employee):
    _, emp = employee
    mine = employee[0]
    key_id = (await mine.post(_url(emp, "/keys"), json={"name": "a"})).json()["key"]["id"]
    other = await _signed_in(app, "other@example.com")
    try:
        calls = [
            other.get(_url(emp)),
            other.post(_url(emp, "/enable")),
            other.post(_url(emp, "/disable")),
            other.post(_url(emp, "/keys"), json={"name": "x"}),
            other.delete(_url(emp, f"/keys/{key_id}")),
            other.post(_url(emp, "/webhook-secret")),
        ]
        for call in calls:
            r = await call
            assert r.status_code == 404, r.text
            assert r.json()["detail"] == keys.NOT_FOUND
    finally:
        await other.aclose()


async def test_a_model_token_or_agent_key_is_refused_on_owner_routes(employee):
    c, emp = employee
    for headers in ({"Authorization": "Bearer zlm_x"}, {"X-Api-Key": "x"}):
        for method, tail in (("get", ""), ("post", "/enable"), ("post", "/keys")):
            r = await c.request(method, _url(emp, tail), headers=headers, json={"name": "x"})
            assert r.status_code == 403, (method, tail, r.text)


async def test_a_stranger_without_a_session_is_refused(app, employee):
    _, emp = employee
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as anon:
        assert (await anon.get(_url(emp))).status_code == 401


async def test_the_owner_id_helper_is_scoped(app):
    owner = await _owner(app)
    async with app.state.sessionmaker() as db:
        with pytest.raises(OutsideRefused):
            await keys.enable(db, owner, "nope")


async def test_recent_tasks_carry_their_thread_id(app, employee):
    from zerolag.assistant.models import AssistantThread
    from zerolag.outside.models import EmployeeTask

    c, emp = employee
    await c.post(_url(emp, "/enable"))
    async with app.state.sessionmaker() as db:
        key, _ = await keys.create_key(db, emp.owner_id, emp.project_id, "Zapier")
        thread = AssistantThread(
            owner_id=emp.owner_id, agent_id=emp.project_id, title="From outside: x", outside=True
        )
        db.add(thread)
        await db.flush()
        for t in (thread.id, None):
            db.add(
                EmployeeTask(
                    employee_id=emp.id,
                    owner_id=emp.owner_id,
                    key_id=key.id,
                    thread_id=t,
                    input_json=jobs.seal({"input": "hello there"}, app.state.settings),
                    limits_json={},
                )
            )
        await db.commit()
        thread_id = thread.id
    got = (await c.get(_url(emp))).json()["recent_tasks"]
    assert sorted(t["thread_id"] or "" for t in got) == sorted(["", thread_id])
    assert {t["key_name"] for t in got} == {"Zapier"}
    assert (await c.delete(_url(emp, f"/keys/{key.id}"))).status_code == 204
    got = (await c.get(_url(emp))).json()["recent_tasks"]
    assert {t["key_name"] for t in got} == {"Zapier"}  # kept after the key is revoked


async def test_outside_runs_show_in_the_employees_runs_with_their_key(app, employee):
    from datetime import UTC, datetime
    from decimal import Decimal

    from zerolag.assistant.models import AssistantJob, AssistantThread
    from zerolag.outside.models import EmployeeTask

    c, emp = employee
    await c.post(_url(emp, "/enable"))
    async with app.state.sessionmaker() as db:
        key, _ = await keys.create_key(db, emp.owner_id, emp.project_id, "Billing backend")
        thread = AssistantThread(
            owner_id=emp.owner_id,
            agent_id=emp.project_id,
            title="From outside: Sort the new leads",
            outside=True,
        )
        db.add(thread)
        await db.flush()
        db.add(
            EmployeeTask(
                employee_id=emp.id,
                owner_id=emp.owner_id,
                key_id=key.id,
                thread_id=thread.id,
                status="succeeded",
                input_json=jobs.seal({"input": "Sort the new leads"}, app.state.settings),
                limits_json={},
            )
        )
        db.add(
            AssistantJob(
                thread_id=thread.id,
                owner_id=emp.owner_id,
                agent_id=emp.project_id,
                kind="employee",
                model="m",
                status="done",
                outside=True,
                max_steps=1,
                max_usd=Decimal(1),
                max_seconds=60,
                input_json=jobs.seal([], app.state.settings),
                ended_at=datetime.now(UTC),
            )
        )
        await db.commit()
        thread_id = thread.id
    await c.delete(_url(emp, f"/keys/{key.id}"))  # the name stays on its runs
    runs = (await c.get(f"/api/employees/{emp.id}")).json()["runs"]
    assert [
        (r["routine_name"], r["routine_id"], r["outside"], r["title"], r["thread_id"], r["status"])
        for r in runs
    ] == [("From outside · Billing backend", None, True, "Sort the new leads", thread_id, "done")]


async def test_the_owner_opens_an_outside_thread_and_another_owner_cannot(app, employee):
    from zerolag.assistant.models import AssistantThread

    c, emp = employee
    async with app.state.sessionmaker() as db:
        thread = AssistantThread(
            owner_id=emp.owner_id, agent_id=emp.project_id, title="From outside: x", outside=True
        )
        db.add(thread)
        await db.commit()
        thread_id = thread.id
    got = await c.get(f"/api/assistant/threads/{thread_id}")
    assert got.status_code == 200, got.text
    other = await _signed_in(app, "other@example.com")
    try:
        assert (await other.get(f"/api/assistant/threads/{thread_id}")).status_code == 404
    finally:
        await other.aclose()


async def test_a_message_to_an_outside_thread_is_refused_409(app, employee):
    from sqlalchemy import func

    from zerolag.assistant.models import AssistantJob, AssistantMessage, AssistantThread

    c, emp = employee
    async with app.state.sessionmaker() as db:
        thread = AssistantThread(
            owner_id=emp.owner_id, agent_id=emp.project_id, title="From outside: x", outside=True
        )
        db.add(thread)
        await db.commit()
        thread_id = thread.id
    r = await c.post(f"/api/assistant/threads/{thread_id}/messages", json={"message": "hi"})
    assert (r.status_code, r.json()) == (
        409,
        {"detail": "This thread shows a task from outside Zerolag. Ask in the chat instead."},
    )
    async with app.state.sessionmaker() as db:  # nothing was written
        for model in (AssistantMessage, AssistantJob):
            count = await db.scalar(
                select(func.count()).select_from(model).where(model.thread_id == thread_id)
            )
            assert count == 0
