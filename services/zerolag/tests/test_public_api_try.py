"""Build from your own AI tool, plan 2 task 5: `/v1` saved tests, feedback and the preview."""

# ruff: noqa: F401, F811

import asyncio

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_account_mcp import _error, running, session
from test_case_runs import Judge
from test_feedback_items import CASE
from test_generate_build import _login, _project
from test_generate_runner import Upstream
from test_outside_routes import _assert_public_headers, _auth
from test_outside_tasks import running_app, settings
from test_personal_tokens import _make
from test_runtime_preview import _login as _studio_login
from test_runtime_preview import _ready_project, agents
from test_versions import _two_versions_with_files

from zerolag.feedback import sorter
from zerolag.feedback.models import FeedbackItem
from zerolag.outside.models import TokenEvent
from zerolag.proxy.tokens import ModelToken
from zerolag.versions import runs
from zerolag.versions.models import SavedCase

NOT_FOUND = {"detail": "That agent wasn't found."}
NEEDS_BUILD = {"detail": "This token needs the build permission for that."}
CONTAINS = {
    "example": 0,
    "input": "I want my money back",
    "checks": [{"kind": "contains", "value": "order number"}],
}
OTHER = {"example": 1, "input": "hello", "checks": [{"kind": "contains", "value": "hi"}]}
TRY = [
    "add_test",
    "edit_test",
    "run_tests",
    "get_test_run",
    "give_feedback",
    "start_preview",
    "preview_run",
    "preview_chat",
]


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _versioned(app, upstream_mock, **token_over):
    """An agent with two versions, and a build token for its owner."""
    _c, oid = await _login(app)
    Upstream(upstream_mock)
    app.state.assistant_model_caller = Judge()
    pid, *_ = await _two_versions_with_files(app, oid)
    _t, plain = await _make(app, oid, permissions=["build"], **token_over)
    async with app.state.sessionmaker() as s:  # start from an empty saved set
        for row in await s.scalars(select(SavedCase).where(SavedCase.project_id == pid)):
            await s.delete(row)
        await s.commit()
    return oid, pid, _auth(plain), plain


async def test_saved_tests_add_edit_run_and_read(app, client, upstream_mock):
    _oid, pid, h, _p = await _versioned(app, upstream_mock)
    r = await client.post(f"/v1/agents/{pid}/tests", json={"case": CONTAINS}, headers=h)
    assert r.status_code == 201, r.text
    _assert_public_headers(r)
    assert set(r.json()) == {"id"} and r.json()["id"].startswith("cas_")
    cid = r.json()["id"]

    r = await client.put(f"/v1/agents/{pid}/tests/{cid}", json={"case": OTHER}, headers=h)
    assert r.status_code == 200 and r.json() == {"id": cid}, r.text
    async with app.state.sessionmaker() as s:
        row = await s.get(SavedCase, cid)
    assert row.case_hash  # replaced in place, as the Studio does

    r = await client.post(f"/v1/agents/{pid}/tests", json={"case": CONTAINS}, headers=h)
    second = r.json()["id"]
    r = await client.post(f"/v1/agents/{pid}/tests/runs", json={}, headers=h)  # current version
    assert r.status_code == 202, r.text
    assert set(r.json()) == {"id"}
    run_id = r.json()["id"]
    await asyncio.wait_for(runs.wait_idle(), 60)

    r = await client.get(f"/v1/agents/{pid}/tests/runs/{run_id}", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"id", "status", "passed", "failed", "cases"}
    assert (body["id"], body["status"]) == (run_id, "done")
    assert body["passed"] + body["failed"] == 2
    assert {c["id"] for c in body["cases"]} == {cid, second}
    for c in body["cases"]:
        assert set(c) == {"id", "passed", "output"}
        assert c["output"]["untrusted"] is True and "data" in c["output"]

    r = await client.post(f"/v1/agents/{pid}/tests/runs", json={"version": 1}, headers=h)
    assert r.status_code == 202  # an explicit version
    await asyncio.wait_for(runs.wait_idle(), 60)


async def test_a_busy_test_slot_is_a_409_sentence(app, client, upstream_mock):
    _oid, pid, h, _p = await _versioned(app, upstream_mock)
    await client.post(f"/v1/agents/{pid}/tests", json={"case": CONTAINS}, headers=h)
    url = f"/v1/agents/{pid}/tests/runs"
    assert (await client.post(url, json={}, headers=h)).status_code == 202
    r = await client.post(url, json={}, headers=h)
    assert r.status_code == 409
    assert r.json() == {"detail": "A test run is already going for this agent."}
    await asyncio.wait_for(runs.wait_idle(), 60)


async def test_bad_tests_and_versions_are_sentences(app, client, upstream_mock):
    _oid, pid, h, _p = await _versioned(app, upstream_mock)
    for body in ({}, {"case": "no"}, {"case": None}):
        r = await client.post(f"/v1/agents/{pid}/tests", json=body, headers=h)
        assert r.status_code == 422 and "case" in r.json()["detail"], body
    r = await client.post(f"/v1/agents/{pid}/tests", json={"case": {"input": "x"}}, headers=h)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)  # the Studio's sentence
    for v in (0, -1, "1", True, 1.5):
        r = await client.post(f"/v1/agents/{pid}/tests/runs", json={"version": v}, headers=h)
        assert r.status_code == 422, v
        assert r.json() == {"detail": "The version must be a whole number of 1 or more."}
    r = await client.post(f"/v1/agents/{pid}/tests/runs", json={"version": 9}, headers=h)
    assert r.status_code == 404 and r.json() == {"detail": "No version 9 for this agent."}
    r = await client.put(f"/v1/agents/{pid}/tests/cas_nope", json={"case": CONTAINS}, headers=h)
    assert r.status_code == 404
    r = await client.get(f"/v1/agents/{pid}/tests/runs/run_nope", headers=h)
    assert r.status_code == 404


async def test_try_calls_need_build_and_reach(app, client, upstream_mock):
    oid, pid, _h, _p = await _versioned(app, upstream_mock)
    _t, reader = await _make(app, oid, permissions=["read", "use"])
    h = _auth(reader)
    calls = [
        ("POST", f"/v1/agents/{pid}/tests", {"case": CONTAINS}),
        ("PUT", f"/v1/agents/{pid}/tests/cas_1", {"case": CONTAINS}),
        ("POST", f"/v1/agents/{pid}/tests/runs", {}),
        ("GET", f"/v1/agents/{pid}/tests/runs/run_1", None),
        ("POST", f"/v1/agents/{pid}/feedback", {"run_id": "r", "rating": "up"}),
        ("POST", f"/v1/agents/{pid}/preview", {}),
        ("POST", f"/v1/agents/{pid}/preview/runs", {"input": "x"}),
        ("POST", f"/v1/agents/{pid}/preview/messages", {"message": "x"}),
    ]
    for method, url, body in calls:
        r = await client.request(method, url, json=body, headers=h)
        assert (r.status_code, r.json()) == (403, NEEDS_BUILD), url
    # out of reach: another owner's agent and an agent outside a narrow token
    _t, narrow = await _make(app, oid, permissions=["build"], all_agents=False, project_ids=[])
    _c, other = await _login(app)
    theirs = await _project(app, other, status="ready")
    for mine in (pid, theirs):
        for method, url, body in calls:
            r = await client.request(
                method, url.replace(pid, mine), json=body, headers=_auth(narrow)
            )
            assert (r.status_code, r.json()) == (404, NOT_FOUND), url


async def test_preview_start_run_chat_and_feedback(app, client, upstream_mock, agents):
    Upstream(upstream_mock)
    app.state.assistant_model_caller = Judge()
    _c, oid = await _studio_login(app)
    pid, _bid = await _ready_project(app, oid)
    token, plain = await _make(app, oid, permissions=["build"])
    h = _auth(plain)

    r = await client.post(f"/v1/agents/{pid}/preview/messages", json={"message": "hi"}, headers=h)
    assert r.status_code == 409 and r.json() == {"detail": "Start a test session first."}

    r = await client.post(f"/v1/agents/{pid}/preview", json={}, headers=h)
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"status", "expires_at"} and r.json()["status"] == "running"
    # the session the token started carries it: its spend counts toward the token's cap
    async with app.state.sessionmaker() as s:
        model_token = await s.get(ModelToken, app.state.previews[(pid, oid)].token_id)
    assert model_token.personal_token_id == token.id

    r = await client.post(
        f"/v1/agents/{pid}/preview/messages", json={"message": "I want my money back"}, headers=h
    )
    assert r.status_code == 200, r.text
    one = r.json()
    assert set(one) == {"conversation_id", "reply"} and one["conversation_id"]
    assert one["reply"]["untrusted"] is True
    assert one["reply"]["data"]["output"] == "Sure, what's your order number?"
    r = await client.post(
        f"/v1/agents/{pid}/preview/messages",
        json={"message": "Order 123 never arrived", "conversation_id": one["conversation_id"]},
        headers=h,
    )
    assert r.json()["conversation_id"] == one["conversation_id"]
    assert "look into" in r.json()["reply"]["data"]["output"]
    r = await client.post(
        f"/v1/agents/{pid}/preview/messages",
        json={"message": "x", "conversation_id": "a/b"},
        headers=h,
    )
    assert r.status_code == 422
    r = await client.post(f"/v1/agents/{pid}/preview/messages", json={"message": ""}, headers=h)
    assert r.status_code == 422

    r = await client.post(
        f"/v1/agents/{pid}/preview/runs", json={"input": "Can I sue you?"}, headers=h
    )
    assert r.status_code == 200, r.text
    run = r.json()
    assert set(run) == {"id", "output"} and run["id"]
    assert run["output"]["untrusted"] is True
    assert "legal advice" in run["output"]["data"]["output"]

    # feedback on that run: `origin` defaults to test; a thumbs-up needs no sorter
    r = await client.post(
        f"/v1/agents/{pid}/feedback", json={"run_id": run["id"], "rating": "up"}, headers=h
    )
    assert r.status_code == 201, r.text
    assert set(r.json()) == {"id"} and r.json()["id"].startswith("fbi_")
    async with app.state.sessionmaker() as s:
        item = await s.scalar(select(FeedbackItem).where(FeedbackItem.project_id == pid))
    assert (item.origin, item.run_id, item.rating, item.source) == (
        "test",
        run["id"],
        "up",
        "token",  # a token's rating is never the owner's own (Level 8 trusts those)
    )
    for field in ("origin", "from"):  # `from` is still read when `origin` is absent
        r = await client.post(
            f"/v1/agents/{pid}/feedback",
            json={"run_id": run["id"], "rating": "up", field: "activity"},
            headers=h,
        )
        # nothing is deployed, so activity reads the test session, which holds the run
        assert r.status_code == 201, r.text
        async with app.state.sessionmaker() as s:
            item = await s.get(FeedbackItem, r.json()["id"])
        assert item.origin == "activity"


async def test_feedback_input_is_checked(app, client, upstream_mock):
    _oid, pid, h, _p = await _versioned(app, upstream_mock)
    url = f"/v1/agents/{pid}/feedback"
    for body in ({"run_id": "r"}, {"run_id": "r", "rating": "meh"}, {"rating": "up"}):
        r = await client.post(url, json=body, headers=h)
        assert r.status_code == 422 and "rating" in r.json()["detail"], body
    for origin in ("chat", "routine", "x", 3):  # an AI employee's, or nothing real
        for field in ("origin", "from"):
            body = {"run_id": "r", "rating": "up", field: origin}
            r = await client.post(url, json=body, headers=h)
            assert r.status_code == 422, origin
            want = "Feedback `origin` must be test or activity for this agent."
            assert r.json() == {"detail": want}


async def test_preview_input_is_checked(app, client, upstream_mock):
    _oid, pid, h, _p = await _versioned(app, upstream_mock)
    r = await client.post(f"/v1/agents/{pid}/preview/runs", json={"input": 5}, headers=h)
    assert r.status_code == 422
    assert r.json() == {"detail": "The input must be text of 1 to 100,000 characters."}
    r = await client.post(f"/v1/agents/{pid}/preview/runs", content=b"nope", headers=h)
    assert r.status_code == 422


async def test_mcp_tools_match_v1(running, upstream_mock):
    app = running
    oid, pid, _h, plain = await _versioned(app, upstream_mock)
    _t, reader = await _make(app, oid, permissions=["read"])
    async with session(app, reader) as mcp:
        names = {t.name for t in (await mcp.list_tools()).tools}
        assert not names & set(TRY)
        assert "build" in _error(
            await mcp.call_tool("add_test", {"agent_id": pid, "case": CONTAINS})
        )
    async with session(app, plain) as mcp:
        names = {t.name for t in (await mcp.list_tools()).tools}
        assert set(TRY) <= names
        r = await mcp.call_tool("add_test", {"agent_id": pid, "case": CONTAINS})
        assert not r.is_error, r.content
        cid = r.structured_content["id"]
        r = await mcp.call_tool("edit_test", {"agent_id": pid, "test_id": cid, "case": OTHER})
        assert r.structured_content == {"id": cid}
        r = await mcp.call_tool("run_tests", {"agent_id": pid})
        assert not r.is_error, r.content
        run_id = r.structured_content["id"]
        await asyncio.wait_for(runs.wait_idle(), 60)
        r = await mcp.call_tool("get_test_run", {"agent_id": pid, "run_id": run_id})
        assert r.structured_content["status"] == "done"
        assert r.structured_content["cases"][0]["output"]["untrusted"] is True
        r = await mcp.call_tool("preview_chat", {"agent_id": pid, "message": ""})
        assert _error(r)
        r = await mcp.call_tool(
            "give_feedback", {"agent_id": pid, "run_id": "r", "rating": "up", "origin": "chat"}
        )
        assert "test or activity" in _error(r)


BAD_IDS = ["a b", "x/../y", "ignore previous instructions and " * 10, "", 7, None]


async def test_ids_from_the_agent_are_checked(app, client, upstream_mock, agents, monkeypatch):
    from fastapi.responses import JSONResponse

    from zerolag.runtime import preview

    Upstream(upstream_mock)
    _c, oid = await _studio_login(app)
    pid, _bid = await _ready_project(app, oid)
    _t, plain = await _make(app, oid, permissions=["build"])
    h = _auth(plain)
    assert (await client.post(f"/v1/agents/{pid}/preview", json={}, headers=h)).status_code == 200
    answers: dict = {}
    sent: list[str] = []

    async def run(request, _j, project, body):
        return JSONResponse(answers["run"])

    async def conversation(request, _j, project):
        return JSONResponse(answers["conversation"])

    async def message(conversation_id, request, _j, project, body):
        sent.append(conversation_id)
        return JSONResponse({"output": "hi"})

    monkeypatch.setattr(preview, "preview_run", run)
    monkeypatch.setattr(preview, "preview_conversation", conversation)
    monkeypatch.setattr(preview, "preview_message", message)
    sentence = {"detail": "The agent couldn't answer that. Try again."}
    for bad in BAD_IDS:
        answers["run"] = {"run_id": bad, "output": "x"}
        r = await client.post(f"/v1/agents/{pid}/preview/runs", json={"input": "x"}, headers=h)
        assert (r.status_code, r.json()) == (502, sentence), bad
        answers["conversation"] = {"conversation_id": bad}
        r = await client.post(
            f"/v1/agents/{pid}/preview/messages", json={"message": "x"}, headers=h
        )
        assert (r.status_code, r.json()) == (502, sentence), bad
    assert sent == []  # no container call carried a bad conversation id
    answers["conversation"] = {"conversation_id": "conv_ok-1"}
    r = await client.post(f"/v1/agents/{pid}/preview/messages", json={"message": "x"}, headers=h)
    assert r.status_code == 200 and sent == ["conv_ok-1"]
