"""Saved test sets: copied from builds, CRUD with sealed storage, the judge check."""

import json

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_changes_routes import _two_versions  # noqa: F401
from test_generate_build import _login, _project
from test_generate_runner import CASES
from test_runtime_preview import Upstream, agents  # noqa: F401
from test_versions import _finish_build, _new_build

from zerolag.generate.cases import parse_cases
from zerolag.generate.models import BuildFile
from zerolag.versions import cases as saved
from zerolag.versions.models import SavedCase

JUDGE = {
    "example": 0,
    "input": "hi",
    "checks": [{"kind": "judge", "rubric": "Asks for the order number first."}],
}
OTHER = {"example": 1, "input": "hello there", "checks": [{"kind": "contains", "value": "hi"}]}


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _ready_build(app, pid: str, oid: str, cases: str | None = CASES) -> str:
    bid = await _new_build(app, pid, oid, 1)
    if cases is not None:
        async with app.state.sessionmaker() as s:
            s.add(BuildFile(build_id=bid, path="tests/cases.yaml", content=cases))
            await s.commit()
    await _finish_build_with(app, pid, bid)
    return bid


async def _finish_build_with(app, pid: str, bid: str) -> None:
    await _finish_build(app, pid, bid, "ready")


async def _rows(app, pid: str) -> list[SavedCase]:
    async with app.state.sessionmaker() as s:
        return list(await s.scalars(select(SavedCase).where(SavedCase.project_id == pid)))


async def test_build_cases_join_the_saved_set_once(app):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    await _ready_build(app, pid, oid)
    assert len(await _rows(app, pid)) == 3
    await _ready_build(app, pid, oid)
    rows = await _rows(app, pid)
    assert len(rows) == 3 and {r.source for r in rows} == {"build"}
    body = (await c.get(f"/api/projects/{pid}/cases")).json()
    assert [x["case"]["example"] for x in body["cases"]] == [0, 1, 2]
    assert set(body["cases"][0]) == {"id", "source", "pool", "case", "createdAt", "updatedAt"}
    assert body["cases"][0]["pool"] == "learn"
    assert body["cases"][0]["id"].startswith("cas_")
    async with app.state.sessionmaker() as s:
        loaded = await saved.load_cases(s, app, pid)
    assert [(case.example, pool) for _id, case, pool in loaded] == [
        (0, "learn"),
        (1, "learn"),
        (2, "learn"),
    ]


async def test_crud_round_trip_and_changes(app):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    url = f"/api/projects/{pid}/cases"
    assert (await c.get(url)).json() == {"cases": []}
    r = await c.post(url, json={"case": JUDGE})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert r.json()["source"] == "owner" and r.json()["case"]["checks"][0]["kind"] == "judge"
    r = await c.put(f"{url}/{cid}", json={"case": OTHER})
    assert r.status_code == 200, r.text
    assert r.json()["case"]["input"] == "hello there"
    assert (await c.delete(f"{url}/{cid}")).status_code == 204
    assert (await c.get(url)).json() == {"cases": []}
    changes = (await c.get(f"/api/projects/{pid}/changes")).json()["changes"]
    assert [(x["kind"], x["summary"]) for x in changes] == [
        ("case_removed", "Removed a saved test case."),
        ("case_edited", "Edited a saved test case."),
        ("case_added", "Added a saved test case."),
    ]


async def test_task_agent_is_refused(app):
    c, oid = await _login(app)
    pid = await _project(
        app, oid, status="ready", template="task", task={"shape": "research"}, tools=["calculator"]
    )
    for r in (
        await c.get(f"/api/projects/{pid}/cases"),
        await c.post(f"/api/projects/{pid}/cases", json={"case": OTHER}),
    ):
        assert r.status_code == 409
        assert r.json()["detail"] == "Saved test sets are for chat and io agents and AI employees."


async def test_cap_and_duplicate(app):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    url = f"/api/projects/{pid}/cases"
    assert (await c.post(url, json={"case": OTHER})).status_code == 201
    r = await c.post(url, json={"case": OTHER})
    assert (r.status_code, r.json()["detail"]) == (409, "That test case is already saved.")
    async with app.state.sessionmaker() as s:
        for i in range(2, 201):
            case = {"example": i, "input": f"q{i}", "checks": [{"kind": "contains", "value": "x"}]}
            await saved.add_case(s, app.state.settings, pid, oid, "owner", case)
        await s.commit()
    assert len(await _rows(app, pid)) == 200
    r = await c.post(url, json={"case": JUDGE})
    assert r.status_code == 409
    assert r.json()["detail"] == "This agent has 200 saved test cases. Remove one first."


async def test_judge_is_for_saved_sets_only(app):
    with pytest.raises(ValueError) as e:
        parse_cases(json.dumps([JUDGE]), (), "chat")
    assert str(e.value) == "judge checks are only for saved test sets."
    assert len(parse_cases(json.dumps([JUDGE]), (), "chat", allow_judge=True)) == 1
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    bad = {"case": {"example": 0, "input": "hi", "checks": [{"kind": "judge", "rubric": ""}]}}
    r = await c.post(f"/api/projects/{pid}/cases", json=bad)
    assert r.status_code == 422 and "rubric" in r.json()["detail"]
    r = await c.post(f"/api/projects/{pid}/cases", json={"case": "nope"})
    assert r.status_code == 422


async def test_case_is_sealed_at_rest(app):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    case = {**OTHER, "input": "a very distinctive customer sentence"}
    assert (await c.post(f"/api/projects/{pid}/cases", json={"case": case})).status_code == 201
    (row,) = await _rows(app, pid)
    assert "distinctive" not in row.case_ciphertext
    assert row.case_hash == saved.case_hash(case)


async def test_another_owner_gets_404(app):
    a, aid = await _login(app)
    b, _bid = await _login(app)
    pid = await _project(app, aid, status="ready")
    cid = (await a.post(f"/api/projects/{pid}/cases", json={"case": OTHER})).json()["id"]
    url = f"/api/projects/{pid}/cases"
    for r in (
        await b.get(url),
        await b.post(url, json={"case": JUDGE}),
        await b.put(f"{url}/{cid}", json={"case": JUDGE}),
        await b.delete(f"{url}/{cid}"),
    ):
        assert r.status_code == 404
    assert len(await _rows(app, pid)) == 1


async def test_a_failing_copy_never_blocks_the_build(app, monkeypatch):
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")

    async def boom(*_a, **_k):
        raise RuntimeError("secret case text must not be logged")

    monkeypatch.setattr(saved, "add_case", boom)
    bid = await _ready_build(app, pid, oid)
    async with app.state.sessionmaker() as s:
        from zerolag.generate.models import Build
        from zerolag.versions.models import AgentVersion

        assert (await s.get(Build, bid)).status == "ready"
        versions = list(await s.scalars(select(AgentVersion).where(AgentVersion.project_id == pid)))
    assert [v.build_id for v in versions] == [bid]
    assert await _rows(app, pid) == []


async def test_an_integrity_clash_during_the_copy_keeps_the_version(app, monkeypatch):
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    real = saved.add_case

    async def clash(db, settings, project_id, owner_id, source, case):
        await real(db, settings, project_id, owner_id, source, case)
        return await real(db, settings, project_id, owner_id, source, case)  # same hash

    monkeypatch.setattr(saved, "add_case", clash)
    bid = await _ready_build(app, pid, oid)
    async with app.state.sessionmaker() as s:
        from zerolag.versions.models import AgentVersion

        versions = list(await s.scalars(select(AgentVersion).where(AgentVersion.project_id == pid)))
    assert [v.build_id for v in versions] == [bid]
    assert await _rows(app, pid) == []


async def test_routes_say_so_plainly_without_a_key(app):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    url = f"/api/projects/{pid}/cases"
    assert (await c.post(url, json={"case": OTHER})).status_code == 201
    cid = (await c.get(url)).json()["cases"][0]["id"]
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": SecretStr("")})
    for r in (
        await c.get(url),
        await c.post(url, json={"case": JUDGE}),
        await c.put(f"{url}/{cid}", json={"case": JUDGE}),
    ):
        assert r.status_code == 409
        assert r.json()["detail"] == "Saved test cases need ZEROLAG_SECRET_KEY set."


async def test_unreadable_ciphertext_is_a_plain_409(app):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    url = f"/api/projects/{pid}/cases"
    assert (await c.post(url, json={"case": OTHER})).status_code == 201
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    r = await c.get(url)
    assert r.status_code == 409
    assert r.json()["detail"] == "A saved test case can't be read; check ZEROLAG_SECRET_KEY."


def test_evaluate_ignores_judge_checks():
    from zerolag.generate.cases import Case, evaluate

    case = Case.model_validate(JUDGE)
    assert evaluate(case, "anything at all") == []
