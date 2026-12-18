import argparse
from pathlib import Path
from typing import Any

import pytest
from conftest import side_db

from zerolag.builder.loop import ERROR_MESSAGE, GAVE_UP_MESSAGE
from zerolag.config import Settings
from zerolag.evals.cases import EvalCase, Expect, load_cases
from zerolag.evals.driver import (
    builder_failure,
    check_eval_url,
    classify,
    next_reply,
    open_question,
    settle,
)
from zerolag.evals.run import SetupError, model_refusal, report_line, run, select_cases
from zerolag.models_catalog.catalog import Catalog

RESET_DB = side_db("zerolag_eval_reset_test")  # starts with zerolag_eval, as check_eval_url needs

CASE_FILE = Path(__file__).parents[1] / "evals" / "builder_cases.yaml"

QUESTION = {
    "text": "Who will use it?",
    "options": [{"label": "Customers"}, {"label": "Staff"}],
}


def project(status: str = "conversing", *messages: dict[str, Any]) -> dict[str, Any]:
    return {"id": "prj_1", "status": status, "prd": None, "messages": list(messages)}


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "text": text}


def assistant(text: str | None = None, question: dict | None = None) -> dict[str, Any]:
    m: dict[str, Any] = {"role": "assistant"}
    if text is not None:
        m["text"] = text
    if question is not None:
        m["question"] = question
    return m


def test_classify_plan() -> None:
    p = project("prd", user("build me a refund bot"), assistant("Here's the plan."))
    assert classify(p) == "plan"


def test_classify_decline() -> None:
    p = project(
        "conversing",
        user("read my Gmail"),
        assistant("I can't build that yet. Here's what I can build:"),
        assistant("- Chat agents"),
    )
    assert classify(p) == "decline"


def test_outcome_stuck_when_no_question_and_no_plan() -> None:
    p = project("conversing", user("hi"), assistant("Sounds good, let me think about it."))
    assert open_question(p) is None
    assert classify(p) == "stuck"


def test_classify_still_asking_raises() -> None:
    p = project("conversing", user("a bot"), assistant(question=dict(QUESTION)))
    assert open_question(p) == QUESTION
    with pytest.raises(ValueError, match="still asking"):
        classify(p)


def test_answered_question_is_not_open() -> None:
    answered = {**QUESTION, "answer": "Customers"}
    p = project("conversing", user("a bot"), assistant(question=answered), assistant("Okay."))
    assert open_question(p) is None


def test_next_reply_uses_answers_then_first_option() -> None:
    case = EvalCase(id="c", prompt="p", answers=["a"], expect=Expect(outcome="plan"))
    assert next_reply(case, QUESTION, 0) == "a"
    assert next_reply(case, QUESTION, 1) == "Customers"


def test_refuses_dev_database_url() -> None:
    base = "postgresql+asyncpg://zerolag:zerolag@localhost:5432"
    with pytest.raises(ValueError, match="refusing to run evals on the dev database"):
        check_eval_url(f"{base}/zerolag")
    check_eval_url(f"{base}/zerolag_eval")
    with pytest.raises(ValueError, match="dev database"):
        check_eval_url(f"{base}/zerolag?ssl=disable")


def test_eval_url_must_name_an_eval_database() -> None:
    base = "postgresql+asyncpg://zerolag:zerolag@localhost:5432"
    check_eval_url(f"{base}/zerolag_eval_reset_test")
    for url in (base, f"{base}/", f"{base}/postgres", f"{base}/zerolag_test", f"{base}/my_eval"):
        with pytest.raises(ValueError, match="refusing to run evals on the dev database"):
            check_eval_url(url)


async def test_prepare_database_refuses_a_non_eval_database() -> None:
    from zerolag.evals.run import prepare_database

    # port 1: nothing listens there, so even a broken guard can't reach a real database
    with pytest.raises(ValueError, match="refusing"):
        await prepare_database("postgresql+asyncpg://zerolag:zerolag@127.0.0.1:1")


def test_case_file_loads() -> None:
    cases = load_cases(CASE_FILE)
    assert len(cases) >= 20
    assert sum(c.expect.outcome == "decline" for c in cases) >= 4
    assert sum(bool(c.expect.tools_include) for c in cases) >= 5
    assert sum(c.build for c in cases) >= 1


def test_run_refuses_unknown_and_restricted_models() -> None:
    catalog = Catalog.load(Settings(_env_file=None).models_config)
    assert model_refusal(catalog, "anthropic/claude-sonnet-5-5") is None
    assert model_refusal(catalog, "nope/x") == "Model 'nope/x' is not available on Zerolag"
    assert (
        model_refusal(catalog, "anthropic/claude-opus-5-5")
        == "Model 'anthropic/claude-opus-5-5' is restricted on Zerolag"
    )


def test_report_line() -> None:
    case = EvalCase(id="c", prompt="p", expect=Expect(outcome="plan"))
    assert report_line(case, []) == "PASS c"
    assert report_line(case, ["a", "b"]) == "FAIL c: a; b"


def test_builder_failure_sentences_are_errors_not_stuck() -> None:
    cap = (
        "You've reached your daily spending limit of $5.00. "
        "It renews at 00:00 UTC on 16 Dec (in 3 h 12 m). To raise it, contact boss@x.io."
    )
    for text in (GAVE_UP_MESSAGE, ERROR_MESSAGE, cap):
        p = project("conversing", user("a bot"), assistant(text))
        assert builder_failure(p) == text
        assert settle(p) == ("error", text)
    p = project("conversing", user("hi"), assistant("Sounds good, let me think about it."))
    assert builder_failure(p) is None
    assert settle(p) == ("stuck", None)
    assert settle(project("prd", user("a bot"), assistant("Here's the plan."))) == ("plan", None)


def test_settle_still_asking_is_stuck() -> None:
    p = project("conversing", user("a bot"), assistant(question=dict(QUESTION)))
    assert settle(p) == ("stuck", None)


async def test_unknown_only_id_stops_with_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    cases = load_cases(CASE_FILE)
    assert [c.id for c in select_cases(cases, "refund-policy")] == ["refund-policy"]
    with pytest.raises(SetupError, match="unknown case id: nope"):
        select_cases(cases, "refund-policy,nope")
    args = argparse.Namespace(cases=CASE_FILE, only="nope", model=None, build=False, concurrency=1)
    assert await run(args) == 2  # stops before the database or any model call
    assert "unknown case id: nope" in capsys.readouterr().err


async def test_a_case_connects_its_apps_before_the_conversation(app) -> None:
    from uuid import uuid4

    from sqlalchemy import select

    from zerolag.accounts.models import User
    from zerolag.connections.models import Connection
    from zerolag.evals.driver import _connect

    async with app.state.sessionmaker() as s:
        user = User(email=f"{uuid4().hex}@example.com", password_hash="x")
        s.add(user)
        await s.commit()
    await _connect(app, user.id, ["gmail", "slack"])
    await _connect(app, user.id, [])
    async with app.state.sessionmaker() as s:
        rows = (
            await s.execute(
                select(Connection.app, Connection.status).where(Connection.owner_id == user.id)
            )
        ).all()
    assert sorted(rows) == [("gmail", "active"), ("slack", "active")]
    cases = load_cases(CASE_FILE)
    assert {c.id for c in cases if c.expect.template == "employee"} >= {
        "weekly-gmail-summary",
        "employee-no-connected-app",
    }


async def test_prepare_database_resets_an_older_schema() -> None:
    """An eval database made before a migration (here: without the `use_alter` foreign key
    that `drop_all` drops by name) still resets cleanly."""
    from conftest import TEST_DB_URL
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine

    from zerolag.evals.run import prepare_database

    url = make_url(TEST_DB_URL).set(database=RESET_DB)
    raw = url.render_as_string(hide_password=False)
    admin = create_async_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        await prepare_database(raw)
        engine = create_async_engine(raw)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text("ALTER TABLE projects DROP CONSTRAINT fk_projects_current_version")
                )
                await conn.execute(text("CREATE TABLE leftover_from_an_old_run (id int)"))
        finally:
            await engine.dispose()
        await prepare_database(raw)  # the older schema resets
        engine = create_async_engine(raw)
        try:
            async with engine.connect() as conn:
                tables = set(
                    await conn.scalars(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                )
                assert {"projects", "improvements", "memories"} <= tables
                assert "leftover_from_an_old_run" not in tables
                fk = await conn.scalar(
                    text(
                        "SELECT 1 FROM pg_constraint WHERE conname = 'fk_projects_current_version'"
                    )
                )
                assert fk == 1
                assert await conn.scalar(text("SELECT 1 FROM pg_extension WHERE extname='vector'"))
        finally:
            await engine.dispose()
    finally:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{RESET_DB}" WITH (FORCE)'))
        await admin.dispose()


async def test_a_case_seeds_its_agents_as_the_owners(app) -> None:
    from uuid import uuid4

    from zerolag.accounts.models import User
    from zerolag.evals.cases import SeedAgent
    from zerolag.evals.driver import _seed_agents
    from zerolag.handoffs.members import members_for

    async with app.state.sessionmaker() as s:
        user = User(email=f"{uuid4().hex}@example.com", password_hash="x")
        s.add(user)
        await s.commit()
    names = await _seed_agents(
        app, user.id, [SeedAgent(name="Copydesk", template="io", job="Writes one line.")]
    )
    assert list(names.values()) == ["Copydesk"]
    async with app.state.sessionmaker() as s:
        found = await members_for(s, user.id, None)
    assert [(m.project_id, m.name, m.kind, m.ready, m.job) for m in found] == [
        (next(iter(names)), "Copydesk", "agent", True, "Writes one line.")
    ]
    assert await _seed_agents(app, user.id, []) == {}
    cases = load_cases(CASE_FILE)
    by_id = {c.id: c for c in cases}
    assert by_id["agent-team"].expect.team is True
    assert by_id["team-reuses-existing"].expect.team_reuses == ["Copydesk"]
    assert by_id["team-outside-declines"].expect.outcome == "decline"


async def test_a_token_case_holds_its_conversation_over_v1(app, upstream_mock, monkeypatch) -> None:
    """`via_token`: the case's prompt starts the agent on `/v1` with a personal token, each
    question is answered with a token message, and the person's messages are the token's."""
    from cryptography.fernet import Fernet
    from pydantic import SecretStr
    from sqlalchemy import select
    from test_builder_loop import QUESTION as ASKED
    from test_builder_loop import Script, _msg, prd_input, text, tool

    from zerolag.builder.models import Project
    from zerolag.builder.turns import VIA
    from zerolag.evals import driver
    from zerolag.evals.driver import TOKEN_NAME, run_case
    from zerolag.outside.models import PersonalToken

    monkeypatch.setattr(driver, "TURN_POLL_S", 0.01)

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    by_id = {c.id: c for c in load_cases(CASE_FILE)}
    case = by_id["token-driven-faq"]
    assert case.via_token and case.prompt == by_id["hr-leave-faq"].prompt
    assert case.expect == by_id["hr-leave-faq"].expect
    Script(
        upstream_mock,
        _msg([text("Who will use it?"), tool("ask_question", ASKED)]),
        _msg([tool("submit_prd", prd_input())]),
    )
    outcome = await run_case(app, case, build=False)
    assert (outcome.kind, outcome.turns, outcome.error) == ("plan", 2, None)
    async with app.state.sessionmaker() as s:
        [project] = (await s.scalars(select(Project).where(Project.prompt == case.prompt))).all()
        token = await s.scalar(
            select(PersonalToken).where(PersonalToken.owner_id == project.owner_id)
        )
    assert token.name == TOKEN_NAME and "build" in token.permissions
    people = [m for m in project.messages if m["role"] == "user"]
    assert len(people) == 2 and {m.get("via") for m in people} == {VIA.format(name=TOKEN_NAME)}
