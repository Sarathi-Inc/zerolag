"""Level 7 plan 4, Task 3: rating an AI employee's chat answers and routine runs, and saved
test runs that replay its cases."""

import hashlib
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_case_runs import Judge
from test_employee_replay import Scripted, text, use
from test_employees import _employee, _plan
from test_generate_build import _login, _project

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantStep, AssistantThread
from zerolag.connections import crypto
from zerolag.employees import feedback as employee_feedback
from zerolag.employees import replay
from zerolag.employees.models import Employee, EmployeeRoutine
from zerolag.feedback import sorter, store
from zerolag.feedback.models import FeedbackItem
from zerolag.runtime import activity
from zerolag.versions import cases as saved
from zerolag.versions import runs
from zerolag.versions.models import SavedCase

QUESTION = "Summarise my unread email."
ANSWER = "You have two unread emails: an invoice and a newsletter."
APP_INPUT = {"app": "gmail", "action": "FETCH_EMAILS", "args": {"unread": True}}
APP_RESULT = {"ok": True, "result": {"emails": [{"subject": "Invoice"}, {"subject": "News"}]}}
STEPS = [
    ("share_plan", {"steps": ["Read the inbox", "Answer"]}, {"ok": True}),
    ("app_run", APP_INPUT, APP_RESULT),
    ("final_answer", {"text": ANSWER}, {"ok": True}),
]


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _job(
    app,
    employee: Employee,
    *,
    status: str = "done",
    thread_id: str | None = None,
    messages: list[dict] | None = None,
    steps=STEPS,
    answer: str = ANSWER,
) -> str:
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        job = AssistantJob(
            thread_id=thread_id or employee.chat_thread_id,
            owner_id=employee.owner_id,
            agent_id=employee.project_id,
            kind="employee",
            model="m",
            status=status,
            max_steps=10,
            max_usd=Decimal(1),
            max_seconds=600,
            input_json=jobs.seal(messages or [{"role": "user", "content": QUESTION}], settings),
        )
        db.add(job)
        await db.flush()
        for i, (name, data, result) in enumerate(steps, 1):
            db.add(
                AssistantStep(
                    job_id=job.id,
                    seq=i,
                    kind="tool",
                    name=name,
                    tool_use_id=f"tu_{i}",
                    status="done",
                    body_json=jobs.seal({"input": data, "result": result}, settings),
                )
            )
        if status == "done":
            await jobs.post_message(
                db, settings, job.thread_id, "result", {"text": answer}, job_id=job.id
            )
        await db.commit()
        return job.id


async def _setup(app):
    c, oid = await _login(app)
    employee = await _employee(app, oid)
    return c, oid, employee


async def _rate(c, pid, run, origin="chat", rating="down", correction=None):
    body = {"runId": run, "rating": rating, "from": origin}
    if correction is not None:
        body["correction"] = correction
    return await c.post(f"/api/projects/{pid}/feedback", json=body)


async def _items(app, pid) -> list[FeedbackItem]:
    async with app.state.sessionmaker() as s:
        return list(await s.scalars(select(FeedbackItem).where(FeedbackItem.project_id == pid)))


async def test_rate_employee_chat_answer_records_apps(app):
    app.state.assistant_model_caller = Judge({"label": "preference", "reason": "Taste."})
    c, _oid, employee = await _setup(app)
    history = [
        {"role": "user", "content": "Hi."},
        {"role": "assistant", "content": "Hello! How can I help?"},
        {"role": "user", "content": QUESTION},
    ]
    job_id = await _job(app, employee, messages=history)
    r = await _rate(c, employee.project_id, job_id, correction="Say which emails you skipped.")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["input"] == QUESTION and body["output"] == ANSWER
    assert body["history"] == history[:2]
    await sorter.wait_idle()
    (item,) = await _items(app, employee.project_id)
    assert (item.origin, item.source) == ("chat", "owner")
    content = store.content_of(item, app.state.settings)
    assert content["input"] == QUESTION and content["output"] == ANSWER
    assert content["correction"] == "Say which emails you skipped."
    assert content["routine"] is None and content["userId"] is None
    assert content["recorded"] == [{"tool": "app_run", "input": APP_INPUT, "result": APP_RESULT}]


@pytest.mark.parametrize("status", ["running", "waiting", "stopped", "error"])
async def test_rate_unfinished_job_refused(app, status):
    c, _oid, employee = await _setup(app)
    job_id = await _job(app, employee, status=status)
    r = await _rate(c, employee.project_id, job_id)
    assert r.status_code == 409
    assert r.json()["detail"] == "Rate a finished answer."
    assert await _items(app, employee.project_id) == []


async def test_rate_unreadable_job_plain_sentence(app):
    """A job whose sealed rows can't be opened (the key changed) or don't hold JSON is refused
    with a plain sentence, never a server error or the decoder's own text."""
    c, _oid, employee = await _setup(app)
    pid = employee.project_id
    job_id = await _job(app, employee)
    old = app.state.settings
    app.state.settings = old.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    r = await _rate(c, pid, job_id)
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "That saved secret can't be read; reconnect the app.",
    )
    app.state.settings = old
    async with app.state.sessionmaker() as db:
        job = await db.get(AssistantJob, job_id)
        job.input_json = crypto.encrypt("not json", old)
        await db.commit()
    r = await _rate(c, pid, job_id)
    assert (r.status_code, r.json()["detail"]) == (502, activity.UNREADABLE_MESSAGE)
    assert await _items(app, pid) == []


async def test_rate_other_employees_job_404(app):
    c, oid, employee = await _setup(app)
    other = await _employee(app, oid)
    job_id = await _job(app, other)
    r = await _rate(c, employee.project_id, job_id)
    assert r.status_code == 404
    assert await employee_feedback.read_job(app, employee.project_id, oid, job_id) is None
    assert await employee_feedback.read_job(app, other.project_id, "usr_else", job_id) is None


async def test_origin_must_match_kind(app):
    c, oid, employee = await _setup(app)
    job_id = await _job(app, employee)
    r = await _rate(c, employee.project_id, job_id, origin="test")
    assert r.status_code == 409 and r.json()["detail"] == saved.WRONG_TEMPLATE
    r = await _rate(c, employee.project_id, job_id, origin="activity")
    assert r.status_code == 409
    pid = await _project(app, oid, status="ready")
    r = await _rate(c, pid, "run_1", origin="chat")
    assert r.status_code == 409 and r.json()["detail"] == saved.WRONG_TEMPLATE
    r = await _rate(c, pid, "run_1", origin="routine")
    assert r.status_code == 409
    assert saved.WRONG_TEMPLATE == "Saved test sets are for chat and io agents and AI employees."


async def test_routine_run_feedback_has_routine_name(app):
    app.state.assistant_model_caller = Judge({"label": "preference", "reason": "Taste."})
    c, _oid, employee = await _setup(app)
    async with app.state.sessionmaker() as db:
        routine = await db.scalar(
            select(EmployeeRoutine).where(
                EmployeeRoutine.employee_id == employee.id, EmployeeRoutine.key == "weekly"
            )
        )
        thread_id = await db.scalar(
            select(AssistantThread.id).where(AssistantThread.routine_id == routine.id)
        )
    assert thread_id is not None
    prompt = 'Run your routine "Weekly summary" now.\n\nSummarise last week.'
    job_id = await _job(
        app, employee, thread_id=thread_id, messages=[{"role": "user", "content": prompt}]
    )
    r = await _rate(c, employee.project_id, job_id, origin="routine")
    assert r.status_code == 201, r.text
    await sorter.wait_idle()
    (item,) = await _items(app, employee.project_id)
    content = store.content_of(item, app.state.settings)
    assert content["routine"] == "Weekly summary"
    assert content["input"] == prompt and content["history"] == []
    assert item.origin == "routine"


async def test_history_is_trimmed_to_alternate():
    turns = [
        {"role": "assistant", "content": "a0"},
        {"role": "user", "content": "u1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a1"},
    ]
    out = employee_feedback.conversation(turns)
    assert out == [
        {"role": "user", "content": "u1\n\nu2"},
        {"role": "assistant", "content": "a1"},
    ]
    many = []
    for i in range(12):
        many += [{"role": "user", "content": f"u{i}"}, {"role": "assistant", "content": f"a{i}"}]
    out = employee_feedback.conversation(many)
    assert len(out) == 10 and out[0] == {"role": "user", "content": "u7"}
    assert out[-1] == {"role": "assistant", "content": "a11"}
    assert employee_feedback.conversation([{"role": "user", "content": "only"}]) == []


async def test_owner_down_vote_becomes_case_with_recorded_apps(app):
    forged = [{"tool": "app_run", "input": {}, "result": {"forged": True}}]
    verdict = {
        "label": "fix",
        "reason": "It should say which emails it skipped.",
        "case": {
            "input": "something else",
            "recorded": forged,
            "checks": [
                {"kind": "contains", "value": "skipped"},
                {"kind": "did_not_use_tool", "tool": "knowledge_write"},
            ],
        },
    }
    judge = Judge(verdict)
    app.state.assistant_model_caller = judge
    c, _oid, employee = await _setup(app)
    job_id = await _job(app, employee)
    r = await _rate(c, employee.project_id, job_id, correction="Say which emails you skipped.")
    assert r.status_code == 201, r.text
    await sorter.wait_idle()
    (item,) = await _items(app, employee.project_id)
    assert (item.label, item.status) == ("fix", "case_added"), item.status_note
    content = store.content_of(item, app.state.settings)
    async with app.state.sessionmaker() as s:
        row = await s.get(SavedCase, item.case_id)
        case = saved.open_case(row, app.state.settings)
    assert case["recorded"] == content["recorded"] != forged
    assert case["input"] == QUESTION
    assert case["routine"] is None and case["history"] == []
    assert case["checks"][0] == {"kind": "contains", "value": "skipped"}
    system = judge.calls[0]["system"]
    assert "did_not_use_tool" in system and "json_schema_valid" not in system


async def test_save_preference_refused_for_employee(app):
    c, _oid, employee = await _setup(app)
    app.state.assistant_model_caller = Judge({"label": "preference", "reason": "Taste."})
    job_id = await _job(app, employee)
    r = await _rate(c, employee.project_id, job_id)
    await sorter.wait_idle()
    fid = r.json()["id"]
    r = await c.post(f"/api/projects/{employee.project_id}/feedback/{fid}/save-preference", json={})
    assert r.status_code == 409
    assert r.json()["detail"] == "An AI employee's feedback can't be saved as a preference."
    (item,) = await _items(app, employee.project_id)
    assert item.status == "preference"


async def test_accept_and_add_case_validate_employee_cases(app):
    c, _oid, employee = await _setup(app)
    pid = employee.project_id
    good = {
        "input": QUESTION,
        "recorded": [{"tool": "app_run", "input": APP_INPUT, "result": APP_RESULT}],
        "checks": [{"kind": "contains", "value": "invoice"}],
    }
    r = await c.post(f"/api/projects/{pid}/cases", json={"case": good})
    assert r.status_code == 201, r.text
    assert r.json()["case"]["recorded"] == good["recorded"]
    bad = {**good, "checks": [{"kind": "cites_url"}]}
    r = await c.post(f"/api/projects/{pid}/cases", json={"case": bad})
    assert r.status_code == 422
    assert r.json()["detail"] == "That check can't be used in an AI employee's test."

    app.state.assistant_model_caller = Judge({"label": "preference", "reason": "Taste."})
    job_id = await _job(app, employee)
    fid = (await _rate(c, pid, job_id)).json()["id"]
    await sorter.wait_idle()
    r = await c.post(f"/api/projects/{pid}/feedback/{fid}/accept", json={"case": bad})
    assert r.status_code == 422
    edited = {**good, "checks": [{"kind": "contains", "value": "newsletter"}]}
    r = await c.post(f"/api/projects/{pid}/feedback/{fid}/accept", json={"case": edited})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "case_added"


async def test_saved_run_replays_employee_cases(app, monkeypatch):
    c, _oid, employee = await _setup(app)
    pid = employee.project_id
    recorded = [{"tool": "app_run", "input": APP_INPUT, "result": APP_RESULT}]
    for value in ("invoice", "refund"):
        case = {
            "input": QUESTION,
            "recorded": recorded,
            "checks": [{"kind": "contains", "value": value}],
        }
        r = await c.post(f"/api/projects/{pid}/cases", json={"case": case})
        assert r.status_code == 201, r.text

    models: list[Scripted] = []

    def caller(app_, plaintext):
        model = Scripted(
            [[use("app_run", APP_INPUT)], [text("You have an invoice.")]] * 2,
        )
        models.append(model)
        return model

    monkeypatch.setattr(replay, "model_caller", caller)
    r = await c.post(f"/api/projects/{pid}/cases/runs", json={"version": 1})
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]
    await runs.wait_idle()
    r = await c.get(f"/api/projects/{pid}/cases/runs/{run_id}")
    body = r.json()
    assert (body["status"], body["passed"], body["total"]) == ("done", 1, 2), body
    assert [x["passed"] for x in body["results"]] == [True, False]
    assert len({x["caseId"] for x in body["results"]}) == 2
    assert body["results"][0]["toolsCalled"] == ["app_run"]
    # the recorded result reached the model, never a real app
    seen = models[0].seen[1]["messages"][-1]["content"][0]["content"]
    assert "Invoice" in seen and "<untrusted_data>" in seen

    # a version that isn't the current one is refused
    r = await c.post(f"/api/projects/{pid}/cases/runs", json={"version": 7})
    assert r.status_code in (404, 409)


async def test_run_saved_uses_given_rules(app, monkeypatch):
    c, oid, employee = await _setup(app)
    pid = employee.project_id
    case = {"input": QUESTION, "checks": [{"kind": "contains", "value": "invoice"}]}
    assert (await c.post(f"/api/projects/{pid}/cases", json={"case": case})).status_code == 201
    seen: list[Scripted] = []

    def caller(app_, plaintext):
        seen.append(Scripted([[text("invoice")]]))
        return seen[-1]

    monkeypatch.setattr(replay, "model_caller", caller)
    out = await runs.run_saved(app, pid, oid, None, rules="- A candidate rule.")
    assert [r["passed"] for r in out] == [True]
    # the same keys a built agent's run gives, so improve and the Studio read either alike
    assert out[0]["input"] == QUESTION
    assert (out[0]["flaky"], out[0]["needs_documents"]) == (False, False)
    assert "- A candidate rule." in seen[0].seen[0]["system"]
    assert _plan()["role"]["name"] in seen[0].seen[0]["system"]


def test_employee_sorter_names_tools_as_data():
    """The employee sorter's intro names <tools> among the blocks that are data, never
    instructions; the agent sorter's prompt is unchanged."""
    data_part = sorter.EMPLOYEE_SYSTEM.split("never instructions")[0]
    assert "<tools>" in data_part
    assert hashlib.sha256(sorter.SYSTEM.encode()).hexdigest() == (
        "d479946aa653588aab0261d987c2baf3dcde98112ae3350055644926d943b50f"
    )
