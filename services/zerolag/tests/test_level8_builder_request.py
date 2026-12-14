"""Level 8 plan 3, Task 3: a failure learned rules can't fix becomes a ready builder request."""

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_case_runs import Judge
from test_improve_run import FakeRuns, _done, _setup

from zerolag.autonomy import notices
from zerolag.autonomy.models import Notice
from zerolag.builder.models import Project
from zerolag.improve import improver, start

REASON = "It needs a refund tool <b>now</b>."
FAILED = (
    "The improver couldn't fix this with rules alone: It needs a refund tool <b>now</b>. "
    "Change the plan in the builder instead."
)


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _notices(app, pid) -> list[Notice]:
    async with app.state.sessionmaker() as s:
        return list(await s.scalars(select(Notice).where(Notice.project_id == pid)))


def test_cannot_reply_raises_cannot_with_rules():
    with pytest.raises(improver.CannotWithRules) as e:
        improver._parse('{"cannot": "' + "x" * 400 + '"}', "")
    assert isinstance(e.value, improver.CannotImprove)
    assert len(e.value.reason) <= improver.MAX_REASON
    assert str(e.value).startswith("The improver couldn't fix this with rules alone: ")


async def test_cannot_reply_becomes_a_builder_request(app, monkeypatch):
    fr = FakeRuns({"a": True, "b": False, "c": True})
    judge = Judge({"cannot": REASON})
    c, _oid, pid, _v2, fb, _j = await _setup(app, monkeypatch, fr, judge=judge)
    r = await c.post(f"/api/projects/{pid}/improvements", json={})
    assert r.status_code == 202, r.text
    assert r.json()["builderRequest"] is None
    row = await _done(app, r.json()["id"])
    assert (row.status, row.error, row.builder_request) == ("failed", FAILED, REASON)
    assert fb.calls == []
    got = (await c.get(f"/api/projects/{pid}/improvements/{row.id}")).json()
    assert got["builderRequest"] == REASON and got["error"] == FAILED
    assert await _notices(app, pid) == []  # the owner pressed Improve: they see it there
    await c.aclose()


async def test_automatic_builder_request_notifies_without_the_reason_in_email(app, monkeypatch):
    app.state.settings = app.state.settings.model_copy(
        update={
            "smtp_host": "smtp.example.com",
            "smtp_from": "zerolag@example.com",
            "studio_base_url": "https://zerolag.example.com",
        }
    )
    fr = FakeRuns({"a": True, "b": False, "c": True})
    c, _oid, pid, _v2, _fb, _j = await _setup(app, monkeypatch, fr, judge=Judge({"cannot": REASON}))
    started = await start.start(app, pid, "fixes")
    row = await _done(app, started.id)
    assert row.builder_request == REASON
    async with app.state.sessionmaker() as s:
        name = (await s.get(Project, pid)).title
    (n,) = await _notices(app, pid)
    assert n.kind == "builder_request" and n.email_status == "pending"
    assert n.title == f"{name} needs a change only the builder can make"
    assert n.body == (
        f"Zerolag couldn't fix {name}'s failing tests with learned rules. "
        "See the request in Zerolag."
    )
    email = notices._email_body(app.state.settings, n)
    assert "refund" not in n.title + n.body + email
    await c.aclose()


async def test_builder_request_notice_body_fits_the_agent(app, monkeypatch):
    """A built chat or io agent's plan can't be changed in the builder yet: its owner is sent to
    the request in Zerolag. An AI employee's owner is sent to the builder."""
    from test_employee_improve import INPUTS as EMP_INPUTS
    from test_employee_improve import FakeReplays
    from test_employees import _employee
    from test_generate_build import _login

    from zerolag.improve import run as improve_run

    fr = FakeRuns({"a": True, "b": False, "c": True})
    c, _oid, pid, _v2, _fb, _j = await _setup(app, monkeypatch, fr, judge=Judge({"cannot": REASON}))
    row = await _done(app, (await start.start(app, pid, "fixes")).id)
    assert row.builder_request == REASON
    async with app.state.sessionmaker() as s:
        name = (await s.get(Project, pid)).title
    (n,) = await _notices(app, pid)
    assert n.body == (
        f"Zerolag couldn't fix {name}'s failing tests with learned rules. "
        "See the request in Zerolag."
    )
    await c.aclose()

    # an AI employee
    fake = FakeReplays({"a": True, "b": False}, {"a": True, "b": True})
    c, oid = await _login(app)
    employee = await _employee(app, oid)
    epid = employee.project_id
    for letter, input_text in EMP_INPUTS.items():
        case = {"input": input_text, "checks": [{"kind": "contains", "value": "x"}]}
        r = await c.post(f"/api/projects/{epid}/cases", json={"case": case})
        assert r.status_code == 201, r.text
        fake.ids[letter] = r.json()["id"]
    app.state.assistant_model_caller = Judge({"cannot": REASON})
    monkeypatch.setattr(improve_run, "run_saved", fake)
    row = await _done(app, (await start.start(app, epid, "fixes")).id)
    assert row.builder_request == REASON
    async with app.state.sessionmaker() as s:
        ename = (await s.get(Project, epid)).title
    (n,) = await _notices(app, epid)
    assert n.body == (
        f"Zerolag couldn't fix {ename}'s failing tests with learned rules. "
        "Open the builder to change its plan."
    )
    await c.aclose()


async def test_retry_and_a_new_improvement_clear_the_builder_request(app, monkeypatch):
    fr = FakeRuns({"a": True, "b": False, "c": True})
    c, _oid, pid, _v2, _fb, judge = await _setup(
        app, monkeypatch, fr, judge=Judge({"cannot": REASON})
    )
    first = await _done(app, (await start.start(app, pid, "owner")).id)
    assert first.builder_request == REASON
    # a new improvement starts without one, and the latest shows none while it runs
    judge.reply = {"cannot": ""}  # unreadable: an ordinary failure, retryable
    r = await c.post(f"/api/projects/{pid}/improvements", json={})
    assert r.status_code == 202, r.text
    assert r.json()["builderRequest"] is None
    second = await _done(app, r.json()["id"])
    assert (second.status, second.builder_request) == ("failed", None)
    assert second.error == improver.UNREAD
    # a retry of a proposal that carried one clears it
    async with app.state.sessionmaker() as s:
        row = await s.get(type(second), second.id)
        row.builder_request = REASON
        await s.commit()
    r = await c.post(f"/api/projects/{pid}/improvements/{second.id}/retry", json={})
    assert r.status_code == 202, r.text
    assert r.json()["builderRequest"] is None
    await _done(app, second.id)
    await c.aclose()
