import argparse
from pathlib import Path
from typing import Any

import pytest

from zerolag.builder.loop import CAP_MESSAGE, ERROR_MESSAGE, GAVE_UP_MESSAGE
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
    for text in (GAVE_UP_MESSAGE, ERROR_MESSAGE, CAP_MESSAGE.format(cap="5.00")):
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
