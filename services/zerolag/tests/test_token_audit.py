"""Build from your own AI tool, plan 1 task 3: the audit log of a personal token's calls."""

# ruff: noqa: F401, F811

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from test_account_mcp import (
    NO_DELEGATE,
    _error,
    _named,
    _token,
    _turn_on,
    running,
    session,
)
from test_employees import _employee
from test_memory_jobs import _owner
from test_outside_tasks import gate, running_app, settings
from test_personal_tokens import URL, _make, _signed_in, _user_id, owner, two_owners

from zerolag.outside import audit
from zerolag.outside.models import TokenEvent

SECRET = "zq-secret-input-text-9981"


async def _events(app, token_id: str) -> list[TokenEvent]:
    async with app.state.sessionmaker() as db:
        return list(
            await db.scalars(
                select(TokenEvent)
                .where(TokenEvent.token_id == token_id)
                .order_by(TokenEvent.created_at, TokenEvent.id)
            )
        )


async def test_list_employees_records_a_done_event(running):
    app = running
    owner_id, _ = await _owner(app)
    await _employee(app, owner_id, _named("Sales helper"))
    token, plaintext = await _token(app, owner_id)
    async with session(app, plaintext) as mcp:
        r = await mcp.call_tool("list_employees", {})
    assert not r.is_error, r.content
    [event] = await _events(app, token.id)
    assert (event.call, event.outcome, event.status) == ("list_employees", "done", 200)
    assert event.owner_id == owner_id
    assert event.id.startswith("tev_")


async def test_a_refused_call_records_refused_with_its_status(running):
    app = running
    owner_id, _ = await _owner(app)
    token, plaintext = await _token(app, owner_id)
    async with session(app, plaintext) as mcp:
        r = await mcp.call_tool("ask_delegate", {"input": SECRET})
    assert _error(r).endswith(": " + NO_DELEGATE)
    [event] = await _events(app, token.id)
    assert (event.call, event.outcome, event.status) == ("ask_delegate", "refused", 403)


async def test_no_event_holds_the_task_input(running):
    app = running
    owner_id, _ = await _owner(app)
    sales = await _turn_on(app, await _employee(app, owner_id, _named("Sales helper")))
    token, plaintext = await _token(app, owner_id)
    async with session(app, plaintext) as mcp:
        await mcp.call_tool("ask_employee", {"employee": sales.slug, "input": SECRET})
        await mcp.call_tool("ask_delegate", {"input": SECRET})
    events = await _events(app, token.id)
    assert [e.call for e in events] == ["ask_employee", "ask_delegate"]
    assert events[0].project_id == sales.project_id
    for e in events:
        for column in TokenEvent.__table__.columns:
            assert SECRET not in str(getattr(e, column.name))


async def test_events_older_than_90_days_go_on_the_next_record(app):
    owner_id, _ = await _owner(app)
    token, _plain = await _token_for(app, owner_id)
    async with app.state.sessionmaker() as db:
        db.add_all(
            [
                TokenEvent(
                    token_id=token.id,
                    owner_id=owner_id,
                    call=call,
                    outcome="done",
                    status=200,
                    created_at=datetime.now(UTC) - age,
                )
                for call, age in (
                    ("old", audit.KEEP + timedelta(days=1)),
                    ("recent", audit.KEEP - timedelta(days=1)),
                )
            ]
        )
        await db.commit()
    async with app.state.sessionmaker() as db:
        await audit.record(db, token, "new", "done", 200)
        await db.commit()
    assert sorted(e.call for e in await _events(app, token.id)) == ["new", "recent"]


async def _token_for(app, owner_id):
    return await _make(app, owner_id)


async def test_the_events_route_pages_newest_first_with_agent_names(app, owner):
    c, owner_id = owner
    employee = await _employee(app, owner_id, _named("Sales helper"))
    token, _plain = await _make(app, owner_id)
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as db:
        for i in range(60):
            db.add(
                TokenEvent(
                    token_id=token.id,
                    owner_id=owner_id,
                    call=f"call{i:02}",
                    outcome="done",
                    status=200,
                    project_id=employee.project_id if i == 59 else None,
                    created_at=now - timedelta(minutes=60 - i),
                )
            )
        await db.commit()
    first = (await c.get(f"{URL}/{token.id}/events")).json()
    assert len(first["events"]) == 50
    assert first["events"][0]["call"] == "call59"
    assert first["events"][0]["agent"] == "Sales helper"
    assert first["events"][1]["agent"] is None
    assert set(first["events"][0]) == {"call", "agent", "outcome", "detail", "at"}
    assert first["events"][0]["detail"] is None
    assert first["next_cursor"]
    second = (
        await c.get(f"{URL}/{token.id}/events", params={"cursor": first["next_cursor"]})
    ).json()
    assert [e["call"] for e in second["events"]] == [f"call{i:02}" for i in range(9, -1, -1)]
    assert second["next_cursor"] is None
    bad = await c.get(f"{URL}/{token.id}/events", params={"cursor": "tev_nope"})
    assert bad.status_code == 400


async def test_another_owners_token_events_are_not_found(app, two_owners):
    (a, _emp_a), (b, _emp_b) = two_owners
    token, _plain = await _make(app, await _user_id(app, "a@example.com"))
    assert (await a.get(f"{URL}/{token.id}/events")).status_code == 200
    r = await b.get(f"{URL}/{token.id}/events")
    assert r.status_code == 404
    assert (await b.get(f"{URL}/ptk_nope/events")).status_code == 404
