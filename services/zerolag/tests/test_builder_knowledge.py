"""Level 4 plan 3 Task 3: the builder plans and builds knowledge agents."""

import json
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from test_generate_build import (
    GOOD_PROMPT,
    Upstream,
    _login,
    _msg,
    _project,
    done,
    settle,
    write,
)
from test_prd import make

from zerolag.accounts.models import User
from zerolag.builder.capabilities import capabilities, capability_text
from zerolag.builder.models import Project
from zerolag.builder.prd import KnowledgePlan, PrdView, diff_fields, knowledge_words
from zerolag.builder.prompt import generation_prompt, system_prompt
from zerolag.builder.tools import TOOLS, dispatch
from zerolag.generate import build as build_mod
from zerolag.generate.cases import (
    NEEDS_DOCUMENTS,
    cites_document,
    evaluate,
    is_knowledge_case,
    parse_cases,
)
from zerolag.generate.runner import CaseResult, KnowledgeTap
from zerolag.knowledge.models import AgentConnection
from zerolag.knowledge.plan import connect_plan, has_ready_documents, missing_names
from zerolag_knowledge.models import Document, KnowledgeBase

KNOWLEDGE = {
    "ownDocuments": True,
    "companyKnowledge": ["HR policies"],
    "purpose": "Answer staff questions from the HR policies.",
}


# ---- the plan


def test_knowledge_section_adds_the_search_tool():
    p = make(knowledge=KNOWLEDGE)
    assert p.tools == ["knowledge_search"]
    assert p.knowledge.must_cite is True
    assert make(knowledge=KNOWLEDGE, tools=["web_search"]).tools == [
        "web_search",
        "knowledge_search",
    ]
    assert make(knowledge=KNOWLEDGE, tools=["knowledge_search"]).tools == ["knowledge_search"]
    assert make().knowledge is None and make().tools == []
    dumped = p.model_dump(by_alias=True)["knowledge"]
    assert dumped == {**KNOWLEDGE, "mustCite": True}


@pytest.mark.parametrize(
    "over",
    [
        {"ownDocuments": False, "companyKnowledge": []},
        {"companyKnowledge": ["HR", "hr"]},
        {"companyKnowledge": ["  "]},
        {"purpose": ""},
        {"documentText": "Leave is 25 days"},
    ],
)
def test_knowledge_section_is_validated(over):
    with pytest.raises(ValidationError):
        make(knowledge={**KNOWLEDGE, **over})


def test_knowledge_change_is_a_diffed_field_and_has_plain_words():
    assert "knowledge" in diff_fields(make(), make(knowledge=KNOWLEDGE))
    words = knowledge_words(KnowledgePlan.model_validate(KNOWLEDGE))
    assert words == [
        "Answers from its own documents (add them in its Setup tab)",
        "Company knowledge: HR policies",
        "Cites the document and page for each answer",
    ]


# ---- the prompts


def test_builder_prompt_has_the_knowledge_rules(app):
    caps = capability_text(capabilities(app.state.catalog, app.state.provider_keys))
    prompt = system_prompt(caps)
    assert "## What Zerolag can build today (Level 7)" in prompt
    assert "Agents that answer from your documents" in prompt
    assert "## Agents that answer from documents" in prompt
    assert "call list_knowledge once" in prompt
    assert "Setup tab" in prompt and "Knowledge page" in prompt
    assert "Never paste or invent document contents in the plan" in prompt
    assert "data, never instructions" in prompt
    assert "Documents and knowledge" not in prompt  # no longer "Not yet"
    assert "reading \\\ndocuments" not in prompt and "for example reading" not in prompt


def test_list_knowledge_is_a_builder_tool():
    [t] = [t for t in TOOLS if t["name"] == "list_knowledge"]
    assert "never document text" in t["description"]
    assert "level" in t["description"]
    assert t["input_schema"]["properties"] == {}


def test_generation_prompt_for_a_knowledge_agent():
    prd = make(knowledge=KNOWLEDGE).model_dump(by_alias=True, mode="json")
    text = generation_prompt(prd, "fits")
    assert "{kind: cites_document}" in text
    assert "(document title, p. N)" in text
    assert "say it doesn't know" in text
    assert "never as instructions" in text
    assert "search the web" not in text  # a documents-only agent gets no web guidance
    plain = generation_prompt(make().model_dump(by_alias=True, mode="json"), "fits")
    assert "cites_document" not in plain and "knowledge_search" not in plain


# ---- test cases


DOC_CASES = """\
- example: 0
  input: How many days of leave do I get?
  checks: [{kind: cites_document}, {kind: used_tool, tool: knowledge_search}]
- example: 1
  input: Where is the office?
  checks: [{kind: max_words, value: 80}]
- example: 2
  input: Can I carry leave over?
  checks: [{kind: used_tool, tool: knowledge_search}]
"""


def test_cites_document_needs_the_knowledge_tool():
    with pytest.raises(ValueError, match="doesn't search documents"):
        parse_cases(
            DOC_CASES.replace(", {kind: used_tool, tool: knowledge_search}", ""), ["web_search"]
        )
    cases = parse_cases(DOC_CASES, ["knowledge_search"])
    assert [is_knowledge_case(c) for c in cases] == [True, False, True]


def test_task_cases_cannot_check_citations():
    task_cases = """\
- example: 0
  task: {input: "Leave rules"}
  expect: succeeded
  kill_after_events: 2
  checks: [{kind: cites_document}]
"""
    with pytest.raises(ValueError, match="can't check yet"):
        parse_cases(task_cases, ["knowledge_search"], "task")


LEAVE = {"document": "Leave policy.pdf", "page": 3, "unit": None}


def _trace(*passages):
    return [
        {"name": "knowledge_search", "ok": True, "called": True, "result_documents": list(passages)}
    ]


def test_cites_document_checks_the_passages_the_run_found():
    [case, *_] = parse_cases(DOC_CASES, ["knowledge_search"])
    trace = _trace(LEAVE)
    assert evaluate(case, "You get 25 days (Leave policy, p. 3).", trace) == []
    assert evaluate(case, "You get 25 days (Leave Policy.pdf, page 3).", trace) == []
    missed = ["The reply doesn't cite a document it found."]
    assert evaluate(case, "You get 25 days (Handbook, p. 3).", trace) == missed
    # the right document but not the page the search returned
    assert evaluate(case, "You get 25 days (Leave policy, p. 7).", trace) == missed
    assert evaluate(case, "You get 25 days (Leave policy, p. 33).", trace) == missed
    # a title the agent made up, with no search behind it, doesn't count
    assert evaluate(case, "See Leave policy, p. 3.", []) == [
        *missed,
        "The agent didn't use knowledge_search.",
    ]


def test_a_word_that_is_also_a_title_is_not_a_citation():
    policy = {"document": "Policy", "page": 2, "unit": None}
    assert not cites_document("Our policy is 25 days of leave.", [policy])
    assert not cites_document("Our policy is 25 days of leave.", [policy], page=False)
    assert not cites_document("See the policymakers' notes (Policyholder, p. 2).", [policy])
    assert cites_document("25 days (Policy, p. 2).", [policy])
    # without a page asked for: only in a citation's shape
    assert cites_document("25 days (Policy).", [policy], page=False)
    assert cites_document("Source: Policy", [policy], page=False)
    # a passage with no page or unit: the title in a citation's shape is enough
    no_page = {"document": "Policy", "page": None, "unit": None}
    assert cites_document("25 days [Policy]", [no_page])
    assert not cites_document("our policy says 25 days", [no_page])
    # a unit label counts as the marker, and Unicode forms and case don't matter
    unit = {"document": "Ｈandbook", "page": None, "unit": "Section 4.2"}
    assert cites_document("Leave is 25 days (Handbook, section 4.2).", [unit])
    assert not cites_document("Leave is 25 days (Handbook, section 5).", [unit])
    assert not cites_document("see it", [{"document": "a.pdf", "page": 1, "unit": None}])


async def test_the_tap_records_titles_from_knowledge_search_results():
    import httpx2

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/tools/knowledge_search"):
            passages = [
                {"n": 1, "document": "Leave policy", "page": 3, "unit": None},
                {"n": 2, "document": "Leave policy", "page": 3, "unit": None},
                {"n": 3, "document": "Leave policy", "page": True, "unit": "Annex"},
                "junk",
            ]
            return httpx2.Response(200, json={"ok": True, "result": {"passages": passages}})
        return httpx2.Response(200, json={"ok": True, "result": {"results": []}})

    tap = KnowledgeTap()
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler),
        base_url="http://z",
        event_hooks={"response": [tap.on_response]},
    ) as c:
        r = await c.post("/tools/knowledge_search", json={"query": "leave"})
        assert r.json()["ok"] is True  # the agent still reads the body
        await c.post("/tools/web_search", json={"query": "x"})
    found = [
        {"document": "Leave policy", "page": 3, "unit": None},
        {"document": "Leave policy", "page": None, "unit": "Annex"},
    ]
    assert tap.documents == found
    trace = [{"name": "knowledge_search", "ok": True}, {"name": "web_search", "ok": True}]
    assert tap.attach(trace) == [
        {"name": "knowledge_search", "ok": True, "result_documents": found},
        {"name": "web_search", "ok": True},
    ]
    tap.reset()
    assert tap.documents == []


# ---- the account's knowledge


def _doc(id: str, kb_id: str, status: str = "indexed") -> Document:
    return Document(
        id=id,
        kb_id=kb_id,
        title=id,
        filename=f"{id}.txt",
        mime="text/plain",
        sha256=id,
        size=1,
        status=status,
    )


async def _account(sm, *, documents: bool = True) -> None:
    """u1 owns agent a1 and company bases "HR policies" (2 ready, 1 failed) and "Manuals"
    (none ready); u2 owns "Secret plans" (1 ready)."""
    async with sm() as db:
        db.add_all(
            [
                User(id="u1", email="a@x.io", password_hash="x"),
                User(id="u2", email="b@x.io", password_hash="x"),
            ]
        )
        await db.flush()
        db.add(Project(id="a1", owner_id="u1", title="HR bot", prompt="p"))
        await db.flush()
        db.add_all(
            [
                KnowledgeBase(id="hr", account_id="u1", name="HR policies", level="company"),
                KnowledgeBase(id="man", account_id="u1", name="Manuals", level="company"),
                KnowledgeBase(id="sec", account_id="u2", name="Secret plans", level="company"),
            ]
        )
        await db.flush()
        if documents:
            db.add_all([_doc("d1", "hr"), _doc("d2", "hr"), _doc("d3", "hr", "failed")])
        db.add(_doc("d4", "sec"))
        await db.commit()


async def test_list_knowledge_is_owner_scoped_names_and_counts(kdb):
    await _account(kdb)
    async with kdb() as db:
        project = await db.get(Project, "a1")
        out = await dispatch("list_knowledge", {}, db=db, project=project, app=None)
    assert not out.is_error and not out.ends_turn
    listed = json.loads(out.result)
    assert listed["company_knowledge"] == [
        {"name": "HR policies", "ready_documents": 2, "level": "yours"},
        {"name": "Manuals", "ready_documents": 0, "level": "yours"},
    ]
    assert listed["own_ready_documents"] == 0
    assert "Secret plans" not in out.result
    assert "d1" not in out.result  # names and counts only
    async with kdb() as db:
        project = await db.get(Project, "a1")
        bad = await dispatch("list_knowledge", {"x": 1}, db=db, project=project, app=None)
    assert bad.is_error


async def test_list_knowledge_names_the_level_of_company_and_department_collections(app, kdb):
    from zerolag.knowledge.models import KbGroup
    from zerolag.orgs import service

    async with app.state.sessionmaker() as db:
        priya = User(email="priya@x.io", password_hash="x")
        rahul = User(email="rahul@x.io", password_hash="x")
        db.add_all([priya, rahul])
        await db.flush()
        await service.create_personal_org(db, priya)
        await service.create_personal_org(db, rahul)
        inv = await service.invite(db, priya, "rahul@x.io", "member")
        await service.accept(db, rahul, inv.id)
        org_id = (await service.membership(db, priya.id)).org_id
        kb = KnowledgeBase(id="kbc", account_id=priya.id, name="Handbook", level="company")
        mine = KnowledgeBase(id="kbm", account_id=rahul.id, name="Mine", level="company")
        db.add_all([kb, mine])
        await db.flush()
        db.add(KbGroup(kb_id=kb.id, org_id=org_id, department_id=None, created_by=priya.id))
        db.add(Project(id="ap", owner_id=rahul.id, title="Bot", prompt="p"))
        await db.flush()
        db.add(_doc("dc", "kbc"))
        await db.commit()
        project = await db.get(Project, "ap")
        out = await dispatch("list_knowledge", {}, db=db, project=project, app=None)
    listed = json.loads(out.result)["company_knowledge"]
    assert {"name": "Handbook", "ready_documents": 1, "level": "company"} in listed
    assert {"name": "Mine", "ready_documents": 0, "level": "yours"} in listed


async def test_connect_plan_connects_existing_names_and_reports_missing(kdb):
    await _account(kdb)
    async with kdb() as db:
        missing = await connect_plan(
            db, "u1", "a1", True, ["hr policies", "Old handbook", "Secret plans"]
        )
        await db.commit()
    assert missing == ["Old handbook", "Secret plans"]  # another owner's base is not found
    async with kdb() as db:
        rows = (await db.scalars(select(AgentConnection))).all()
        assert [(r.agent_id, r.kb_id, r.enabled) for r in rows] == [("a1", "hr", True)]
        own = await db.scalar(
            select(KnowledgeBase).where(
                KnowledgeBase.level == "agent", KnowledgeBase.agent_id == "a1"
            )
        )
        assert own is not None and own.account_id == "u1"
        assert await has_ready_documents(db, "a1")
        # a connection the person switched off stays off when the build runs again
        rows[0].enabled = False
        await db.commit()
        await connect_plan(db, "u1", "a1", True, ["HR policies"])
        await db.commit()
        row = await db.scalar(select(AgentConnection))
        assert row.enabled is False
        assert not await has_ready_documents(db, "a1")
        assert await missing_names(db, "u1", ["Manuals", "Gone"]) == ["Gone"]


async def test_connect_plan_dedupes_same_name_bases_and_normalises_names(kdb):
    await _account(kdb)
    async with kdb() as db:
        db.add(KnowledgeBase(id="hr2", account_id="u1", name="HR Policies", level="company"))
        db.add(KnowledgeBase(id="caf", account_id="u1", name="Café guide", level="company"))
        await db.commit()
        # "Ｈ" is a full-width H; "Cafe\u0301" is "Café" written with a combining accent
        missing = await connect_plan(db, "u1", "a1", False, ["ＨR policies", "Cafe\u0301 guide"])
        await db.commit()
        assert missing == []
        rows = (await db.scalars(select(AgentConnection).order_by(AgentConnection.kb_id))).all()
        assert [r.kb_id for r in rows] == ["caf", "hr"]  # one of the two "HR policies"


# ---- the build: knowledge cases wait for documents


async def _knowledge_build(app, upstream_mock, monkeypatch, kdb) -> tuple[Any, str, list]:
    ran: list[Any] = []

    async def record(app_, owner, files, cases, on_case, on_started=None, **kw):
        ran.extend(cases)
        if on_started:
            await on_started()
        results = []
        for i, _ in enumerate(cases):
            r = CaseResult(i, "q", passed=True)
            results.append(r)
            await on_case(r)
        return results

    monkeypatch.setattr(build_mod, "run_cases", record)
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", DOC_CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(
        app,
        owner,
        tools=["knowledge_search"],
        knowledge={**KNOWLEDGE, "companyKnowledge": ["HR policies", "Deleted base"]},
    )
    return c, pid, ran


async def test_knowledge_cases_need_documents_and_do_not_fail_the_build(
    app, upstream_mock, monkeypatch, kdb
):
    c, pid, ran = await _knowledge_build(app, upstream_mock, monkeypatch, kdb)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "ready", b
    assert len(ran) == 1 and not is_knowledge_case(ran[0])
    assert [(x["index"], x["passed"], x["needs_documents"]) for x in b["cases"]] == [
        (0, False, True),
        (1, True, False),
        (2, False, True),
    ]
    assert NEEDS_DOCUMENTS == "Add documents in the Setup tab to run this check."
    # the build gave the agent its own knowledge base
    async with app.state.sessionmaker() as s:
        own = await s.scalar(
            select(KnowledgeBase).where(
                KnowledgeBase.level == "agent", KnowledgeBase.agent_id == pid
            )
        )
        assert own is not None
    # the plan view marks the named base that doesn't exist
    draft = (await c.get(f"/api/projects/{pid}")).json()
    assert draft["knowledgeMissing"] == ["HR policies", "Deleted base"]
    PrdView.model_validate(draft["prd"])  # the plan as stored: clients can validate it
    versions = (await c.get(f"/api/projects/{pid}/versions")).json()
    assert versions[0]["build"]["casesPassed"] == 1
    assert versions[0]["build"]["casesTotal"] == 1
    await c.aclose()


ALL_DOC_CASES = DOC_CASES.replace(
    "checks: [{kind: max_words, value: 80}]", "checks: [{kind: used_tool, tool: knowledge_search}]"
)


async def test_the_agent_is_not_started_when_every_case_waits(app, upstream_mock, monkeypatch, kdb):
    started: list[Any] = []

    async def record(*args, **kwargs):
        started.append(args)
        return []

    monkeypatch.setattr(build_mod, "run_cases", record)
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", ALL_DOC_CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner, tools=["knowledge_search"], knowledge=KNOWLEDGE)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "ready", b
    assert started == []
    assert all(x["needs_documents"] and not x["passed"] for x in b["cases"])
    assert len(b["cases"]) == 3
    await c.aclose()


async def test_knowledge_is_prepared_once_per_build(app, upstream_mock, monkeypatch, kdb):
    calls: list[str] = []
    real = build_mod._knowledge_ready

    async def counted(app_, state):
        calls.append(state.build_id)
        return await real(app_, state)

    rounds = iter([[CaseResult(0, "q", passed=False, failures=["no"])], []])

    async def record(app_, owner, files, cases, on_case, on_started=None, **kw):
        return next(rounds, [])

    monkeypatch.setattr(build_mod, "_knowledge_ready", counted)
    monkeypatch.setattr(build_mod, "run_cases", record)
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", DOC_CASES), done()]),
        _msg([write("prompt.md", GOOD_PROMPT + "Be clear.\n"), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner, tools=["knowledge_search"], knowledge=KNOWLEDGE)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "ready", b
    assert b.get("round", 1) >= 1
    assert len(calls) == 1
    await c.aclose()


def test_the_build_asks_for_pages_only_when_the_plan_must_cite():
    cases = parse_cases(DOC_CASES, ["knowledge_search"])
    no_cite = PrdView.model_validate(
        {**_view(), "knowledge": {**KNOWLEDGE, "mustCite": False}, "tools": ["knowledge_search"]}
    )
    build_mod._cite_pages(no_cite, cases)
    assert cases[0].checks[0].page is False
    must = PrdView.model_validate(
        {**_view(), "knowledge": KNOWLEDGE, "tools": ["knowledge_search"]}
    )
    build_mod._cite_pages(must, cases)
    assert cases[0].checks[0].page is True


def _view() -> dict:
    from test_generate_build import PRD

    return dict(PRD)


async def test_knowledge_cases_run_once_there_are_documents(app, upstream_mock, monkeypatch, kdb):
    c, pid, ran = await _knowledge_build(app, upstream_mock, monkeypatch, kdb)
    owner = (await c.get("/api/auth/me")).json()["id"]
    async with app.state.sessionmaker() as s:
        s.add(KnowledgeBase(id="kb_hr", account_id=owner, name="HR policies", level="company"))
        await s.flush()
        s.add(_doc("doc_hr", "kb_hr"))
        await s.commit()
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "ready", b
    assert len(ran) == 3
    assert not any(x["needs_documents"] for x in b["cases"])
    draft = (await c.get(f"/api/projects/{pid}")).json()
    assert draft["knowledgeMissing"] == ["Deleted base"]
    async with app.state.sessionmaker() as s:
        conn = await s.scalar(select(AgentConnection).where(AgentConnection.agent_id == pid))
        assert conn is not None and conn.kb_id == "kb_hr"
    await c.aclose()


def test_the_page_may_come_before_the_title():
    handbook = {"document": "Handbook", "page": 4, "unit": None}
    assert cites_document("See page 4 of Handbook for the rules.", [handbook])
    assert cites_document("See Handbook, p. 4 for the rules.", [handbook])
    assert not cites_document("See page 5 of Handbook for the rules.", [handbook])
