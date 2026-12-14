"""Level 7 plan 4, Task 4: AI employees improve from feedback (new learned rules, no build),
revert to an earlier version on the same plan, and a plan change closes a waiting proposal."""

import asyncio

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_case_runs import Judge
from test_employees import _employee, _plan
from test_generate_build import _login

from zerolag.assistant import runtime as jobs
from zerolag.builder.models import PrdVersion, Project
from zerolag.employees import replay
from zerolag.employees import spec as employee_spec
from zerolag.employees.models import Employee, EmployeeRoutine
from zerolag.feedback import store as fb_store
from zerolag.feedback.models import FeedbackItem
from zerolag.generate.build import REBUILT_REASON
from zerolag.improve import run as improve_run
from zerolag.improve.improver import Proposal
from zerolag.improve.models import Improvement
from zerolag.runtime import deploy
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion

GOOD_RULES = "- Name every email you skipped."
GOOD = {
    "ops": [{"op": "add", "text": "Name every email you skipped."}],
    "sentence": "Names the skipped emails.",
}
INPUTS = {"a": "Summarise my unread email.", "b": "What did the newsletter say?"}
EMPLOYEE_NO_VERSION = "This AI employee has no version yet. Approve its plan first."
OLDER_PLAN = "That version used an older plan. Change the plan in the builder instead."


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest.fixture(autouse=True)
def _no_deploy(monkeypatch):
    calls: list[str] = []

    async def _start(app, project_id, *args, **kwargs):
        calls.append(project_id)
        raise AssertionError("an AI employee is never deployed")

    monkeypatch.setattr(deploy, "_start_deploy", _start)
    return calls


class FakeReplays:
    """Stands in for `run_saved` on an employee: pass/fail tables by letter for the live rules
    ("") and the candidate's rules, and for their re-runs (calls with `case_ids`)."""

    def __init__(self, live, cand, live_rerun=None, cand_rerun=None):
        self.live, self.cand = live, cand
        self.live_rerun, self.cand_rerun = live_rerun or {}, cand_rerun or {}
        self.calls: list[tuple[str | None, list[str] | None, str | None]] = []
        self.ids: dict[str, str] = {}

    async def __call__(self, app, project_id, owner_id, build_id, case_ids=None, rules=None):
        assert build_id is None  # an employee is replayed, never built
        self.calls.append((build_id, case_ids, rules))
        live = rules == ""
        assert live or rules == GOOD_RULES
        if case_ids is None:
            table = self.live if live else self.cand
        else:
            table = self.live_rerun if live else self.cand_rerun
        letters = {v: k for k, v in self.ids.items()}
        wanted = case_ids if case_ids is not None else list(self.ids.values())
        out = []
        for i, cid in enumerate(wanted):
            letter = letters[cid]
            ok = table[letter]
            out.append(
                {
                    "index": i,
                    "input": INPUTS[letter],
                    "passed": ok,
                    "flaky": False,
                    "failures": [] if ok else [f"Judge: rubric {letter}"],
                    "needs_documents": False,
                    "caseId": cid,
                }
            )
        return out


async def _setup(app, monkeypatch, fake: FakeReplays):
    c, oid = await _login(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    for letter, text in INPUTS.items():
        case = {"input": text, "checks": [{"kind": "contains", "value": "x"}]}
        r = await c.post(f"/api/projects/{pid}/cases", json={"case": case})
        assert r.status_code == 201, r.text
        fake.ids[letter] = r.json()["id"]

    async def no_build(*_a, **_k):
        raise AssertionError("an AI employee has no candidate build")

    app.state.assistant_model_caller = Judge(GOOD)
    monkeypatch.setattr(improve_run, "run_saved", fake)
    monkeypatch.setattr(improve_run, "build_candidate", no_build)
    stages: list[str] = []
    update = improve_run._update

    async def spy(app_, iid, **fields):
        if fields.get("stage"):
            stages.append(fields["stage"])
        return await update(app_, iid, **fields)

    monkeypatch.setattr(improve_run, "_update", spy)
    return c, oid, employee, stages


async def _item(app, pid, oid, case_id, status="case_added", number=None) -> str:
    async with app.state.sessionmaker() as s:
        sealed = fb_store.seal_content({"correction": "Name them."}, app.state.settings)
        item = FeedbackItem(
            project_id=pid, owner_id=oid, source="owner", origin="chat", run_id="asj_x",
            rating="down", content_ciphertext=sealed, status=status, case_id=case_id,
            version_number=number,
        )  # fmt: skip
        s.add(item)
        await s.commit()
        return item.id


async def _improve(c, pid) -> dict:
    r = await c.post(f"/api/projects/{pid}/improvements", json={})
    assert r.status_code == 202, r.text
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    r = await c.get(f"/api/projects/{pid}/improvements/{r.json()['id']}")
    assert r.status_code == 200, r.text
    return r.json()


async def _versions(app, pid) -> list[AgentVersion]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(AgentVersion)
                .where(AgentVersion.project_id == pid)
                .order_by(AgentVersion.number)
            )
        )


async def _prompt(app, employee: Employee) -> str:
    ctx = jobs.JobContext(
        app,
        "asj_none",
        employee.owner_id,
        employee.chat_thread_id,
        employee.project_id,
        employee_spec.KIND,
    )
    return (await employee_spec.build(ctx)).system_prompt


async def _employee_state(app, employee_id: str) -> tuple:
    """The employee's plan version and its routines, as comparable values."""
    async with app.state.sessionmaker() as s:
        emp = await s.get(Employee, employee_id)
        routines = await s.scalars(
            select(EmployeeRoutine)
            .where(EmployeeRoutine.employee_id == employee_id)
            .order_by(EmployeeRoutine.key)
        )
        shown = [
            (r.id, r.key, r.name, r.kind, r.cron, r.timezone, r.instructions, r.limits_json,
             r.cursor_json, r.next_run_at)
            for r in routines
        ]  # fmt: skip
        return emp.prd_version, shown


async def _status(app, item_id) -> FeedbackItem:
    async with app.state.sessionmaker() as s:
        return await s.get(FeedbackItem, item_id)


async def test_employee_improve_to_review(app, monkeypatch):
    fake = FakeReplays({"a": True, "b": False}, {"a": True, "b": True})
    c, _oid, employee, stages = await _setup(app, monkeypatch, fake)
    body = await _improve(c, employee.project_id)
    assert body["status"] == "review", body
    assert (body["livePassed"], body["liveTotal"]) == (1, 2)
    assert (body["candidatePassed"], body["candidateTotal"]) == (2, 2)
    assert body["newRules"] == GOOD_RULES and body["oldRules"] == ""
    assert body["canApprove"] is True and body["approveBlocked"] is None
    assert body["baseVersion"] == 1
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, body["id"])
        assert row.candidate_build_id is None
    assert improve_run.STAGE_BUILD not in stages
    assert stages == [
        improve_run.STAGE_LIVE.format(n=1),
        improve_run.STAGE_RULES,
        improve_run.STAGE_CANDIDATE,
        improve_run.STAGE_GATE,
    ]
    assert [rules for _b, _ids, rules in fake.calls] == ["", GOOD_RULES]
    # the improver saw the employee's instructions and its (empty) rules; then the rule screen
    call, screen_call = app.state.assistant_model_caller.calls
    assert "Name every email you skipped." in str(screen_call["messages"])
    assert _plan()["role"]["instructions"] in str(call["messages"])


async def test_employee_approve_makes_version(app, monkeypatch, _no_deploy):
    fake = FakeReplays({"a": True, "b": False}, {"a": True, "b": True})
    c, oid, employee, _stages = await _setup(app, monkeypatch, fake)
    pid = employee.project_id
    item = await _item(app, pid, oid, fake.ids["b"])
    body = await _improve(c, pid)
    assert body["status"] == "review" and body["proposedVersion"] == 2
    assert (await _status(app, item)).status == "proposed"
    before = await _employee_state(app, employee.id)
    assert before[1], "the test employee has routines"

    r = await c.post(f"/api/projects/{pid}/improvements/{body['id']}/approve", json={})
    assert r.status_code == 200, r.text
    # approving changes only the rules: the plan version it runs and its routines stay
    assert await _employee_state(app, employee.id) == before
    changes = r.json()
    assert changes["current"] == 2 and changes["live"] is None
    top = changes["versions"][0]
    assert (top["number"], top["kind"], top["planVersion"]) == (2, "improve", 1)
    assert top["summary"] == GOOD["sentence"]
    assert top["improvement"]["id"] == body["id"]
    v2 = (await _versions(app, pid))[-1]
    assert (v2.kind, v2.rules, v2.prd_version, v2.build_id) == ("improve", GOOD_RULES, 1, None)
    got = await _status(app, item)
    assert (got.status, got.version_number) == ("live", 2)
    assert GOOD_RULES in await _prompt(app, employee)
    assert _no_deploy == []
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, body["id"])
        assert (row.status, row.version_number) == ("approved", 2)


async def test_employee_regression_blocks_approve(app, monkeypatch):
    fake = FakeReplays(
        {"a": True, "b": False},
        {"a": False, "b": True},
        live_rerun={"a": True},
        cand_rerun={"a": False},
    )
    c, _oid, employee, stages = await _setup(app, monkeypatch, fake)
    pid = employee.project_id
    body = await _improve(c, pid)
    assert body["status"] == "review" and body["regressions"] == 1
    assert body["canApprove"] is False
    assert improve_run.STAGE_RECHECK in stages
    reruns = [(ids, rules) for _b, ids, rules in fake.calls if ids is not None]
    assert reruns == [([fake.ids["a"]], ""), ([fake.ids["a"]], GOOD_RULES)]
    r = await c.post(f"/api/projects/{pid}/improvements/{body['id']}/approve", json={})
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "This proposal fails a check that can't be waived: it breaks tests that passed before."
    )
    assert len(await _versions(app, pid)) == 1


async def _new_plan(app, employee: Employee) -> None:
    async with app.state.sessionmaker() as s:
        s.add(
            PrdVersion(
                project_id=employee.project_id,
                owner_id=employee.owner_id,
                version=employee.prd_version + 1,
                data={"template": "employee", "name": "Inbox helper", "employee": _plan()},
            )
        )
        await s.commit()


async def test_revert_to_older_plan_refused(app):
    c, oid = await _login(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    await _new_plan(app, employee)
    r = await c.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    assert [(v.number, v.prd_version) for v in await _versions(app, pid)] == [(1, 1), (2, 2)]

    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert (r.status_code, r.json()["detail"]) == (409, OLDER_PLAN)
    async with app.state.sessionmaker() as s:
        assert (await s.get(Project, pid)).current_version_id is None
        changes = await versions_store.list_changes(s, pid)
        assert not [ch for ch in changes if ch.kind == "revert"]


async def test_employee_revert_pins_rules(app, _no_deploy):
    c, oid = await _login(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    async with app.state.sessionmaker() as s:
        await versions_store.add_employee_version(
            s, pid, oid, 1, GOOD_RULES, "improve", summary=GOOD["sentence"]
        )
        await s.commit()
    item = await _item(app, pid, oid, None, status="live", number=2)
    assert GOOD_RULES in await _prompt(app, employee)
    before = (await c.get(f"/api/projects/{pid}/changes")).json()
    assert before["currentRules"] == GOOD_RULES

    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    body = r.json()
    assert GOOD_RULES not in (body["currentRules"] or "")
    assert body["current"] == 1
    assert "Reverted to v1." in [ch["summary"] for ch in body["changes"]]
    assert (await _status(app, item)).status == "reverted"
    async with app.state.sessionmaker() as s:
        v1 = (await _versions(app, pid))[0]
        assert (await s.get(Project, pid)).current_version_id == v1.id
    assert GOOD_RULES not in await _prompt(app, employee)
    assert _no_deploy == []


async def test_plan_change_closes_waiting_improvement(app):
    c, oid = await _login(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    (v1,) = await _versions(app, pid)
    item = await _item(app, pid, oid, None, status="proposed", number=2)
    async with app.state.sessionmaker() as s:
        row = Improvement(
            project_id=pid, owner_id=oid, base_version_id=v1.id, status="review",
            new_rules=GOOD_RULES, sentence=GOOD["sentence"], feedback_ids=[item],
            live_passed=1, live_total=2, candidate_passed=2, candidate_total=2,
        )  # fmt: skip
        s.add(row)
        await s.commit()
        iid = row.id

    # re-approving the same plan version adds no version and closes nothing
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).status = "prd"
        prd = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
        prd.data = {**prd.data, "name": "Inbox helper"}
        await s.commit()
    r = await c.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        assert (await s.get(Improvement, iid)).status == "review"

    await _new_plan(app, employee)
    r = await c.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert (row.status, row.discard_reason) == ("discarded", REBUILT_REASON)
    got = await _status(app, item)
    assert (got.status, got.version_number) == ("case_added", None)


async def test_employee_improve_real_replay_path(app, monkeypatch):
    """The real `run_saved` -> `replay_cases` path (no stand-in for `run_saved`): only the model
    (via `replay.model_caller`) and the improver's `propose` are scripted."""
    c, _oid = await _login(app)
    employee = await _employee(app, _oid)
    pid = employee.project_id
    for text_ in INPUTS.values():
        case = {"input": text_, "checks": [{"kind": "contains", "value": "skipped"}]}
        r = await c.post(f"/api/projects/{pid}/cases", json={"case": case})
        assert r.status_code == 201, r.text

    def caller(app_, plaintext):
        async def call(model, system, messages, tools, max_tokens, temperature=None):
            asked = messages[-1]["content"]
            # the live rules pass case a only; the candidate's rules pass both
            ok = GOOD_RULES in system or asked == INPUTS["a"]
            return jobs.ModelReply([{"type": "text", "text": "skipped two" if ok else "done"}])

        return call

    seen: list[list[str]] = []

    async def fake_propose(app_, owner_id, project_id, *, failing, **_kw):
        seen.append([f.input for f in failing])
        return Proposal(GOOD_RULES, GOOD["sentence"], GOOD["ops"])

    async def no_build(*_a, **_k):
        raise AssertionError("an AI employee has no candidate build")

    monkeypatch.setattr(replay, "model_caller", caller)
    monkeypatch.setattr(improve_run, "propose", fake_propose)
    monkeypatch.setattr(improve_run, "build_candidate", no_build)
    body = await _improve(c, pid)
    assert body["status"] == "review", body
    assert (body["livePassed"], body["liveTotal"]) == (1, 2)
    assert (body["candidatePassed"], body["candidateTotal"]) == (2, 2)
    assert seen == [[INPUTS["b"]]]
    assert {r["input"] for r in body["results"]} == set(INPUTS.values())


async def test_employee_without_version_refused_plainly(app):
    """An AI employee with no version (none was backfilled) gets its own sentence, never one
    about builds, from Improve and from a saved test run."""
    c, oid = await _login(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    async with app.state.sessionmaker() as s:
        for v in await _versions(app, pid):
            await s.delete(await s.get(AgentVersion, v.id))
        await s.commit()
    r = await c.post(f"/api/projects/{pid}/improvements", json={})
    assert (r.status_code, r.json()["detail"]) == (409, EMPLOYEE_NO_VERSION)
    r = await c.post(f"/api/projects/{pid}/cases/runs", json={"version": 1})
    assert (r.status_code, r.json()["detail"]) == (409, EMPLOYEE_NO_VERSION)


def test_the_improver_sees_an_employees_tools_and_apps(app):
    from zerolag.employees.plan import EmployeePlan

    def plan(apps):
        return EmployeePlan.model_validate(
            {
                "role": {"name": "N", "goals": ["g"], "instructions": "i"},
                "apps": apps,
                "approvals": "a",
            }
        )

    none = improve_run._employee_tools(app, plan([]))
    assert "web_search" in none and "app_run" not in none
    assert none[-1] == "(no apps: the app tools reach none)"
    gmail = improve_run._employee_tools(app, plan([{"app": "gmail", "actions": None}]))
    assert "app_run" in gmail and gmail[-1] == "gmail (app)"
