"""Level 9 plan 2, Task 5: a team lead's chat and outside jobs default to $3 per task, never
above `employee_run_usd_max`; everyone else's limits are unchanged."""

from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from test_assistant_routes import FakeRuntime
from test_employees import _employee
from test_generate_build import _login

from zerolag.config import Settings
from zerolag.handoffs.models import CanAsk
from zerolag.outside import keys
from zerolag.outside import tasks as ot
from zerolag.teams import TEAM_LEAD_USD
from zerolag.teams.limits import is_lead


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _lead(app, oid, lead: bool):
    employee = await _employee(app, oid)
    if lead:
        member = await _employee(app, oid)
        async with app.state.sessionmaker() as db:
            db.add(
                CanAsk(
                    employee_project_id=employee.project_id,
                    member_project_id=member.project_id,
                    owner_id=oid,
                    position=0,
                )
            )
            await db.commit()
    return employee


async def _chat_limits(app, monkeypatch, lead: bool):
    seen: list = []
    rt = FakeRuntime(app, monkeypatch)
    inner = rt.start_job

    async def start_job(app_, **kw):
        seen.append(kw.get("limits"))
        return await inner(app_, **kw)

    monkeypatch.setattr("zerolag.assistant.runtime.start_job", start_job)
    c, oid = await _login(app)
    employee = await _lead(app, oid, lead)
    async with app.state.sessionmaker() as db:
        assert await is_lead(db, employee.project_id) is lead
    r = await c.post(
        f"/api/assistant/threads/{employee.chat_thread_id}/messages", json={"message": "Hi"}
    )
    assert r.status_code == 200, r.text
    await c.aclose()
    return seen[0]


async def test_lead_chat_job_gets_3(app, monkeypatch):
    limits = await _chat_limits(app, monkeypatch, lead=True)
    assert limits is not None and limits.max_usd == TEAM_LEAD_USD == Decimal("3.00")


async def test_non_lead_unchanged(app, monkeypatch, settings):
    assert await _chat_limits(app, monkeypatch, lead=False) is None  # the runtime's $1 default
    assert ot.task_limits(None, settings)["max_usd"] == str(
        ot.routine_limits(None, settings).max_usd
    )
    assert ot.task_limits(None, settings, delegate=True)["max_usd"] == str(
        settings.assistant_job_usd
    )


async def _outside_task(app, monkeypatch, cap: str | None, lead: bool) -> dict:
    if cap is not None:
        app.state.settings = app.state.settings.model_copy(
            update={"employee_run_usd_max": Decimal(cap)}
        )

    async def no_start(*args, **kw):
        return None

    monkeypatch.setattr(ot, "_start_queued", no_start)
    _c, oid = await _login(app)
    employee = await _lead(app, oid, lead)
    async with app.state.sessionmaker() as db:
        await keys.enable(db, oid, employee.project_id, app.state.settings)
        key, _plain = await keys.create_key(db, oid, employee.project_id, "Zapier")
        await db.commit()
        employee = await keys.owned_employee(db, oid, employee.project_id)
    task = await ot.create_task(
        app,
        employee,
        key,
        input="Do it",
        data=None,
        limits=None,
        webhook_url=None,
        idempotency_key=None,
    )
    await _c.aclose()
    return task.limits_json


async def test_lead_outside_task_capped_by_settings(app, monkeypatch):
    # the routine default is already $3, so a lower cap shows the lead's bump is capped
    limits = await _outside_task(app, monkeypatch, "2.50", lead=True)
    assert Decimal(limits["max_usd"]) == Decimal("2.50")


async def test_lead_outside_task_raised_from_a_lower_default(app, monkeypatch):
    from zerolag.employees import spec

    monkeypatch.setattr(spec, "DEFAULT_RUN_USD", Decimal("1.00"))
    monkeypatch.setattr(
        ot,
        "routine_limits",
        lambda _l, s: spec.jobs.Limits(max_usd=Decimal("1.00")),
    )
    limits = await _outside_task(app, monkeypatch, None, lead=True)
    assert Decimal(limits["max_usd"]) == TEAM_LEAD_USD
    limits = await _outside_task(app, monkeypatch, None, lead=False)
    assert Decimal(limits["max_usd"]) == Decimal("1.00")
