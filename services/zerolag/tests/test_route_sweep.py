import re
from collections.abc import Callable

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from test_runtime_preview import agents  # noqa: F401  (fixture: the shared chat agent sweep)

from zerolag.config import Settings

PW = "correct-horse-battery"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The Assistant's rows are encrypted, so the sweep's app has a key."""
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


PUBLIC = {
    ("POST", "/api/auth/signup"),
    ("POST", "/api/auth/login"),
    ("GET", "/api/capabilities"),
    ("GET", "/api/docs/reference"),  # the /v1 and /mcp reference, the same for everyone
    # Signed out it redirects to /connections?failed=connection (tested in
    # test_connections_routes) instead of answering 401, since a browser lands here.
    ("GET", "/api/connections/callback"),
}
_PARAM = re.compile(r"\{[^}]+\}")


def _walk(routes):
    """Flatten app.routes. FastAPI >=0.16x wraps include_router() results in lazy
    _IncludedRouter objects; older versions hold APIRoutes directly."""
    for route in routes:
        if hasattr(route, "effective_candidates"):
            yield from _walk(route.effective_candidates())
        else:
            yield route


def _api_routes(app) -> list[tuple[str, str]]:
    out = []
    for route in _walk(app.routes):
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", None)
        if path.startswith("/api/") and methods:
            for method in sorted(methods - {"HEAD", "OPTIONS"}):
                out.append((method, path))
    return out


async def _user_client(app, email: str) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c


async def _create_token(client: httpx.AsyncClient):
    r = await client.post("/api/model-tokens", json={"name": "t"})
    assert r.status_code == 201
    rid = r.json()["id"]

    async def verify(client_a: httpx.AsyncClient) -> None:
        listed = (await client_a.get("/api/model-tokens")).json()
        assert [t["id"] for t in listed] == [rid]
        assert listed[0]["revoked_at"] is None

    return rid, verify


async def _create_project(client: httpx.AsyncClient):
    r = await client.post("/api/projects", json={})
    assert r.status_code == 201
    rid = r.json()["id"]

    async def verify(client_a: httpx.AsyncClient) -> None:
        d = (await client_a.get(f"/api/projects/{rid}")).json()
        assert d["status"] == "conversing" and d["messages"] == []

    return rid, verify


async def _create_kb(client: httpx.AsyncClient):
    r = await client.post("/api/knowledge/bases", json={"name": "K"})
    assert r.status_code == 201
    rid = r.json()["id"]

    async def verify(client_a: httpx.AsyncClient) -> None:
        listed = (await client_a.get("/api/knowledge/bases")).json()
        assert {k["id"]: k["name"] for k in listed}[rid] == "K"

    return rid, verify


async def _create_suggestion(client: httpx.AsyncClient):
    from zerolag.knowledge.models import OntologySuggestion

    app = client._transport.app  # type: ignore[attr-defined]
    owner = (await client.get("/api/auth/me")).json()["id"]
    async with app.state.sessionmaker() as s:
        row = OntologySuggestion(account_id=owner, kind="type", label="Vehicle", examples=[])
        s.add(row)
        await s.commit()
        rid = row.id

    async def verify(client_a: httpx.AsyncClient) -> None:
        listed = (await client_a.get("/api/knowledge/ontology/suggestions")).json()
        assert [x["status"] for x in listed if x["id"] == rid] == ["open"]

    return rid, verify


async def _create_connection(client: httpx.AsyncClient):
    r = await client.post(
        "/api/connections/custom",
        json={"kind": "mcp", "label": "Docs", "url": "https://mcp.example.com/mcp"},
    )
    assert r.status_code == 201
    rid = r.json()["id"]

    async def verify(client_a: httpx.AsyncClient) -> None:
        listed = (await client_a.get("/api/connections")).json()["connections"]
        assert rid in [c["id"] for c in listed]

    return rid, verify


async def _create_approval(client: httpx.AsyncClient):
    from cryptography.fernet import Fernet
    from pydantic import SecretStr

    from zerolag.connections import approvals
    from zerolag.connections.approvals import ItemIn

    app = client._transport.app  # type: ignore[attr-defined]
    settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    owner = (await client.get("/api/auth/me")).json()["id"]
    async with app.state.sessionmaker() as s:
        row = await approvals.create(
            s,
            owner_id=owner,
            agent_id=None,
            token_id=None,
            summary="x",
            items=[ItemIn("gmail", "SEND", "send", {"to": "a@b.co"})],
            settings=settings,
        )
        await s.commit()
        rid = row.id

    async def verify(client_a: httpx.AsyncClient) -> None:
        d = (await client_a.get(f"/api/approvals/{rid}")).json()
        assert d["status"] == "pending"

    return rid, verify


async def _create_browser_run(client: httpx.AsyncClient):
    from zerolag.browser.models import BrowserRun

    app = client._transport.app  # type: ignore[attr-defined]
    owner = (await client.get("/api/auth/me")).json()["id"]
    async with app.state.sessionmaker() as s:
        row = BrowserRun(owner_id=owner, goal="g", status="needs_you")
        s.add(row)
        await s.commit()
        rid = row.id

    async def verify(client_a: httpx.AsyncClient) -> None:
        d = (await client_a.get(f"/api/browser/runs/{rid}")).json()
        assert d["status"] == "needs_you"

    return rid, verify


async def _create_browser_profile(client: httpx.AsyncClient):
    from zerolag.browser.models import BrowserProfile

    app = client._transport.app  # type: ignore[attr-defined]
    owner = (await client.get("/api/auth/me")).json()["id"]
    async with app.state.sessionmaker() as s:
        row = BrowserProfile(owner_id=owner, name="Shop", context_ciphertext="x")
        s.add(row)
        await s.commit()
        rid = row.id

    async def verify(client_a: httpx.AsyncClient) -> None:
        listed = (await client_a.get("/api/browser/profiles")).json()
        assert rid in [p["id"] for p in listed]

    return rid, verify


async def _create_assistant_thread(client: httpx.AsyncClient):
    from zerolag.assistant import runtime as jobs
    from zerolag.assistant.models import AssistantThread

    app = client._transport.app  # type: ignore[attr-defined]
    owner = (await client.get("/api/auth/me")).json()["id"]
    async with app.state.sessionmaker() as s:
        row = AssistantThread(owner_id=owner, title="t")
        s.add(row)
        await s.flush()
        await jobs.post_message(s, app.state.settings, row.id, "text", {"text": "hi"}, role="user")
        await s.commit()
        rid = row.id

    async def verify(client_a: httpx.AsyncClient) -> None:
        d = (await client_a.get(f"/api/assistant/threads/{rid}")).json()
        assert [m["body"] for m in d["messages"]] == [{"text": "hi"}]

    return rid, verify


async def _create_assistant_job(client: httpx.AsyncClient):
    from decimal import Decimal

    from zerolag.assistant.models import AssistantJob, AssistantThread

    app = client._transport.app  # type: ignore[attr-defined]
    owner = (await client.get("/api/auth/me")).json()["id"]
    async with app.state.sessionmaker() as s:
        thread = AssistantThread(owner_id=owner, title="t")
        s.add(thread)
        await s.flush()
        row = AssistantJob(
            thread_id=thread.id,
            owner_id=owner,
            agent_id="a",
            kind="assistant",
            model="m",
            max_steps=1,
            max_usd=Decimal(1),
            max_seconds=1,
            input_json="x",
        )
        s.add(row)
        await s.commit()
        rid, tid = row.id, thread.id

    async def verify(client_a: httpx.AsyncClient) -> None:
        d = (await client_a.get(f"/api/assistant/threads/{tid}")).json()
        assert d["job"]["id"] == rid and d["job"]["status"] == "running"

    return rid, verify


async def _create_assistant_employee(client: httpx.AsyncClient):
    from zerolag.assistant import runtime as jobs
    from zerolag.assistant.models import AssistantThread

    app = client._transport.app  # type: ignore[attr-defined]
    owner = (await client.get("/api/auth/me")).json()["id"]
    async with app.state.sessionmaker() as s:
        thread = AssistantThread(owner_id=owner, title="t")
        s.add(thread)
        await s.flush()
        mid = await jobs.post_message(
            s, app.state.settings, thread.id, "employee", {"name": "n", "why": "w", "request": "r"}
        )
        await s.commit()

    async def verify(client_a: httpx.AsyncClient) -> None:
        # B's click created nothing: no project was made from the request "r"
        assert "r" not in [p["title"] for p in (await client_a.get("/api/projects")).json()]

    return mid, verify


async def _make_employee(client: httpx.AsyncClient):
    from sqlalchemy import select
    from test_builder_employees import employee_prd
    from test_employees import _plan
    from test_generate_build import PRD

    from zerolag.builder.models import PrdVersion, Project
    from zerolag.builder.prd import PrdView
    from zerolag.employees.identity import activate
    from zerolag.employees.models import EmployeeRoutine

    app = client._transport.app  # type: ignore[attr-defined]
    owner = (await client.get("/api/auth/me")).json()["id"]
    routine = {
        "key": "weekly",
        "name": "Weekly",
        "kind": "schedule",
        "cron": "0 8 * * 1",
        "timezone": "UTC",
        "instructions": "Summarise.",
    }
    async with app.state.sessionmaker() as s:
        project = Project(owner_id=owner, title="E", prompt="", status="ready")
        s.add(project)
        await s.flush()
        s.add(
            PrdVersion(
                project_id=project.id,
                owner_id=owner,
                version=1,
                # a whole stored plan, so a copy of it can be made (plan 2c)
                data=PrdView.model_validate(
                    {
                        **employee_prd(employee=_plan(routines=[routine])),
                        "modelTier": PRD["modelTier"],
                        "version": 1,
                    }
                ).model_dump(by_alias=True, mode="json"),
            )
        )
        await s.flush()
        employee = await activate(s, project, 1)
        await s.commit()
        routine_id = await s.scalar(
            select(EmployeeRoutine.id).where(EmployeeRoutine.employee_id == employee.id)
        )
        return employee.id, routine_id


async def _verify_employee(client_a: httpx.AsyncClient, employee_id: str) -> None:
    d = (await client_a.get(f"/api/employees/{employee_id}")).json()
    assert d["status"] == "active" and d["runs"] == []
    assert [r["enabled"] for r in d["routines"]] == [True]


async def _create_employee(client: httpx.AsyncClient):
    employee_id, _routine_id = await _make_employee(client)

    async def verify(client_a: httpx.AsyncClient) -> None:
        await _verify_employee(client_a, employee_id)

    return employee_id, verify


async def _create_helper_employee(client: httpx.AsyncClient):
    """A's AI employee (by project id) for the helper-mode routes: B, not a collaborator,
    gets no helper thread on it and no list of them."""
    from sqlalchemy import func, select

    from zerolag.assistant.models import AssistantThread
    from zerolag.employees.models import Employee

    app = client._transport.app  # type: ignore[attr-defined]
    employee_id, _routine_id = await _make_employee(client)
    async with app.state.sessionmaker() as s:
        project_id = await s.scalar(select(Employee.project_id).where(Employee.id == employee_id))

    async def verify(client_a: httpx.AsyncClient) -> None:
        await _verify_employee(client_a, employee_id)
        async with app.state.sessionmaker() as s:
            helpers = await s.scalar(
                select(func.count())
                .select_from(AssistantThread)
                .where(
                    AssistantThread.agent_id == project_id,
                    AssistantThread.helper_user_id.is_not(None),
                )
            )
        assert helpers == 0

    return project_id, verify


async def _create_routine_target(client: httpx.AsyncClient):
    """A's AI employee (by project id) for turning a routine on for yourself: B, without a
    share, gets no state of A's routines and A's own state is unchanged."""
    from sqlalchemy import func, select

    from zerolag.employees.models import Employee, EmployeeRoutinePerson

    app = client._transport.app  # type: ignore[attr-defined]
    employee_id, _routine_id = await _make_employee(client)
    async with app.state.sessionmaker() as s:
        project_id = await s.scalar(select(Employee.project_id).where(Employee.id == employee_id))

    async def verify(client_a: httpx.AsyncClient) -> None:
        await _verify_employee(client_a, employee_id)
        async with app.state.sessionmaker() as s:
            rows = await s.scalar(select(func.count()).select_from(EmployeeRoutinePerson))
        assert rows == 0

    return project_id, verify


async def _create_feedback_target(client: httpx.AsyncClient):
    """A's AI employee (by project id) for rating your own run of it: B, without a share,
    rates nothing, lists nothing, and no feedback item is made."""
    from sqlalchemy import func, select

    from zerolag.employees.models import Employee
    from zerolag.feedback.models import FeedbackItem

    app = client._transport.app  # type: ignore[attr-defined]
    employee_id, _routine_id = await _make_employee(client)
    async with app.state.sessionmaker() as s:
        project_id = await s.scalar(select(Employee.project_id).where(Employee.id == employee_id))

    async def verify(client_a: httpx.AsyncClient) -> None:
        await _verify_employee(client_a, employee_id)
        async with app.state.sessionmaker() as s:
            rows = await s.scalar(
                select(func.count())
                .select_from(FeedbackItem)
                .where(FeedbackItem.project_id == project_id)
            )
        assert rows == 0

    return project_id, verify


async def _create_outside(client: httpx.AsyncClient):
    """A's employee with outside access on and one key."""
    from sqlalchemy import select

    from zerolag.employees.models import Employee

    app = client._transport.app  # type: ignore[attr-defined]
    employee_id, _routine_id = await _make_employee(client)
    async with app.state.sessionmaker() as s:
        project_id = await s.scalar(select(Employee.project_id).where(Employee.id == employee_id))
    assert (await client.post(f"/api/employees/{project_id}/outside/enable", json={})).is_success
    r = await client.post(f"/api/employees/{project_id}/outside/keys", json={"name": "A's key"})
    assert r.status_code == 201
    key_id = r.json()["key"]["id"]
    async with app.state.sessionmaker() as s:
        sealed = await s.scalar(select(Employee.webhook_secret).where(Employee.id == employee_id))

    async def verify(client_a: httpx.AsyncClient) -> None:
        d = (await client_a.get(f"/api/employees/{project_id}/outside")).json()
        assert d["enabled"] is True and d["has_webhook_secret"] is True
        assert [k["id"] for k in d["keys"]] == [key_id]  # none made by B, none revoked
        async with app.state.sessionmaker() as s:
            now = await s.scalar(select(Employee.webhook_secret).where(Employee.id == employee_id))
        assert now == sealed  # not rotated

    return project_id, verify


async def _create_personal_token(client: httpx.AsyncClient):
    """A personal token of A's."""
    r = await client.post(
        "/api/personal-tokens",
        json={"name": "A's token", "permissions": ["use"], "all_agents": True},
    )
    assert r.status_code == 201, r.text
    token_id = r.json()["token"]["id"]

    async def verify(client_a: httpx.AsyncClient) -> None:
        listed = (await client_a.get("/api/personal-tokens")).json()["tokens"]
        assert token_id in [t["id"] for t in listed]  # not revoked

    return token_id, verify


async def _create_token_request(client: httpx.AsyncClient):
    """A pending confirmation request one of A's tokens made about A's agent."""
    from zerolag.builder.models import Project
    from zerolag.outside.models import PersonalToken, TokenRequest
    from zerolag.public_api import requests

    app = client._transport.app  # type: ignore[attr-defined]
    project_id, _ = await _create_project(client)
    token_id, _ = await _create_personal_token(client)
    async with app.state.sessionmaker() as s:
        token = await s.get(PersonalToken, token_id)
        project = await s.get(Project, project_id)
        r = await requests.create(s, token, "approve_plan", project, "Approve it", {"plan": 1}, {})
        await s.commit()
        rid = r.id

    async def verify(client_a: httpx.AsyncClient) -> None:
        async with app.state.sessionmaker() as s:
            assert (await s.get(TokenRequest, rid)).status == "pending"  # B didn't answer it

    return rid, verify


async def _shared_employee(client: httpx.AsyncClient) -> tuple[str, str]:
    """A's AI employee shared with A's organisation: (project id, share id)."""
    from sqlalchemy import select

    from zerolag.employees.models import Employee

    app = client._transport.app  # type: ignore[attr-defined]
    employee_id, _routine_id = await _make_employee(client)
    async with app.state.sessionmaker() as s:
        project_id = await s.scalar(select(Employee.project_id).where(Employee.id == employee_id))
    r = await client.put(f"/api/agents/{project_id}/shares", json={"audience": "organisation"})
    assert r.status_code == 200, r.text
    return project_id, r.json()["shares"][0]["id"]


async def _verify_shared(client_a: httpx.AsyncClient, project_id: str, share_id: str) -> None:
    shares = (await client_a.get(f"/api/agents/{project_id}/shares")).json()["shares"]
    assert [x["id"] for x in shares] == [share_id]


async def _create_shares(client: httpx.AsyncClient):
    """For the owner's share routes: B (a stranger, or a colleague it reaches) finds nothing."""
    project_id, share_id = await _shared_employee(client)

    async def verify(client_a: httpx.AsyncClient) -> None:
        await _verify_shared(client_a, project_id, share_id)

    return project_id, verify


async def _create_share(client: httpx.AsyncClient):
    """One share: only its owner or an admin of its organisation withdraws it."""
    project_id, share_id = await _shared_employee(client)

    async def verify(client_a: httpx.AsyncClient) -> None:
        await _verify_shared(client_a, project_id, share_id)

    return share_id, verify


async def _create_employee_routine(client: httpx.AsyncClient):
    employee_id, routine_id = await _make_employee(client)

    async def verify(client_a: httpx.AsyncClient) -> None:
        await _verify_employee(client_a, employee_id)

    return routine_id, verify


async def _create_memory(client: httpx.AsyncClient):
    from zerolag.memory import checks
    from zerolag.memory.models import Memory

    app = client._transport.app  # type: ignore[attr-defined]
    owner = (await client.get("/api/auth/me")).json()["id"]
    async with app.state.sessionmaker() as s:
        row = Memory(
            owner_id=owner,
            text="Likes tea",
            kind="fact",
            basis="stated",
            source_kind="chat",
            status="waiting",
            text_hash=checks.text_hash("Likes tea"),
        )
        s.add(row)
        await s.commit()
        rid = row.id

    async def verify(client_a: httpx.AsyncClient) -> None:
        listed = (await client_a.get("/api/memory")).json()["memories"]
        mine = {m["id"]: (m["text"], m["status"], m["locked"]) for m in listed}
        assert mine[rid] == ("Likes tea", "waiting", False)

    return rid, verify


async def _create_skill(client: httpx.AsyncClient):
    """A's skill; B's attempts on it are 404 and leave it untouched."""
    r = await client.post(
        "/api/skills",
        json={"name": "lead-follow-up", "description": "d", "body": "v1", "files": {}},
    )
    assert r.status_code in (201, 422)  # reused by every skill route: already there is fine

    async def verify(client_a: httpx.AsyncClient) -> None:
        d = (await client_a.get("/api/skills/lead-follow-up")).json()
        assert (d["version"], d["body"], d["delegate_enabled"]) == (1, "v1", True)

    return "lead-follow-up", verify


async def _create_notice(client: httpx.AsyncClient):
    from zerolag.autonomy import notices

    app = client._transport.app  # type: ignore[attr-defined]
    owner = (await client.get("/api/auth/me")).json()["id"]
    async with app.state.sessionmaker() as s:
        row = await notices.add(s, owner, None, "watch_report", "Fine", "Fine.", False)
        await s.commit()
        rid = row.id

    async def verify(client_a: httpx.AsyncClient) -> None:
        listed = (await client_a.get("/api/notices?unread=true")).json()["notices"]
        assert rid in [n["id"] for n in listed]

    return rid, verify


async def _create_org_invite(client: httpx.AsyncClient):
    r = await client.post(
        "/api/organisation/invites", json={"email": "invitee@example.com", "role": "member"}
    )
    assert r.status_code == 201
    rid = r.json()["id"]

    async def verify(client_a: httpx.AsyncClient) -> None:
        listed = (await client_a.get("/api/organisation")).json()["invites"]
        assert rid in [i["id"] for i in listed]

    return rid, verify


async def _org_member(client: httpx.AsyncClient):
    rid = (await client.get("/api/auth/me")).json()["id"]

    async def snapshot(c: httpx.AsyncClient) -> tuple[str, dict[str, str]]:
        org = (await c.get("/api/organisation")).json()
        return org["id"], {m["user_id"]: m["role"] for m in org["members"]}

    before = await snapshot(client)  # captured per case, after any colleague has joined

    async def verify(client_a: httpx.AsyncClient) -> None:
        # same organisation, same people, same roles: nobody was moved or removed
        assert await snapshot(client_a) == before
        assert before[1][rid] == "admin"

    return rid, verify


async def _org_share(client: httpx.AsyncClient):
    """A's own share, which B (another organisation's admin, or A's colleague) can't change."""
    rid, verify_member = await _org_member(client)

    async def share(c: httpx.AsyncClient) -> tuple[str, bool]:
        me = next(
            m for m in (await c.get("/api/organisation")).json()["members"] if m["user_id"] == rid
        )
        return me["share_usd"], me["share_is_default"]

    before = await share(client)

    async def verify(client_a: httpx.AsyncClient) -> None:
        await verify_member(client_a)
        assert await share(client_a) == before

    return rid, verify


async def _org_department(client: httpx.AsyncClient):
    deps = (await client.get("/api/organisation")).json()["departments"]
    name = f"Sales {len(deps)}"  # each setup call needs a new name
    r = await client.post("/api/organisation/departments", json={"name": name})
    assert r.status_code == 201
    rid = r.json()["id"]

    async def verify(client_a: httpx.AsyncClient) -> None:
        deps = (await client_a.get("/api/organisation")).json()["departments"]
        assert (rid, name) in [(d["id"], d["name"]) for d in deps]

    return rid, verify


async def _create_coeditor(client: httpx.AsyncClient):
    """A's agent with a co-editor (a person edit share to someone else): B, a stranger or a
    colleague who isn't the co-editor, can't list, add, remove or leave it."""
    from sqlalchemy import select

    from zerolag.orgs.models import Share

    app = client._transport.app  # type: ignore[attr-defined]
    project_id, _verify = await _create_project(client)
    async with app.state.sessionmaker() as s:
        me = (await client.get("/api/auth/me")).json()["id"]
        row = Share(
            kind="agent",
            thing_id=project_id,
            owner_id=me,
            audience_kind="person",
            audience_id="usr_coeditor",
            level="edit",
            created_by=me,
        )
        s.add(row)
        await s.commit()
        share_id = row.id

    async def verify(client_a: httpx.AsyncClient) -> None:
        async with app.state.sessionmaker() as s:
            assert await s.scalar(select(Share.id).where(Share.id == share_id)) == share_id

    return project_id, share_id, verify


async def _create_skill_shared(client: httpx.AsyncClient):
    """A's skill shared with A's organisation and with a co-editor: B, a stranger, can't
    list, change, add to or remove its shares (and its name means nothing in B's library)."""
    from sqlalchemy import select

    from zerolag.orgs.models import Share
    from zerolag.skills.models import Skill

    app = client._transport.app  # type: ignore[attr-defined]
    name, verify_skill = await _create_skill(client)
    r = await client.put(f"/api/skills/{name}/shares", json={"audience": "organisation"})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        me = (await client.get("/api/auth/me")).json()["id"]
        skill_id = await s.scalar(select(Skill.id).where(Skill.owner_id == me, Skill.name == name))
        coeditor = select(Share.id).where(
            Share.thing_id == skill_id, Share.audience_id == "usr_coeditor"
        )
        if await s.scalar(coeditor) is None:
            s.add(
                Share(
                    kind="skill",
                    thing_id=skill_id,
                    owner_id=me,
                    audience_kind="person",
                    audience_id="usr_coeditor",
                    level="edit",
                    created_by=me,
                )
            )
        await s.commit()
        ids = set(await s.scalars(select(Share.id).where(Share.thing_id == skill_id)))

    async def verify(client_a: httpx.AsyncClient) -> None:
        await verify_skill(client_a)
        async with app.state.sessionmaker() as s:
            assert set(await s.scalars(select(Share.id).where(Share.thing_id == skill_id))) == ids

    return name, coeditor, verify


async def _create_skill_shares(client: httpx.AsyncClient):
    name, _coeditor, verify = await _create_skill_shared(client)
    return name, verify


async def _create_skill_coeditor_share(client: httpx.AsyncClient):
    """For `/api/skills/{name}/coeditors/{share_id}`: both are filled with the co-editor's
    share id, so B names A's share (not found either way)."""
    app = client._transport.app  # type: ignore[attr-defined]
    _name, coeditor, verify = await _create_skill_shared(client)
    async with app.state.sessionmaker() as s:
        share_id = await s.scalar(coeditor)
    return share_id, verify


async def _create_coeditors(client: httpx.AsyncClient):
    project_id, _share_id, verify = await _create_coeditor(client)
    return project_id, verify


async def _create_coeditor_share(client: httpx.AsyncClient):
    """For `…/coeditors/{share_id}`: the path's project id is filled with the same value, so
    B's attempt names A's share under an agent id that isn't its own (not found either way)."""
    _project_id, share_id, verify = await _create_coeditor(client)
    return share_id, verify


MULTIPART = {
    ("POST", "/api/knowledge/bases/{kb_id}/documents"),
    ("POST", "/api/knowledge/agents/{agent_id}/documents"),
}


def _attempt(method: str, path: str) -> dict:
    """A well-formed body for B's attempt, so a 404 can only come from the ownership check."""
    if path.endswith("/skills") and method == "PUT":
        return {"json": []}
    if path.startswith("/api/skills/"):
        if path.endswith("/shares") and method == "PUT":
            return {"json": {"audience": "only_me"}}
        if path.endswith("/coeditors") and method == "POST":
            return {"json": {"email": "b@example.com"}}
        if path.endswith("/copy"):
            return {"json": {"new_name": "mine"}}
        if path.endswith("/accept"):
            return {"json": {"version": 1}}
        if path.endswith("/check-update"):
            return {"json": {}}
        if method == "PUT" and path.endswith("/delegate"):
            return {"json": {"enabled": True}}
        if method == "PUT":
            return {"json": {"description": "d", "body": "b", "files": {}}}
        return {}
    if (method, path) in MULTIPART:
        return {"files": [("files", ("a.txt", b"x"))]}
    if path.endswith("/decision"):
        return {"json": {"approve": True}}
    if path.endswith("/feedback"):
        return {"json": {"runId": "run_1", "rating": "down", "from": "test"}}
    if "/feedback/" in path and path.endswith("/label"):
        return {"json": {"label": "fix"}}
    if "/feedback/" in path and path.endswith(("/accept", "/dismiss")):
        return {"json": {}}
    if "/improvements" in path and method == "POST":
        return {"json": {}}
    if path.endswith("/shares") and method == "PUT":
        return {"json": {"audience": "only_me"}}
    if path.endswith("/coeditors") and method == "POST":
        return {"json": {"email": "b@example.com"}}
    if path.endswith("/editors") and method == "PUT":
        return {"json": {"email": "b@example.com"}}
    if path.endswith("/sharing/allowance"):
        return {"json": {"helperAllowanceUsd": "1.00"}}
    if path.endswith("/autonomy") and method == "PUT":
        return {"json": {"mode": "off"}}
    if path.endswith("/autonomy/prepare"):
        return {"json": {}}
    if path.endswith("/changes/revert"):
        return {"json": {"version": 1}}
    if method == "POST" and path.endswith(("/invite-links", "/invites/accept", "/invites/preview")):
        return {"json": {}}
    if path.endswith("/cases/runs"):
        return {"json": {"version": 1}}
    if "/cases" in path and method in {"POST", "PUT"}:
        return {"json": {"case": {"input": "hi", "checks": []}}}
    if path.endswith("/enabled"):
        return {"json": {"enabled": False}}
    if path.startswith("/api/assistant/") and method == "POST":
        return {"json": {"message": "hi"}}
    if path.endswith("/decision"):
        return {"json": {"approve": False}}
    if "/ontology/suggestions/" in path:
        return {"json": {"action": "reject"}}
    if path.endswith("/search"):
        return {"json": {"query": "x"}}
    if path.endswith("/login"):
        return {"json": {"start_url": "https://example.com/login"}}
    if path.endswith("/outside/keys") and method == "POST":
        return {"json": {"name": "B's key"}}
    if path.startswith("/api/organisation/members/") and path.endswith("/share"):
        return {"json": {"daily_cap_usd": "1.00"}}
    if path.startswith("/api/organisation/members/") and path.endswith("/handover"):
        return {"json": {"to_user_id": "usr_x", "project_ids": ["prj_x"], "skill_ids": []}}
    if path.startswith("/api/organisation/members/") and method == "PATCH":
        return {"json": {"role": "member"}}
    if path.startswith("/api/organisation/departments/") and path.endswith("/members"):
        return {"json": {"user_ids": []}}
    if path.endswith("/can-ask") and method == "PUT":
        return {"json": {"member_ids": []}}
    if method == "PUT":
        return {"json": {"enabled": True}}
    if method == "PATCH":
        return {"json": {"name": "x"}}
    return {"json": {"text": "hi"}} if method == "POST" else {}


# (method, path) -> async setup(client_of_user_A) -> (resource id, async verify(client_A))
# verify asserts A's resource is intact after B's attempt.
ISOLATION_CASES: dict[tuple[str, str], Callable] = {
    ("DELETE", "/api/organisation/invites/{invite_id}"): _create_org_invite,
    ("POST", "/api/organisation/invites/{invite_id}/accept"): _create_org_invite,
    ("POST", "/api/organisation/invites/{invite_id}/decline"): _create_org_invite,
    ("PATCH", "/api/organisation/members/{user_id}"): _org_member,
    ("DELETE", "/api/organisation/members/{user_id}"): _org_member,
    ("PUT", "/api/organisation/members/{user_id}/share"): _org_share,
    ("GET", "/api/organisation/members/{user_id}/handover"): _org_member,
    ("POST", "/api/organisation/members/{user_id}/handover"): _org_member,
    ("PATCH", "/api/organisation/departments/{department_id}"): _org_department,
    ("DELETE", "/api/organisation/departments/{department_id}"): _org_department,
    ("PUT", "/api/organisation/departments/{department_id}/members"): _org_department,
    ("DELETE", "/api/model-tokens/{id}"): _create_token,
    ("GET", "/api/projects/{project_id}"): _create_project,
    ("POST", "/api/projects/{project_id}/messages"): _create_project,
    ("POST", "/api/projects/{project_id}/approve"): _create_project,
    ("GET", "/api/projects/{project_id}/build"): _create_project,
    ("GET", "/api/projects/{project_id}/usage"): _create_project,
    ("GET", "/api/projects/{project_id}/versions"): _create_project,
    ("GET", "/api/projects/{project_id}/changes"): _create_project,
    ("POST", "/api/projects/{project_id}/invite-links"): _create_project,
    ("GET", "/api/projects/{project_id}/sharing"): _create_project,
    ("GET", "/api/agents/{project_id}/shares"): _create_shares,
    ("PUT", "/api/agents/{project_id}/shares"): _create_shares,
    ("POST", "/api/agents/{project_id}/copy"): _create_project,
    ("DELETE", "/api/shares/{share_id}"): _create_share,
    ("GET", "/api/agents/{project_id}/coeditors"): _create_coeditors,
    ("POST", "/api/agents/{project_id}/coeditors"): _create_coeditors,
    ("DELETE", "/api/agents/{project_id}/coeditors/me"): _create_coeditors,
    ("DELETE", "/api/agents/{project_id}/coeditors/{share_id}"): _create_coeditor_share,
    ("PUT", "/api/projects/{project_id}/sharing/allowance"): _create_project,
    ("DELETE", "/api/projects/{project_id}/invite-links/{link_id}"): _create_project,
    ("DELETE", "/api/projects/{project_id}/collaborators/{user_id}"): _create_project,
    ("POST", "/api/projects/{project_id}/changes/revert"): _create_project,
    ("GET", "/api/projects/{project_id}/cases"): _create_project,
    ("POST", "/api/projects/{project_id}/cases"): _create_project,
    ("POST", "/api/projects/{project_id}/cases/runs"): _create_project,
    ("GET", "/api/projects/{project_id}/cases/runs/{run_id}"): _create_project,
    ("GET", "/api/projects/{project_id}/cases/runs/latest"): _create_project,
    ("PUT", "/api/projects/{project_id}/cases/{case_id}"): _create_project,
    ("DELETE", "/api/projects/{project_id}/cases/{case_id}"): _create_project,
    ("POST", "/api/projects/{project_id}/feedback"): _create_project,
    ("GET", "/api/projects/{project_id}/feedback"): _create_project,
    ("POST", "/api/projects/{project_id}/feedback/{fid}/accept"): _create_project,
    ("POST", "/api/projects/{project_id}/feedback/{fid}/dismiss"): _create_project,
    ("POST", "/api/projects/{project_id}/feedback/{fid}/label"): _create_project,
    ("POST", "/api/projects/{project_id}/feedback/{fid}/sort"): _create_project,
    ("POST", "/api/projects/{project_id}/feedback/{fid}/save-preference"): _create_project,
    ("GET", "/api/projects/{project_id}/autonomy"): _create_project,
    ("PUT", "/api/projects/{project_id}/autonomy"): _create_project,
    ("POST", "/api/projects/{project_id}/autonomy/prepare"): _create_project,
    ("POST", "/api/projects/{project_id}/improvements"): _create_project,
    ("GET", "/api/projects/{project_id}/improvements/latest"): _create_project,
    ("GET", "/api/projects/{project_id}/improvements/{iid}"): _create_project,
    ("POST", "/api/projects/{project_id}/improvements/{iid}/retry"): _create_project,
    ("POST", "/api/projects/{project_id}/improvements/{iid}/approve"): _create_project,
    ("POST", "/api/projects/{project_id}/improvements/{iid}/discard"): _create_project,
    ("POST", "/api/projects/{project_id}/rebuild"): _create_project,
    ("POST", "/api/projects/{project_id}/rebuild-template"): _create_project,
    ("GET", "/api/projects/{project_id}/team-build"): _create_project,
    ("POST", "/api/projects/{project_id}/team-build/retry"): _create_project,
    ("POST", "/api/projects/{project_id}/preview"): _create_project,
    ("GET", "/api/projects/{project_id}/preview"): _create_project,
    ("DELETE", "/api/projects/{project_id}/preview"): _create_project,
    ("POST", "/api/projects/{project_id}/preview/runs"): _create_project,
    ("POST", "/api/projects/{project_id}/preview/tasks"): _create_project,
    ("GET", "/api/projects/{project_id}/preview/tasks"): _create_project,
    ("GET", "/api/projects/{project_id}/preview/tasks/{task_id}"): _create_project,
    ("GET", "/api/projects/{project_id}/preview/tasks/{task_id}/items"): _create_project,
    ("POST", "/api/projects/{project_id}/preview/tasks/{task_id}/cancel"): _create_project,
    ("GET", "/api/projects/{project_id}/preview/tasks/{task_id}/events"): _create_project,
    ("POST", "/api/projects/{project_id}/preview/restart"): _create_project,
    ("DELETE", "/api/projects/{project_id}/preview/memory"): _create_project,
    ("GET", "/api/projects/{project_id}/preview/runs/{run_id}"): _create_project,
    ("POST", "/api/projects/{project_id}/preview/conversations"): _create_project,
    (
        "POST",
        "/api/projects/{project_id}/preview/conversations/{conversation_id}/messages",
    ): _create_project,
    ("POST", "/api/projects/{project_id}/deploy"): _create_project,
    ("GET", "/api/projects/{project_id}/deployment"): _create_project,
    ("POST", "/api/projects/{project_id}/undeploy"): _create_project,
    ("POST", "/api/projects/{project_id}/deployment/webhook-secret"): _create_project,
    ("GET", "/api/projects/{project_id}/package.zip"): _create_project,
    ("GET", "/api/projects/{project_id}/runs"): _create_project,
    ("GET", "/api/projects/{project_id}/runs/{run_id}"): _create_project,
    ("GET", "/api/projects/{project_id}/tasks"): _create_project,
    ("GET", "/api/projects/{project_id}/tasks/{task_id}"): _create_project,
    ("PATCH", "/api/knowledge/bases/{kb_id}"): _create_kb,
    ("DELETE", "/api/knowledge/bases/{kb_id}"): _create_kb,
    ("GET", "/api/knowledge/bases/{kb_id}/documents"): _create_kb,
    ("POST", "/api/knowledge/bases/{kb_id}/search"): _create_kb,
    ("DELETE", "/api/knowledge/bases/{kb_id}/jobs/{job_id}"): _create_kb,
    ("POST", "/api/knowledge/bases/{kb_id}/documents"): _create_kb,
    ("DELETE", "/api/knowledge/documents/{document_id}"): _create_kb,
    # A's personal collection: B (a stranger, or a colleague it isn't shared with) reaches
    # neither its editors nor its shares. `{user_id}` and `{share_id}` get the same id.
    ("GET", "/api/knowledge/bases/{kb_id}/editors"): _create_kb,
    ("PUT", "/api/knowledge/bases/{kb_id}/editors"): _create_kb,
    ("DELETE", "/api/knowledge/bases/{kb_id}/editors/{user_id}"): _create_kb,
    ("GET", "/api/knowledge/bases/{kb_id}/shares"): _create_kb,
    ("PUT", "/api/knowledge/bases/{kb_id}/shares"): _create_kb,
    ("DELETE", "/api/knowledge/bases/{kb_id}/shares/{share_id}"): _create_kb,
    ("GET", "/api/knowledge/agents/{agent_id}"): _create_project,
    ("PUT", "/api/knowledge/agents/{agent_id}/connections/{kb_id}"): _create_project,
    ("PUT", "/api/knowledge/agents/{agent_id}/documents/{document_id}"): _create_project,
    ("POST", "/api/knowledge/agents/{agent_id}/documents"): _create_project,
    ("POST", "/api/knowledge/agents/{agent_id}/search"): _create_project,
    ("POST", "/api/knowledge/ontology/suggestions/{suggestion_id}"): _create_suggestion,
    ("POST", "/api/connections/{connection_id}/refresh"): _create_connection,
    ("DELETE", "/api/connections/{connection_id}"): _create_connection,
    ("GET", "/api/connections/{connection_id}/shares"): _create_connection,
    ("PUT", "/api/connections/{connection_id}/shares"): _create_connection,
    ("GET", "/api/approvals/{approval_id}"): _create_approval,
    ("POST", "/api/approvals/{approval_id}/decision"): _create_approval,
    # Task 3's route (both ids are A's approval id here; B is refused before the item lookup).
    ("GET", "/api/approvals/{approval_id}/items/{item_id}/screenshot"): _create_approval,
    ("GET", "/api/agents/{agent_id}/permissions"): _create_project,
    ("GET", "/api/browser/runs/{run_id}"): _create_browser_run,
    ("POST", "/api/browser/runs/{run_id}/takeover"): _create_browser_run,
    ("POST", "/api/browser/runs/{run_id}/resume"): _create_browser_run,
    ("POST", "/api/browser/runs/{run_id}/stop"): _create_browser_run,
    ("DELETE", "/api/browser/profiles/{profile_id}"): _create_browser_profile,
    ("POST", "/api/browser/profiles/{profile_id}/login"): _create_browser_profile,
    ("DELETE", "/api/agents/{agent_id}/permissions/{app_slug}/{action}"): _create_project,
    ("DELETE", "/api/agents/{agent_id}/permissions/{rule_id}"): _create_project,
    ("GET", "/api/agents/{agent_id}/auto-limit"): _create_project,
    ("PUT", "/api/agents/{agent_id}/auto-limit"): _create_project,
    ("GET", "/api/assistant/threads/{thread_id}"): _create_assistant_thread,
    ("POST", "/api/assistant/threads/{thread_id}/messages"): _create_assistant_thread,
    ("GET", "/api/assistant/threads/{thread_id}/events"): _create_assistant_thread,
    ("POST", "/api/assistant/jobs/{job_id}/stop"): _create_assistant_job,
    ("GET", "/api/assistant/jobs/{job_id}/steps"): _create_assistant_job,
    ("GET", "/api/handoffs/trace/{job_id}"): _create_assistant_job,
    ("POST", "/api/assistant/messages/{message_id}/create-employee"): _create_assistant_employee,
    ("GET", "/api/employees/{employee_id}"): _create_employee,
    ("POST", "/api/employees/{employee_id}/pause"): _create_employee,
    ("POST", "/api/employees/{employee_id}/resume"): _create_employee,
    ("GET", "/api/employees/{employee_id}/thread"): _create_employee,
    ("POST", "/api/employees/{employee_id}/thread/new"): _create_employee,
    ("POST", "/api/employees/routines/{routine_id}/run"): _create_employee_routine,
    ("POST", "/api/employees/routines/{routine_id}/enabled"): _create_employee_routine,
    ("PUT", "/api/employees/{project_id}/routines/{key}/me"): _create_routine_target,
    ("POST", "/api/employees/{project_id}/feedback"): _create_feedback_target,
    ("GET", "/api/employees/{project_id}/feedback"): _create_feedback_target,
    ("GET", "/api/employees/{project_id}/helper-thread"): _create_helper_employee,
    ("POST", "/api/employees/{project_id}/helper-thread/new"): _create_helper_employee,
    ("GET", "/api/employees/{project_id}/helper-threads"): _create_helper_employee,
    ("GET", "/api/employees/{project_id}/outside"): _create_outside,
    ("POST", "/api/employees/{project_id}/outside/enable"): _create_outside,
    ("POST", "/api/employees/{project_id}/outside/disable"): _create_outside,
    ("POST", "/api/employees/{project_id}/outside/keys"): _create_outside,
    ("DELETE", "/api/employees/{project_id}/outside/keys/{key_id}"): _create_outside,
    ("POST", "/api/employees/{project_id}/outside/webhook-secret"): _create_outside,
    ("GET", "/api/employees/{project_id}/can-ask"): _create_helper_employee,
    ("PUT", "/api/employees/{project_id}/can-ask"): _create_helper_employee,
    ("GET", "/api/employees/{project_id}/can-ask/options"): _create_helper_employee,
    ("DELETE", "/api/personal-tokens/{token_id}"): _create_personal_token,
    ("GET", "/api/personal-tokens/{token_id}/events"): _create_personal_token,
    ("POST", "/api/token-requests/{request_id}/decision"): _create_token_request,
    ("GET", "/api/token-requests/{request_id}"): _create_token_request,
    ("PATCH", "/api/memory/{memory_id}"): _create_memory,
    ("DELETE", "/api/memory/{memory_id}"): _create_memory,
    ("POST", "/api/memory/{memory_id}/undo"): _create_memory,
    ("POST", "/api/memory/{memory_id}/approve"): _create_memory,
    ("POST", "/api/memory/{memory_id}/reject"): _create_memory,
    ("GET", "/api/memory/{memory_id}/shares"): _create_memory,
    ("PUT", "/api/memory/{memory_id}/shares"): _create_memory,
    ("POST", "/api/notices/{notice_id}/read"): _create_notice,
    ("PUT", "/api/agents/{project_id}/skills"): _create_project,
    ("GET", "/api/skills/{name}"): _create_skill,
    ("GET", "/api/skills/{name}/versions/{version}"): _create_skill,
    ("PUT", "/api/skills/{name}"): _create_skill,
    ("DELETE", "/api/skills/{name}"): _create_skill,
    ("POST", "/api/skills/{name}/copy"): _create_skill,
    ("POST", "/api/skills/{name}/check-update"): _create_skill,
    ("PUT", "/api/skills/{name}/delegate"): _create_skill,
    ("POST", "/api/skills/{name}/accept"): _create_skill,
    ("GET", "/api/skills/{name}/shares"): _create_skill_shares,
    ("PUT", "/api/skills/{name}/shares"): _create_skill_shares,
    ("POST", "/api/skills/{name}/coeditors"): _create_skill_shares,
    ("DELETE", "/api/skills/{name}/coeditors/{share_id}"): _create_skill_coeditor_share,
    ("DELETE", "/api/skills/{name}/coeditors/me"): _create_skill_shares,
}


async def test_route_sweep_requires_login(app):
    routes = [r for r in _api_routes(app) if r not in PUBLIC]
    assert routes
    # guard: route flattening relies on FastAPI internals and must not silently shrink
    assert ("DELETE", "/api/model-tokens/{id}") in routes
    assert ("GET", "/api/auth/me") in routes
    assert ("POST", "/api/projects/{project_id}/approve") in routes
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        for method, path in routes:
            url = _PARAM.sub("x", path)
            r = await c.request(method, url, json={}, headers={"Content-Type": "application/json"})
            assert r.status_code == 401, f"{method} {path} -> {r.status_code}"


async def test_route_sweep_isolation(app, kdb):
    # Admin routes are role-gated, not owner-scoped (tests/test_admin_routes.py).
    parametrised = [
        r for r in _api_routes(app) if "{" in r[1] and not r[1].startswith("/api/admin/")
    ]
    missing = [r for r in parametrised if r not in ISOLATION_CASES]
    assert not missing, f"routes without an isolation case: {missing}"

    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    try:
        for (method, path), setup in ISOLATION_CASES.items():
            rid, verify = await setup(a)
            url = _PARAM.sub(rid, path)
            r = await b.request(method, url, **_attempt(method, path))
            assert r.status_code == 404, f"{method} {path} as B -> {r.status_code}"
            await verify(a)
    finally:
        await a.aclose()
        await b.aclose()


# Organisation routes where a colleague (B, a member of A's organisation) doesn't get 404:
# (status, reason). Only `/api/organisation…` routes may be here; anything else is a leak.
ADMIN_ONLY = 403
SAME_ORG_ALLOWED: dict[tuple[str, str], tuple[int, str]] = {
    ("DELETE", "/api/organisation/invites/{invite_id}"): (
        ADMIN_ONLY,
        "withdrawing an invite of their own organisation is admin-only",
    ),
    ("PATCH", "/api/organisation/members/{user_id}"): (
        ADMIN_ONLY,
        "changing a colleague's role is admin-only",
    ),
    ("DELETE", "/api/organisation/members/{user_id}"): (
        ADMIN_ONLY,
        "removing a colleague is admin-only",
    ),
    ("PUT", "/api/organisation/members/{user_id}/share"): (
        ADMIN_ONLY,
        "setting a colleague's share is admin-only",
    ),
    ("GET", "/api/organisation/members/{user_id}/handover"): (
        ADMIN_ONLY,
        "seeing what a colleague could hand over is admin-only",
    ),
    ("POST", "/api/organisation/members/{user_id}/handover"): (
        ADMIN_ONLY,
        "handing over a colleague's things is admin-only",
    ),
    ("PATCH", "/api/organisation/departments/{department_id}"): (
        ADMIN_ONLY,
        "renaming a department of their own organisation is admin-only",
    ),
    ("DELETE", "/api/organisation/departments/{department_id}"): (
        ADMIN_ONLY,
        "removing a department of their own organisation is admin-only",
    ),
    ("PUT", "/api/organisation/departments/{department_id}/members"): (
        ADMIN_ONLY,
        "setting a department's members is admin-only",
    ),
}


async def _join_org(admin: httpx.AsyncClient, person: httpx.AsyncClient, email: str) -> None:
    r = await admin.post("/api/organisation/invites", json={"email": email, "role": "member"})
    assert r.status_code == 201, r.text
    r = await person.post(f"/api/organisation/invites/{r.json()['id']}/accept", json={})
    assert r.status_code == 200, r.text


async def test_route_sweep_isolation_same_org(app, kdb):
    """A colleague without a share reaches nothing: every parametrised route answers B, a
    member of A's organisation, exactly as it answers a stranger (404), except the
    organisation's own admin-only routes listed in SAME_ORG_ALLOWED."""
    assert all(p.startswith("/api/organisation") for _, p in SAME_ORG_ALLOWED)
    assert set(SAME_ORG_ALLOWED) <= set(ISOLATION_CASES)
    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    try:
        await _join_org(a, b, "b@example.com")
        org_a = (await a.get("/api/organisation")).json()["id"]
        assert (await b.get("/api/organisation")).json()["id"] == org_a
        for (method, path), setup in ISOLATION_CASES.items():
            rid, verify = await setup(a)
            url = _PARAM.sub(rid, path)
            r = await b.request(method, url, **_attempt(method, path))
            want = SAME_ORG_ALLOWED.get((method, path), (404, ""))[0]
            assert r.status_code == want, f"{method} {path} as a colleague -> {r.status_code}"
            await verify(a)
        # B is still A's colleague throughout: no route moved them out
        assert (await b.get("/api/organisation")).json()["id"] == org_a
    finally:
        await a.aclose()
        await b.aclose()


# --- a colleague with a use share --------------------------------------------------------------
# Routes that answer B (a member of A's organisation who A's AI employee is shared with, for use)
# with something other than 404 or 403: (status, reason). Each was opened on purpose by an
# earlier task of Level 10 plan 2a, for the person's own use of it.
# Keyed by the project id: with the employee's own id they find nothing, like anyone else.
SHARED_USE_ALLOWED: dict[tuple[str, str], tuple[int, str]] = {
    ("GET", "/api/employees/{employee_id}"): (
        200,
        "the shared AI employee's page: what it does and the person's own runs (Task 3)",
    ),
    ("GET", "/api/employees/{employee_id}/thread"): (
        200,
        "the person's own chat thread with it, made on first open (Task 3)",
    ),
    ("POST", "/api/employees/{employee_id}/thread/new"): (
        201,
        "a new chat thread of the person's own (Task 3)",
    ),
    ("PUT", "/api/employees/{project_id}/routines/{key}/me"): (
        200,
        "turning a routine on or off for themselves only (Task 4)",
    ),
    ("GET", "/api/employees/{project_id}/feedback"): (
        200,
        "the person's own ratings of their own runs (Task 6)",
    ),
    ("GET", "/api/agents/{agent_id}/permissions"): (
        200,
        "the person's own always-allow rules on it, never the owner's (Task 3)",
    ),
    ("GET", "/api/agents/{agent_id}/auto-limit"): (
        200,
        "the owner's auto-approve limit, read-only: it applies to the person's runs (Task 3)",
    ),
    ("POST", "/api/agents/{project_id}/copy"): (
        201,
        "making their own copy, which carries none of A's private things (plan 2c, Task 1)",
    ),
}

# Every route Level 10 plan 2a opened to a person with a use share. SHARED_USE_ALLOWED may hold
# only these; any other answer than 404/403 is a leak.
OPENED_FOR_USE = {
    ("GET", "/api/employees/{employee_id}"),
    ("GET", "/api/employees/{employee_id}/thread"),
    ("POST", "/api/employees/{employee_id}/thread/new"),
    ("PUT", "/api/employees/{project_id}/routines/{key}/me"),
    ("POST", "/api/employees/{project_id}/feedback"),
    ("GET", "/api/employees/{project_id}/feedback"),
    ("GET", "/api/agents/{agent_id}/permissions"),
    ("DELETE", "/api/agents/{agent_id}/permissions/{app_slug}/{action}"),
    ("DELETE", "/api/agents/{agent_id}/permissions/{rule_id}"),
    ("GET", "/api/agents/{agent_id}/auto-limit"),
    # plan 2c: anyone who can use it makes their own copy
    ("POST", "/api/agents/{project_id}/copy"),
}


async def _shared_with_activity(a: httpx.AsyncClient) -> dict[str, str]:
    """A's AI employee, shared with A's organisation, with A's own use of it: a chat thread and
    a finished run, an approval waiting, a feedback item, an "always allow" rule, outside
    access with a key. Returns A's ids by path parameter name (plus a few kept for checks)."""
    from decimal import Decimal

    from sqlalchemy import select

    from zerolag.assistant import runtime as jobs
    from zerolag.assistant.models import AssistantJob, AssistantThread
    from zerolag.connections import approvals
    from zerolag.connections.approvals import ItemIn
    from zerolag.connections.models import ApprovalItem, StandingPermission
    from zerolag.employees.models import Employee
    from zerolag.feedback.models import FeedbackItem

    app = a._transport.app  # type: ignore[attr-defined]
    settings = app.state.settings
    owner = (await a.get("/api/auth/me")).json()["id"]
    employee_id, routine_id = await _make_employee(a)
    async with app.state.sessionmaker() as s:
        pid = await s.scalar(select(Employee.project_id).where(Employee.id == employee_id))
    assert (await a.post(f"/api/employees/{pid}/outside/enable", json={})).is_success
    r = await a.post(f"/api/employees/{pid}/outside/keys", json={"name": "A's key"})
    assert r.status_code == 201, r.text
    key_id = r.json()["key"]["id"]
    r = await a.put(f"/api/agents/{pid}/shares", json={"audience": "organisation"})
    assert r.status_code == 200, r.text
    share_id = r.json()["shares"][0]["id"]
    async with app.state.sessionmaker() as s:
        thread = await s.scalar(  # A's chat with it, made when it was activated
            select(AssistantThread).where(
                AssistantThread.owner_id == owner,
                AssistantThread.agent_id == pid,
                AssistantThread.routine_id.is_(None),
            )
        )
        await jobs.post_message(s, settings, thread.id, "text", {"text": "hi"}, role="user")
        message_id = await jobs.post_message(
            s, settings, thread.id, "employee", {"name": "n", "why": "w", "request": "r"}
        )
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=owner,
            agent_id=pid,
            kind="employee",
            model="m",
            status="done",
            max_steps=1,
            max_usd=Decimal(1),
            max_seconds=1,
            input_json=jobs.seal([], settings),
        )
        s.add(job)
        approval = await approvals.create(
            s,
            owner_id=owner,
            agent_id=pid,
            token_id=None,
            summary="x",
            items=[ItemIn("gmail", "SEND", "send", {"to": "a@b.co"})],
            settings=settings,
        )
        await s.flush()
        item_id = await s.scalar(
            select(ApprovalItem.id).where(ApprovalItem.approval_id == approval.id)
        )
        rule = StandingPermission(owner_id=owner, agent_id=pid, app="gmail", action="SEND")
        s.add(rule)
        feedback = FeedbackItem(
            project_id=pid,
            owner_id=owner,
            source="owner",
            origin="chat",
            run_id=job.id,
            rating="down",
            content_ciphertext=jobs.seal({"correction": "x"}, settings),
        )
        s.add(feedback)
        await s.commit()
        return {
            "project_id": pid,
            "agent_id": pid,
            "employee_id": employee_id,
            "routine_id": routine_id,
            "key": "weekly",
            "share_id": share_id,
            "thread_id": thread.id,
            "message_id": message_id,
            "job_id": job.id,
            "run_id": job.id,
            "approval_id": approval.id,
            "item_id": item_id,
            "fid": feedback.id,
            "rule_id": rule.id,
            "app_slug": "gmail",
            "action": "SEND",
            "key_id": key_id,
            "owner": owner,
        }


# A's ids that B's answers must never carry.
PRIVATE = (
    "thread_id",
    "message_id",
    "job_id",
    "approval_id",
    "item_id",
    "fid",
    "rule_id",
    "key_id",
)


async def _shared_intact(a: httpx.AsyncClient, ids: dict[str, str], feedback: bool = True) -> None:
    """A's shared employee and A's own use of it are as A left them (not `feedback`: A's
    feedback item may have been worked on, as a co-editor does)."""
    from sqlalchemy import func, select

    from zerolag.assistant.models import AssistantMessage, AssistantThread
    from zerolag.connections.models import Approval, StandingPermission
    from zerolag.employees.models import Employee, EmployeeRoutine
    from zerolag.feedback.models import FeedbackItem
    from zerolag.sharing.models import ProjectCollaborator

    app = a._transport.app  # type: ignore[attr-defined]
    pid = ids["project_id"]
    async with app.state.sessionmaker() as s:
        employee = await s.get(Employee, ids["employee_id"])
        assert employee.status == "active" and employee.webhook_secret is not None
        assert (await s.get(EmployeeRoutine, ids["routine_id"])).enabled is True
        assert (await s.get(Approval, ids["approval_id"])).status == "pending"
        assert await s.get(StandingPermission, ids["rule_id"]) is not None
        fb = await s.get(FeedbackItem, ids["fid"])
        assert fb is not None
        if feedback:
            assert (fb.status, fb.label) == ("received", "unlabelled")
        thread = await s.get(AssistantThread, ids["thread_id"])
        assert thread.archived_at is None
        said = await s.scalar(
            select(func.count())
            .select_from(AssistantMessage)
            .where(AssistantMessage.thread_id == thread.id)
        )
        assert said == 2
        assert await s.scalar(select(func.count()).select_from(ProjectCollaborator)) == 0
        helpers = await s.scalar(
            select(func.count())
            .select_from(AssistantThread)
            .where(AssistantThread.helper_user_id.is_not(None))
        )
        assert helpers == 0
        # nothing was made in A's name from B's attempts (no employee from A's message)
        projects = await s.scalar(select(func.count()).select_from(Employee))
        assert projects >= 1
    await _verify_shared(a, pid, ids["share_id"])
    d = (await a.get(f"/api/employees/{pid}/outside")).json()
    assert d["enabled"] is True and [k["id"] for k in d["keys"]] == [ids["key_id"]]


def _fill(path: str, values: dict[str, str]) -> str:
    return _PARAM.sub(lambda m: values[m.group(0)[1:-1]], path)


def _aimed_at_shared(path: str, ids: dict[str, str]) -> bool:
    return all(p[1:-1] in ids for p in _PARAM.findall(path))


async def test_route_sweep_isolation_shared_use(app, kdb):
    """A colleague A's AI employee is shared with (for use) reaches it as themselves only:
    every parametrised route aimed at A's things (the shared employee, A's threads, runs,
    approvals, feedback and rules on it, and A's other things) answers B with 404 or 403,
    except the routes opened for a person's own use (SHARED_USE_ALLOWED), and none of B's
    answers carries an id of A's."""
    assert set(SHARED_USE_ALLOWED) <= OPENED_FOR_USE
    assert OPENED_FOR_USE <= set(ISOLATION_CASES)
    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    wrong: list[str] = []
    try:
        await _join_org(a, b, "b@example.com")
        ids = await _shared_with_activity(a)
        listed = (await b.get("/api/projects/shared")).json()
        assert [x["id"] for x in listed] == [ids["project_id"]]  # the share reaches B
        for (method, path), setup in ISOLATION_CASES.items():
            keys = [ids["employee_id"], ids["project_id"]] if "{employee_id}" in path else [None]
            for key in keys:
                values = dict(ids, employee_id=key) if key else dict(ids)
                verify = None
                if not _aimed_at_shared(path, values):
                    # A's other things: their own ids fill the parameters A's employee doesn't
                    rid, verify = await setup(a)
                    values = {p[1:-1]: rid for p in _PARAM.findall(path)} | values
                url = _fill(path, values)
                attempt = _attempt(method, path)
                if (method, path) == ("POST", "/api/employees/{project_id}/feedback"):
                    # rating A's run: open to B for their own runs only
                    attempt = {"json": {"runId": ids["job_id"], "rating": "down", "from": "chat"}}
                r = await b.request(method, url, **attempt)
                by_project = key != ids["employee_id"]
                want = SHARED_USE_ALLOWED.get((method, path), (None, ""))[0] if by_project else None
                if want is None and r.status_code not in (403, 404):
                    wrong.append(f"{method} {url} -> {r.status_code}")
                elif want is not None and r.status_code != want:
                    wrong.append(f"{method} {url} -> {r.status_code}, not {want}: {r.text}")
                leaked = [k for k in PRIVATE if ids[k] in r.text]
                if r.is_success and leaked:
                    wrong.append(f"{method} {url} shows A's {leaked}")
                if verify is not None:
                    await verify(a)
                await _shared_intact(a, ids)
        # nor does any of B's lists (every GET without a parameter)
        for method, path in _api_routes(app):
            if method == "GET" and "{" not in path and not path.startswith("/api/admin/"):
                r = await b.get(path)
                leaked = [k for k in PRIVATE if ids[k] in r.text]
                if leaked:
                    wrong.append(f"GET {path} shows A's {leaked}")
        assert not wrong, "\n".join(wrong)
    finally:
        await a.aclose()
        await b.aclose()


async def _b_job(app, b_id: str, thread_id: str, agent_id: str) -> str:
    from decimal import Decimal

    from zerolag.assistant import runtime as jobs
    from zerolag.assistant.models import AssistantJob

    async with app.state.sessionmaker() as s:
        job = AssistantJob(
            thread_id=thread_id,
            owner_id=b_id,
            agent_id=agent_id,
            kind="employee",
            model="m",
            status="done",
            max_steps=1,
            max_usd=Decimal(1),
            max_seconds=1,
            input_json=jobs.seal([], app.state.settings),
        )
        s.add(job)
        await s.commit()
        return job.id


async def _used(a: httpx.AsyncClient, b: httpx.AsyncClient) -> tuple[dict, list[str]]:
    """B, A's colleague, used A's shared AI employee: a finished run in their chat, a routine
    turned on with a run in its thread, and a hand-off from it to a member of its team (on A's
    Can ask list) with a run in the hand-off's thread. Returns A's ids and the reads of B's own
    threads and runs on A's employees."""
    from sqlalchemy import select

    from zerolag.assistant.models import AssistantThread
    from zerolag.employees.models import Employee
    from zerolag.handoffs import members

    app = a._transport.app  # type: ignore[attr-defined]
    await _join_org(a, b, "b@example.com")
    ids = await _shared_with_activity(a)
    pid = ids["project_id"]
    member_employee, _ = await _make_employee(a)
    async with app.state.sessionmaker() as s:
        member = await s.scalar(select(Employee.project_id).where(Employee.id == member_employee))
        await members.set_can_ask(s, ids["owner"], pid, [member])
        await s.commit()
    b_id = (await b.get("/api/auth/me")).json()["id"]
    chat = (await b.get(f"/api/employees/{pid}/thread")).json()["id"]
    r = await b.put(f"/api/employees/{pid}/routines/weekly/me", json={"enabled": True})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        routine_thread = await s.scalar(
            select(AssistantThread.id).where(
                AssistantThread.owner_id == b_id,
                AssistantThread.routine_id == ids["routine_id"],
            )
        )
        handoff = AssistantThread(owner_id=b_id, agent_id=member, handoff=True, title="Asked")
        s.add(handoff)
        await s.commit()
        handoff_thread = handoff.id
    assert routine_thread is not None
    reads = []
    for thread_id, agent_id in (
        (chat, pid),
        (routine_thread, pid),
        (handoff_thread, member),
    ):
        job_id = await _b_job(app, b_id, thread_id, agent_id)
        reads += [
            f"/api/assistant/threads/{thread_id}",
            f"/api/assistant/threads/{thread_id}/events",
            f"/api/assistant/jobs/{job_id}/steps",
            f"/api/handoffs/trace/{job_id}",
        ]
    return ids, reads


async def _statuses(c: httpx.AsyncClient, paths: list[str]) -> dict[str, int]:
    return {p: (await c.get(p)).status_code for p in paths}


async def test_route_sweep_former_member_finds_none_of_the_routes_opened_for_use(app, kdb):
    """Someone who used A's shared AI employee and then left A's organisation gets 404 on
    every route opened for use."""
    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    try:
        ids, _reads = await _used(a, b)
        assert (await b.post("/api/organisation/leave", json={})).status_code == 204
        by_name = dict(ids, employee_id=ids["project_id"])
        wrong = []
        for method, path in sorted(OPENED_FOR_USE):
            url = _fill(path, by_name)
            attempt = _attempt(method, path)
            if (method, path) == ("POST", "/api/employees/{project_id}/feedback"):
                attempt = {"json": {"runId": ids["job_id"], "rating": "down", "from": "chat"}}
            r = await b.request(method, url, **attempt)
            if r.status_code != 404:
                wrong.append(f"{method} {url} -> {r.status_code}")
        assert not wrong, "\n".join(wrong)
        await _shared_intact(a, ids)
    finally:
        await a.aclose()
        await b.aclose()


async def test_route_sweep_own_threads_on_a_shared_employee_follow_access(app, kdb):
    """B's own threads and runs on A's shared AI employee (chat, routine, and a hand-off to a
    member of its team) are B's to read while it is shared with them. Once the share is
    withdrawn B is told so; once B has left the organisation, B finds nothing."""
    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    from zerolag.assistant import runtime as jobs

    app = a._transport.app  # type: ignore[attr-defined]
    try:
        ids, reads = await _used(a, b)
        assert await _statuses(b, reads) == dict.fromkeys(reads, 200)
        chat = reads[0].rsplit("/", 1)[1]
        async with app.state.sessionmaker() as s:  # a proposal in B's chat with it
            proposal = await jobs.post_message(
                s, app.state.settings, chat, "employee", {"name": "n", "why": "w", "request": "r"}
            )
            await s.commit()
        create = f"/api/assistant/messages/{proposal}/create-employee"
        # B's own runs: B may always stop them
        stops = [p.replace("/steps", "/stop") for p in reads if p.endswith("/steps")]
        r = await a.put(f"/api/agents/{ids['project_id']}/shares", json={"audience": "only_me"})
        assert r.status_code == 200, r.text
        assert await _statuses(b, reads) == dict.fromkeys(reads, 409)
        r = await b.get(reads[0])
        assert r.json()["detail"] == "This AI employee isn't shared with you any more."
        r = await b.post(f"{reads[0]}/messages", json={"message": "hi"})
        assert r.status_code == 409, r.text
        assert (await b.post(create, json={})).status_code == 409
        for stop in stops:
            assert (await b.post(stop, json={})).status_code == 204, stop
        assert (await b.post("/api/organisation/leave", json={})).status_code == 204
        assert await _statuses(b, reads) == dict.fromkeys(reads, 404)
        r = await b.post(f"{reads[0]}/messages", json={"message": "hi"})
        assert r.status_code == 404, r.text
        assert (await b.post(create, json={})).status_code == 404
        for stop in stops:
            assert (await b.post(stop, json={})).status_code == 204, stop
    finally:
        await a.aclose()
        await b.aclose()


async def test_route_sweep_former_member_finds_no_leftover_routine_thread(app, kdb):
    """Someone who used A's shared AI employee and then left A's organisation (the share still
    in place) finds nothing of it: not their chat, routine or hand-off threads, their events,
    their runs' steps or traces."""
    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    try:
        _ids, reads = await _used(a, b)
        assert (await b.post("/api/organisation/leave", json={})).status_code == 204
        assert await _statuses(b, reads) == dict.fromkeys(reads, 404)
    finally:
        await a.aclose()
        await b.aclose()


# --- a co-editor --------------------------------------------------------------------------------
# B, a member of A's organisation, is a co-editor of A's AI employee (a person edit share, Level
# 10 plan 2b). Routes on it that answer B with something other than 404: (status, reason). Each
# is a route a co-editor works on the agent through, or their own use of it. Everything else on
# A's agent (the owner-only routes: deploy, shares and co-editors, autonomy, outside access, Can
# ask, team build, revert, usage, activity, knowledge uploads, skills, the auto-approve limit) is
# 404, as for a stranger. The statuses are those of A's employee as seeded: no build yet, no test
# session, no saved cases.
_WORKS = "a co-editor works on the agent like the owner (plan 2b)"
_SESSION = "the agent's test session, a co-editor's to use; none is running"
EDITOR_ALLOWED: dict[tuple[str, str], tuple[int, str]] = {
    ("GET", "/api/projects/{project_id}"): (200, f"the workspace: plan and transcript; {_WORKS}"),
    ("POST", "/api/projects/{project_id}/messages"): (200, f"the builder chat; {_WORKS}"),
    ("POST", "/api/projects/{project_id}/approve"): (
        200,
        "approving the plan, which a co-editor may put live (plan 2b, Task 3)",
    ),
    ("GET", "/api/projects/{project_id}/versions"): (200, f"the plan's versions; {_WORKS}"),
    ("GET", "/api/projects/{project_id}/changes"): (200, f"the Changes tab; {_WORKS}"),
    ("DELETE", "/api/agents/{project_id}/coeditors/me"): (
        204,
        "a co-editor leaves (Leave); the sweep makes B a co-editor again after it",
    ),
    ("DELETE", "/api/projects/{project_id}/collaborators/{user_id}"): (
        403,
        "a refusal, no data: only the owner removes others (an outside collaborator may go)",
    ),
    ("GET", "/api/projects/{project_id}/cases"): (200, f"the saved tests; {_WORKS}"),
    ("POST", "/api/projects/{project_id}/cases"): (201, f"adding a saved test; {_WORKS}"),
    ("POST", "/api/projects/{project_id}/cases/runs"): (202, f"running the saved tests; {_WORKS}"),
    ("GET", "/api/projects/{project_id}/cases/runs/latest"): (
        200,
        f"the latest test run; {_WORKS}",
    ),
    ("POST", "/api/projects/{project_id}/feedback"): (
        409,
        "rating a test run: refused here only because run_1 isn't one of the agent's test runs",
    ),
    ("GET", "/api/projects/{project_id}/feedback"): (
        200,
        "the feedback inbox: items B didn't rate only in their redacted form (plan 2b, Task 2)",
    ),
    ("POST", "/api/projects/{project_id}/feedback/{fid}/accept"): (
        409,
        "making a test from feedback: A's item is redacted for B, so it has no conversation",
    ),
    ("POST", "/api/projects/{project_id}/feedback/{fid}/dismiss"): (200, f"the inbox; {_WORKS}"),
    ("POST", "/api/projects/{project_id}/feedback/{fid}/label"): (200, f"the inbox; {_WORKS}"),
    ("POST", "/api/projects/{project_id}/feedback/{fid}/sort"): (200, f"the inbox; {_WORKS}"),
    ("POST", "/api/projects/{project_id}/improvements"): (
        202,
        f"starting an improvement on B's saved test (the improver runs in the background); {_WORKS}",
    ),
    ("GET", "/api/projects/{project_id}/improvements/latest"): (200, f"Improve; {_WORKS}"),
    ("POST", "/api/projects/{project_id}/rebuild"): (409, f"rebuilding (nothing built); {_WORKS}"),
    ("POST", "/api/projects/{project_id}/rebuild-template"): (
        409,
        f"rebuilding (nothing built); {_WORKS}",
    ),
    ("POST", "/api/projects/{project_id}/preview"): (
        409,
        f"the test session (not built); {_WORKS}",
    ),
    ("GET", "/api/projects/{project_id}/preview"): (200, _SESSION),
    ("DELETE", "/api/projects/{project_id}/preview"): (200, _SESSION),
    ("POST", "/api/projects/{project_id}/preview/runs"): (409, _SESSION),
    ("POST", "/api/projects/{project_id}/preview/tasks"): (409, _SESSION),
    ("GET", "/api/projects/{project_id}/preview/tasks"): (409, _SESSION),
    ("GET", "/api/projects/{project_id}/preview/tasks/{task_id}"): (409, _SESSION),
    ("GET", "/api/projects/{project_id}/preview/tasks/{task_id}/items"): (409, _SESSION),
    ("POST", "/api/projects/{project_id}/preview/tasks/{task_id}/cancel"): (409, _SESSION),
    ("GET", "/api/projects/{project_id}/preview/tasks/{task_id}/events"): (409, _SESSION),
    ("POST", "/api/projects/{project_id}/preview/restart"): (409, _SESSION),
    ("DELETE", "/api/projects/{project_id}/preview/memory"): (409, _SESSION),
    ("GET", "/api/projects/{project_id}/preview/runs/{run_id}"): (409, _SESSION),
    ("POST", "/api/projects/{project_id}/preview/conversations"): (409, _SESSION),
    ("POST", "/api/projects/{project_id}/preview/conversations/{conversation_id}/messages"): (
        409,
        _SESSION,
    ),
    ("GET", "/api/knowledge/agents/{agent_id}"): (
        200,
        "the agent's own knowledge as collaborators read it: nothing else of A's (Task 2)",
    ),
    ("POST", "/api/knowledge/agents/{agent_id}/search"): (
        200,
        "searching the agent's own knowledge, as collaborators do (Task 2)",
    ),
    # B's own use of the employee, as with a use share (SHARED_USE_ALLOWED)
    ("POST", "/api/agents/{project_id}/copy"): SHARED_USE_ALLOWED[
        ("POST", "/api/agents/{project_id}/copy")
    ],
    ("GET", "/api/agents/{agent_id}/permissions"): SHARED_USE_ALLOWED[
        ("GET", "/api/agents/{agent_id}/permissions")
    ],
    ("GET", "/api/agents/{agent_id}/auto-limit"): SHARED_USE_ALLOWED[
        ("GET", "/api/agents/{agent_id}/auto-limit")
    ],
    ("GET", "/api/employees/{employee_id}"): SHARED_USE_ALLOWED[
        ("GET", "/api/employees/{employee_id}")
    ],
    ("GET", "/api/employees/{employee_id}/thread"): SHARED_USE_ALLOWED[
        ("GET", "/api/employees/{employee_id}/thread")
    ],
    ("POST", "/api/employees/{employee_id}/thread/new"): SHARED_USE_ALLOWED[
        ("POST", "/api/employees/{employee_id}/thread/new")
    ],
    ("PUT", "/api/employees/{project_id}/routines/{key}/me"): SHARED_USE_ALLOWED[
        ("PUT", "/api/employees/{project_id}/routines/{key}/me")
    ],
    ("POST", "/api/employees/{project_id}/feedback"): (
        409,
        "rating their own run of it: refused here only because run_1 isn't one of B's runs",
    ),
    ("GET", "/api/employees/{project_id}/feedback"): SHARED_USE_ALLOWED[
        ("GET", "/api/employees/{project_id}/feedback")
    ],
}

# Well-formed bodies for B's attempts where `_attempt`'s wouldn't pass validation, so each answer
# above comes from the route itself.
EDITOR_BODIES: dict[tuple[str, str], dict] = {
    ("POST", "/api/projects/{project_id}/cases"): {
        "json": {"case": {"input": "hi", "checks": [{"kind": "contains", "value": "x"}]}}
    },
    ("POST", "/api/projects/{project_id}/preview/runs"): {"json": {"input": "hi"}},
    ("POST", "/api/projects/{project_id}/preview/conversations/{conversation_id}/messages"): {
        "json": {"message": "hi"}
    },
}

# A's own use of the employee (as in PRIVATE, less the feedback item, which a co-editor works on
# in its redacted form): never in B's answers.
EDITOR_PRIVATE = (
    "thread_id",
    "message_id",
    "job_id",
    "approval_id",
    "item_id",
    "rule_id",
    "key_id",
)
# The private content of a feedback item A rated: never in B's answers (only its correction and
# step are).
A_RATED = {
    "input": "A-private-input-7f3",
    "output": "A-private-output-7f3",
    "history": [{"role": "user", "content": "A-private-history-7f3"}],
}
A_RATED_DRAFT = {"input": "A-private-draft-7f3"}
A_RATED_REASON = "A-private-reason-7f3"
A_KB = "A private ledger 7f3"
A_SKILL = "a-private-skill-7f3"


async def _coedited(a: httpx.AsyncClient, b: httpx.AsyncClient) -> tuple[dict, dict[str, str]]:
    """B, A's colleague, made a co-editor of A's AI employee (with A's own use of it, as for the
    shared-use sweep), and A's other things seeded: another agent and another AI employee, a
    connection, a knowledge base the plan doesn't use, another skill and a feedback item A
    rated. Returns A's ids and the values (by what they are) B's answers must never carry."""
    from sqlalchemy import select

    from zerolag.builder.models import PrdVersion
    from zerolag.employees.models import Employee
    from zerolag.feedback import store as feedback_store
    from zerolag.feedback.models import FeedbackItem

    app = a._transport.app  # type: ignore[attr-defined]
    settings = app.state.settings
    await _join_org(a, b, "b@example.com")
    ids = await _shared_with_activity(a)
    async with app.state.sessionmaker() as s:  # a named plan, so B's builder turn can run
        plan = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == ids["project_id"]))
        plan.data = {**plan.data, "name": "E"}
        await s.commit()
    r = await a.post(f"/api/agents/{ids['project_id']}/coeditors", json={"email": "b@example.com"})
    assert r.status_code == 201, r.text
    other_agent, _ = await _create_project(a)
    other_employee, _ = await _make_employee(a)
    async with app.state.sessionmaker() as s:
        other_employee_agent = await s.scalar(
            select(Employee.project_id).where(Employee.id == other_employee)
        )
    connection, _ = await _create_connection(a)
    r = await a.post("/api/knowledge/bases", json={"name": A_KB})
    assert r.status_code == 201, r.text
    kb = r.json()["id"]
    r = await a.post(
        "/api/skills", json={"name": A_SKILL, "description": "d", "body": "b", "files": {}}
    )
    assert r.status_code == 201, r.text
    async with app.state.sessionmaker() as s:
        s.add(
            FeedbackItem(
                project_id=ids["project_id"],
                owner_id=ids["owner"],
                source="owner",
                origin="test",
                run_id="A-private-run-7f3",
                rating="down",
                content_ciphertext=feedback_store.seal_content(
                    {"correction": "Say sorry", **A_RATED, "userId": None}, settings
                ),
                draft_ciphertext=feedback_store.seal_content(A_RATED_DRAFT, settings),
                label="fix",
                label_reason=A_RATED_REASON,
            )
        )
        await s.commit()
    never = {k: ids[k] for k in EDITOR_PRIVATE} | {
        "other agent": other_agent,
        "other employee": other_employee,
        "other employee agent": other_employee_agent,
        "connection": connection,
        "knowledge base id": kb,
        "knowledge base name": A_KB,
        "other skill": A_SKILL,
        "rated run": "A-private-run-7f3",
        "rated input": A_RATED["input"],
        "rated output": A_RATED["output"],
        "rated history": "A-private-history-7f3",
        "rated draft": A_RATED_DRAFT["input"],
        "rated label reason": A_RATED_REASON,
    }
    return ids, never


async def test_route_sweep_isolation_coeditor(app, kdb, upstream_mock):
    """A co-editor of A's AI employee works on it and reaches nothing more: every parametrised
    route on it answers B with 404 except those in EDITOR_ALLOWED, every route at A's other
    things answers as it does any colleague, and none of B's answers (nor B's lists) carries
    A's other agents, connections, knowledge, skills, A's own use of the employee or the
    private content of feedback A rated."""
    import asyncio

    from test_builder_loop import Script

    from zerolag.improve import run as improve_run

    assert set(EDITOR_ALLOWED) <= set(ISOLATION_CASES)
    assert set(EDITOR_BODIES) <= set(EDITOR_ALLOWED)
    Script(upstream_mock)  # B's builder turn
    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    wrong: list[str] = []
    try:
        ids, never = await _coedited(a, b)
        listed = (await b.get("/api/projects/shared")).json()
        assert [(x["id"], x["access"]) for x in listed] == [(ids["project_id"], "edit")]
        pid = ids["project_id"]
        for (method, path), setup in ISOLATION_CASES.items():
            keys = [ids["employee_id"], pid] if "{employee_id}" in path else [None]
            for key in keys:
                values = dict(ids, employee_id=key) if key else dict(ids)
                if (method, path) == ("DELETE", "/api/agents/{project_id}/coeditors/{share_id}"):
                    values["share_id"] = (await a.get(f"/api/agents/{pid}/coeditors")).json()[
                        "coeditors"
                    ][0]["share_id"]  # B's own co-editor share: only A removes it
                verify = None
                if not _aimed_at_shared(path, values):
                    # A's other things: their own ids fill the parameters A's employee doesn't
                    rid, verify = await setup(a)
                    values = {p[1:-1]: rid for p in _PARAM.findall(path)} | values
                url = _fill(path, values)
                attempt = EDITOR_BODIES.get((method, path)) or _attempt(method, path)
                r = await b.request(method, url, **attempt)
                # on A's employee by its project id (by its employee id B finds nothing)
                on_agent = pid in url.split("?")[0].split("/")
                if on_agent:
                    want = EDITOR_ALLOWED.get((method, path), (404, ""))[0]
                else:
                    want = SAME_ORG_ALLOWED.get((method, path), (404, ""))[0]
                if r.status_code != want:
                    wrong.append(f"{method} {url} -> {r.status_code}, not {want}: {r.text[:200]}")
                leaked = [k for k, v in never.items() if v in r.text]
                if r.is_success and leaked:
                    wrong.append(f"{method} {url} shows A's {leaked}")
                if verify is not None:
                    await verify(a)
                if (method, path) == ("DELETE", "/api/agents/{project_id}/coeditors/me"):
                    # B left; A makes them a co-editor again for the rest of the sweep
                    r = await a.post(
                        f"/api/agents/{pid}/coeditors", json={"email": "b@example.com"}
                    )
                    assert r.status_code == 201, r.text
                await _shared_intact(a, ids, feedback=False)
        # nor does any of B's lists (every GET without a parameter)
        for method, path in _api_routes(app):
            if method == "GET" and "{" not in path and not path.startswith("/api/admin/"):
                r = await b.get(path)
                leaked = [k for k, v in never.items() if v in r.text]
                if leaked:
                    wrong.append(f"GET {path} shows A's {leaked}")
        assert not wrong, "\n".join(wrong)
    finally:
        await asyncio.wait_for(improve_run.wait_idle(), 30)  # B's improvement ends here
        await a.aclose()
        await b.aclose()


# /v1 calls on an agent a co-editor's token makes (every permission, all agents): the edit level's
# (the workspace) answer as the route does; every other call on it is the owner's (403, too low).
V1_EDITOR_ALLOWED: dict[tuple[str, str], str] = {
    ("GET", "/v1/agents/{project_id}"): "seeing it (use)",
    ("GET", "/v1/agents/{project_id}/plan"): "its plan",
    ("GET", "/v1/agents/{project_id}/versions"): "its versions",
    ("GET", "/v1/agents/{project_id}/tests"): "its saved tests",
    ("POST", "/v1/agents/{project_id}/tests"): "adding a saved test",
    ("PUT", "/v1/agents/{project_id}/tests/{case}"): "changing a saved test",
    ("POST", "/v1/agents/{project_id}/tests/runs"): "running the saved tests",
    ("GET", "/v1/agents/{project_id}/tests/runs/{run}"): "a test run",
    ("GET", "/v1/agents/{project_id}/feedback"): "the feedback inbox, redacted as in Studio",
    ("POST", "/v1/agents/{project_id}/feedback"): "rating a test run",
    ("GET", "/v1/agents/{project_id}/improvements/latest"): "Improve",
    ("POST", "/v1/agents/{project_id}/improvements"): "starting an improvement",
    ("POST", "/v1/agents/{project_id}/improvements/{improvement}/keep"): "keeping one",
    ("POST", "/v1/agents/{project_id}/improvements/{improvement}/discard"): "discarding one",
    ("POST", "/v1/agents/{project_id}/messages"): "the builder chat",
    ("GET", "/v1/agents/{project_id}/turns/{turn}"): "a builder turn",
    ("POST", "/v1/agents/{project_id}/plan/approve"): "approving the plan (plan 2b, Task 3)",
    ("POST", "/v1/agents/{project_id}/preview"): "the test session",
    ("POST", "/v1/agents/{project_id}/preview/runs"): "a test run in it",
    ("POST", "/v1/agents/{project_id}/preview/messages"): "a test chat in it",
}

# Well-formed bodies, so each answer comes from the level check or the call itself.
V1_BODIES: dict[str, object] = {
    "/messages": {"message": "Make it friendlier"},
    "/tests": {"case": {"input": "Hi", "checks": []}},
    "/tests/{case}": {"case": {"input": "Hi", "checks": []}},
    "/feedback": {"run_id": "r1", "rating": "down"},
    "/preview/runs": {"input": "hi"},
    "/preview/messages": {"message": "hi"},
    "/versions/revert": {"version": 1},
    "/can-ask": {"member_ids": []},
    "/autonomy": {"mode": "off"},
    "/connections/requests": {"app": "gmail"},
    "/tokens/requests": {"name": "B's"},
}


async def test_route_sweep_v1_coeditor_token_follows_their_level(app, kdb, upstream_mock):
    """B's personal token (every permission, "all agents") on A's AI employee B co-edits: the
    edit-level calls (V1_EDITOR_ALLOWED) pass the level check, every other call on it is the
    owner's (403), and no answer, nor any of B's lists, carries A's other agents or A's other
    private things."""
    import asyncio

    from test_builder_loop import Script
    from test_personal_tokens import _make

    from zerolag.improve import run as improve_run
    from zerolag.outside.permissions import PERMISSIONS
    from zerolag.public_api import core

    Script(upstream_mock)  # B's builder turn
    on_agent = [k for k in core.CALLS if k[1].startswith("/v1/agents/{project_id}")]
    assert set(V1_EDITOR_ALLOWED) <= set(on_agent)
    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    wrong: list[str] = []
    try:
        ids, never = await _coedited(a, b)
        pid = ids["project_id"]
        b_id = (await b.get("/api/auth/me")).json()["id"]
        _t, plain = await _make(
            app, b_id, permissions=list(PERMISSIONS), all_agents=True, confirm_risky=False
        )
        h = {"Authorization": f"Bearer {plain}"}
        turns: list[str] = []
        for method, path in sorted(on_agent):
            rest = path.removeprefix("/v1/agents/{project_id}")
            url = _PARAM.sub(lambda m: pid if m.group(0) == "{project_id}" else "x", path)
            r = await b.request(method, url, json=V1_BODIES.get(rest), headers=h)
            refused = r.status_code in (403, 404) and r.json().get("detail") in (
                core.LEVEL_TOO_LOW,
                core.AGENT_NOT_FOUND,
            )
            if (method, path) in V1_EDITOR_ALLOWED:
                if refused:
                    wrong.append(f"{method} {url} -> {r.status_code} {r.text}, not reached")
            elif (r.status_code, r.json().get("detail")) != (403, core.LEVEL_TOO_LOW):
                wrong.append(f"{method} {url} -> {r.status_code} {r.text[:200]}, not 403")
            leaked = [k for k, v in never.items() if v in r.text]
            if r.is_success and leaked:
                wrong.append(f"{method} {url} shows A's {leaked}")
            if rest == "/messages" and r.status_code == 202:
                turns.append(f"/v1/agents/{pid}/turns/{r.json()['id']}")
        for turn in turns:  # B's builder turn ends before the test does
            for _ in range(500):
                if (await b.get(turn, headers=h)).json()["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.01)
        # A's other things by their own ids: not there
        for url in (
            f"/v1/agents/{never['other agent']}",
            f"/v1/agents/{never['other employee agent']}",
            f"/v1/skills/{A_SKILL}",
            f"/v1/tasks/{ids['job_id']}",
        ):
            r = await b.get(url, headers=h)
            if r.status_code != 404:
                wrong.append(f"GET {url} -> {r.status_code}, not 404")
        # nor does any of B's lists
        for method, path in core.CALLS:
            if method == "GET" and "{" not in path:
                r = await b.get(path, headers=h)
                if not r.is_success:
                    wrong.append(f"GET {path} -> {r.status_code} {r.text[:200]}")
                leaked = [k for k, v in never.items() if v in r.text]
                if leaked:
                    wrong.append(f"GET {path} shows A's {leaked}")
        listed = [x["id"] for x in (await b.get("/v1/agents", headers=h)).json()["agents"]]
        assert listed == [pid]  # the one shared agent; B has none of their own
        assert not wrong, "\n".join(wrong)
        await _shared_intact(a, ids, feedback=False)
    finally:
        await asyncio.wait_for(improve_run.wait_idle(), 30)  # an improvement B started ends here
        await a.aclose()
        await b.aclose()


async def test_route_sweep_v1_colleague_token_cant_read_their_agent(app):
    """B's personal token reaching all of B's agents doesn't reach a colleague's agent."""
    from test_personal_tokens import _make

    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    try:
        await _join_org(a, b, "b@example.com")
        project_id, _ = await _create_project(a)
        b_id = (await b.get("/api/auth/me")).json()["id"]
        _token, plaintext = await _make(app, b_id, all_agents=True)
        headers = {"Authorization": f"Bearer {plaintext}"}
        r = await b.get(f"/v1/agents/{project_id}", headers=headers)
        assert r.status_code == 404, r.text
        listed = (await b.get("/v1/agents", headers=headers)).json()
        assert project_id not in str(listed)
    finally:
        await a.aclose()
        await b.aclose()


async def test_route_sweep_body_routes_require_json(app, kdb):
    """CSRF guard: every body-carrying /api route refuses a non-JSON content type."""
    routes = [r for r in _api_routes(app) if r[0] in {"POST", "PUT", "PATCH"}]
    assert ("POST", "/api/projects") in routes
    assert ("POST", "/api/projects/{project_id}/approve") in routes
    c = await _user_client(app, "a@example.com")
    try:
        for method, path in routes:
            url = _PARAM.sub("x", path)
            for headers in ({"Content-Type": "text/plain"}, {}):
                r = await c.request(method, url, content=b"{}", headers=headers)
                assert r.status_code == 415, f"{method} {path} {headers} -> {r.status_code}"
    finally:
        await c.aclose()


async def test_route_sweep_tools_require_a_model_token(app):
    """POST /tools/{name} is outside /api: it takes a zlm_ token, never a login cookie."""
    tool_routes = [
        (m, p)
        for r in _walk(app.routes)
        for p in [getattr(r, "path", "")]
        if p.startswith("/tools/")
        for m in sorted((getattr(r, "methods", None) or set()) - {"HEAD"})
    ]
    assert tool_routes == [("POST", "/tools/{name}")]
    c = await _user_client(app, "a@example.com")  # a logged-in session is not enough
    try:
        for name in ("calculator", "web_search", "no_such_tool"):
            for headers in ({}, {"Authorization": "Bearer zlm_nope"}, {"X-Api-Key": "x"}):
                r = await c.post(f"/tools/{name}", json={"expression": "1"}, headers=headers)
                assert r.status_code == 401, (name, headers, r.status_code)
    finally:
        await c.aclose()


async def test_route_sweep_employee_routes_take_an_employee_key(app):
    """/employees/<slug>/… is outside /api: an employee key (zle_…), never a login cookie.
    Only /health answers without one."""
    employee_routes = sorted(
        (m, p)
        for r in _walk(app.routes)
        for p in [getattr(r, "path", "")]
        if p.startswith("/employees/")
        for m in ((getattr(r, "methods", None) or {"ANY"}) - {"HEAD", "OPTIONS"})
    )
    keyed = [
        ("GET", "/employees/{slug}/v1/tasks"),
        ("GET", "/employees/{slug}/v1/tasks/{task_id}"),
        ("GET", "/employees/{slug}/v1/tasks/{task_id}/events"),
        ("POST", "/employees/{slug}/v1/tasks"),
        ("POST", "/employees/{slug}/v1/tasks/{task_id}/cancel"),
        ("POST", "/employees/{slug}/v1/approvals/{approval_id}/decision"),  # a use token's
        ("ANY", "/employees/{slug}/mcp"),
        ("ANY", "/employees/{slug}/a2a"),
    ]
    public = [
        ("GET", "/employees/{slug}/health"),
        ("ANY", "/employees/{slug}/.well-known/agent-card.json"),  # a card, like /health
    ]
    catch_all = "/employees/{slug}/{path:path}"
    assert [r for r in employee_routes if r[1] != catch_all] == sorted([*public, *keyed])
    from test_employees import _employee

    from zerolag.outside import keys

    c = await _user_client(app, "a@example.com")  # a logged-in session is not enough
    try:
        owner = (await c.get("/api/auth/me")).json()["id"]
        employee = await _employee(app, owner)
        async with app.state.sessionmaker() as s:
            employee = await keys.enable(s, owner, employee.project_id, app.state.settings)
            await s.commit()
        for method, path in keyed:
            url = path.replace("{slug}", employee.slug or "").replace("{task_id}", "etk_x")
            url = url.replace("{approval_id}", "apr_x")
            for headers in ({}, {"Authorization": "Bearer zle_nope"}, {"X-Api-Key": "x"}):
                r = await c.request(
                    "POST" if method == "ANY" else method,
                    url,
                    json={"input": "hi"},
                    headers=headers,
                )
                assert r.status_code == 401, (method, path, headers, r.status_code)
        assert (await c.get(f"/employees/{employee.slug}/health")).status_code == 200
        card = f"/employees/{employee.slug}/.well-known/agent-card.json"
        assert (await c.get(card)).status_code == 200  # public: no key
    finally:
        await c.aclose()


async def test_route_sweep_history_search_is_not_a_gateway_tool(app):
    """`history_search` runs in-process in a job: no gateway registry entry, no /tools route."""
    from test_tools_gateway import _token

    from zerolag.tools.registry import REGISTRY

    assert "history_search" not in REGISTRY
    plaintext, _ = await _token(app, "agent", email="hs@example.com", agent_id="prj_x")
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    try:
        r = await c.post(
            "/tools/history_search",
            json={"query": "x"},
            headers={"Authorization": f"Bearer {plaintext}"},
        )
        assert r.status_code == 404
    finally:
        await c.aclose()


async def test_route_sweep_v1_routes_take_a_personal_token(app):
    """/v1/… is outside /api: a personal token (zlp_…), never a login cookie or another key.
    Every route there is a declared call, or the catch-all."""
    from zerolag.public_api import core

    v1 = sorted(
        (m, p)
        for r in _walk(app.routes)
        for p in [getattr(r, "path", "")]
        if p == "/v1" or p.startswith("/v1/")
        for m in ((getattr(r, "methods", None) or set()) - {"HEAD", "OPTIONS"})
    )
    calls = [r for r in v1 if r[1] not in ("/v1", "/v1/{path:path}")]
    assert calls and all(r in core.CALLS for r in calls)
    c = await _user_client(app, "a@example.com")  # a logged-in session is not enough
    try:
        for method, path in calls:
            url = _PARAM.sub("x", path)
            for headers in ({}, {"Authorization": "Bearer zle_nope"}, {"X-Api-Key": "x"}):
                r = await c.request(method, url, headers=headers)
                assert r.status_code == 401, (method, path, headers, r.status_code)
    finally:
        await c.aclose()


# --- shared skills (Level 10 plan 2c, Task 2) --------------------------------------------------
# B, A's colleague, has A's skill shared with them: at `use` (A's organisation, for use) or at
# `edit` (B is a co-editor of it). Skill routes on it that answer B with something other than
# 404: (status, reason). Sharing it and its co-editors stay A's (404, as for anyone, also B's own
# co-editor share by its id); deleting it is A's (403, a plain sentence). A's other skill, not
# shared, is 404 on every route.
_LIBRARY = "a shared skill is in the person's library"
SKILL_USE_ALLOWED: dict[tuple[str, str], tuple[int, str]] = {
    ("GET", "/api/skills/{name}"): (200, f"reading it; {_LIBRARY}"),
    ("GET", "/api/skills/{name}/versions/{version}"): (200, f"an earlier version; {_LIBRARY}"),
    ("PUT", "/api/skills/{name}"): (403, "changing it needs an edit share"),
    ("DELETE", "/api/skills/{name}"): (403, "deleting it is the owner's"),
    ("POST", "/api/skills/{name}/copy"): (201, "copying it into their own library"),
    ("POST", "/api/skills/{name}/check-update"): (403, "checking its link is editing"),
    ("PUT", "/api/skills/{name}/delegate"): (200, "turning it on for their own Delegate"),
    ("POST", "/api/skills/{name}/accept"): (200, "the version their own Delegate uses"),
}
SKILL_EDIT_ALLOWED: dict[tuple[str, str], tuple[int, str]] = SKILL_USE_ALLOWED | {
    ("PUT", "/api/skills/{name}"): (200, "a new version, waiting for the owner's Delegate"),
    ("POST", "/api/skills/{name}/check-update"): (422, "editing; it wasn't imported from a link"),
    ("DELETE", "/api/skills/{name}/coeditors/me"): (
        204,
        "a co-editor leaves (Leave); the sweep makes B a co-editor again after it",
    ),
}
SHARED_SKILL = "shared-steps-7f3"
SHARED_SKILL_BODY = "Shared steps 7f3"
OTHER_SKILL_BODY = "A-private-skill-body-7f3"


async def _skill_shared_with(a: httpx.AsyncClient, b: httpx.AsyncClient, level: str) -> dict:
    """A's skill shared with B at `level`, A's other skill (not shared) and another agent of
    A's. Returns the ids, and the values B's answers must never carry."""
    await _join_org(a, b, "b@example.com")
    r = await a.post(
        "/api/skills",
        json={"name": SHARED_SKILL, "description": "d", "body": SHARED_SKILL_BODY, "files": {}},
    )
    assert r.status_code == 201, r.text
    r = await a.post(
        "/api/skills",
        json={"name": A_SKILL, "description": "d", "body": OTHER_SKILL_BODY, "files": {}},
    )
    assert r.status_code == 201, r.text
    if level == "use":
        r = await a.put(f"/api/skills/{SHARED_SKILL}/shares", json={"audience": "organisation"})
        assert r.status_code == 200, r.text
        share_id = r.json()["shares"][0]["id"]
    else:
        r = await a.post(f"/api/skills/{SHARED_SKILL}/coeditors", json={"email": "b@example.com"})
        assert r.status_code == 201, r.text
        share_id = r.json()["coeditors"][0]["share_id"]
    other_agent, _ = await _create_project(a)
    never = {
        "other skill": A_SKILL,
        "other skill body": OTHER_SKILL_BODY,
        "other agent": other_agent,
    }
    return {"share_id": share_id, "version": "1"}, never


async def _shared_skill_intact(a: httpx.AsyncClient, share_id: str, level: str) -> None:
    """A's two skills are A's, the shared one still shared the same way, and A's Delegate still
    uses A's own version (a co-editor's version waits for A)."""
    d = (await a.get(f"/api/skills/{SHARED_SKILL}")).json()
    assert (d["level"], d["delegate_version"]) == ("owner", 1)
    numbers = [v["version"] for v in d["versions"]]  # newest first
    assert numbers == list(range(len(numbers), 0, -1)) and d["version"] == numbers[0]
    first, *later = reversed(d["versions"])
    assert first["editor"] is None  # A's own first version, the one A's Delegate uses
    if level == "use" or not later:  # nothing of B's: A's text, nothing waiting
        assert (numbers, d["body"], d["pending_token_version"]) == ([1], SHARED_SKILL_BODY, None)
    else:  # B's edits: each a co-editor's version, the latest waiting for A to accept
        assert all(v["editor"] == "b@example.com" for v in later)
        assert (d["body"], d["pending_token_version"]) == ("b", numbers[0])
    other = (await a.get(f"/api/skills/{A_SKILL}")).json()
    assert (other["level"], other["body"], other["version"]) == ("owner", OTHER_SKILL_BODY, 1)
    shares = (await a.get(f"/api/skills/{SHARED_SKILL}/shares")).json()
    held = shares["shares"] if level == "use" else shares["coeditors"]
    assert [s.get("id") or s.get("share_id") for s in held] == [share_id]


@pytest.mark.parametrize("level", ["use", "edit"])
async def test_route_sweep_isolation_shared_skill(app, kdb, level):
    """B reaches A's skill shared with them at their level only: every skill route on it
    answers as SKILL_USE_ALLOWED / SKILL_EDIT_ALLOWED says (else 404), every skill route on A's
    other skill is 404, and no answer of B's (nor any of B's lists) carries A's other skill,
    its text, or A's other agents."""
    allowed = SKILL_USE_ALLOWED if level == "use" else SKILL_EDIT_ALLOWED
    routes = [k for k in ISOLATION_CASES if k[1].startswith("/api/skills/{name}")]
    assert set(allowed) <= set(routes)
    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    wrong: list[str] = []
    try:
        ids, never = await _skill_shared_with(a, b, level)
        mine = (await b.get("/api/skills")).json()
        shared = [s for s in mine if s["name"] == SHARED_SKILL]
        assert [(s["level"], s["shared_by"]) for s in shared] == [(level, "a@example.com")]
        for method, path in routes:
            for name, want in ((SHARED_SKILL, None), (A_SKILL, 404)):
                url = _fill(path, dict(ids, name=name))
                r = await b.request(method, url, **_attempt(method, path))
                expected = want or allowed.get((method, path), (404, ""))[0]
                if r.status_code != expected:
                    wrong.append(f"{method} {url} -> {r.status_code}, not {expected}: {r.text}")
                leaked = [k for k, v in never.items() if v in r.text]
                if r.is_success and leaked:
                    wrong.append(f"{method} {url} shows A's {leaked}")
                if (method, path) == ("DELETE", "/api/skills/{name}/coeditors/me") and (
                    r.status_code == 204
                ):
                    r = await a.post(
                        f"/api/skills/{SHARED_SKILL}/coeditors", json={"email": "b@example.com"}
                    )
                    assert r.status_code == 201, r.text
                    ids["share_id"] = r.json()["coeditors"][0]["share_id"]
                await _shared_skill_intact(a, ids["share_id"], level)
        for method, path in _api_routes(app):
            if method == "GET" and "{" not in path and not path.startswith("/api/admin/"):
                r = await b.get(path)
                leaked = [k for k, v in never.items() if v in r.text]
                if leaked:
                    wrong.append(f"GET {path} shows A's {leaked}")
        assert not wrong, "\n".join(wrong)
    finally:
        await a.aclose()
        await b.aclose()


# --- a built chat agent shared for use (Level 10 plan 2c, Task 3) -------------------------------
# B, A's colleague, has A's built chat agent shared with them for use: its Try page is B's own
# test session (their container, key, token and cost), and B may copy it. Routes on it that answer
# B with something other than 404 or 403: (status, reason). A co-editor's own session answers
# these the same way. A stranger and a colleague without a share get 404 on every route on it.
# Before each test-session route B's own session is (re)started, so each answer is the route's.
_OWN = "B's own test session of it (plan 2c, Task 3)"
TRY_ALLOWED: dict[tuple[str, str], tuple[int, str]] = {
    ("POST", "/api/projects/{project_id}/preview"): (200, f"starting {_OWN}"),
    ("GET", "/api/projects/{project_id}/preview"): (200, _OWN),
    ("DELETE", "/api/projects/{project_id}/preview"): (200, f"ending {_OWN}"),
    ("POST", "/api/projects/{project_id}/preview/runs"): (200, f"a run in {_OWN}"),
    ("POST", "/api/projects/{project_id}/preview/conversations"): (201, f"a chat in {_OWN}"),
    ("DELETE", "/api/projects/{project_id}/preview/memory"): (204, f"clearing {_OWN}'s memory"),
    ("POST", "/api/agents/{project_id}/copy"): SHARED_USE_ALLOWED[
        ("POST", "/api/agents/{project_id}/copy")
    ],
}
# As on a shared AI employee (plan 2a), for a use share only: B's own always-allow rules (none of
# A's) and the owner's auto-approve limit, read-only, since approvals from B's session are B's.
TRY_USE_ALLOWED = TRY_ALLOWED | {
    k: SHARED_USE_ALLOWED[k]
    for k in (
        ("GET", "/api/agents/{agent_id}/permissions"),
        ("GET", "/api/agents/{agent_id}/auto-limit"),
    )
}
TRY_ROUTES = {
    k for k in ISOLATION_CASES if k[1].startswith("/api/projects/{project_id}/preview")
} | {("POST", "/api/agents/{project_id}/copy")}
TRY_BODIES: dict[tuple[str, str], dict] = {
    ("POST", "/api/projects/{project_id}/preview/runs"): {"json": {"input": "hi"}},
    ("POST", "/api/projects/{project_id}/preview/conversations/{conversation_id}/messages"): {
        "json": {"message": "hi"}
    },
}


async def _tried(a: httpx.AsyncClient) -> tuple[dict[str, str], dict[str, str]]:
    """A's built chat agent with A's own test session in use (a run and a chat), and another
    agent of A's. Returns A's ids by path parameter, and the values B's answers never carry."""
    from datetime import UTC, datetime

    from sqlalchemy import select
    from test_runtime_preview import _ready_project

    from zerolag.builder.models import PrdVersion
    from zerolag.connections.models import StandingPermission

    app = a._transport.app  # type: ignore[attr-defined]
    owner = (await a.get("/api/auth/me")).json()["id"]
    pid, _bid = await _ready_project(app, owner)
    async with app.state.sessionmaker() as s:  # an approved plan (a copy is made from it)
        plan = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
        plan.approved_at = datetime.now(UTC)
        rule = StandingPermission(owner_id=owner, agent_id=pid, app="gmail", action="SEND")
        s.add(rule)
        await s.commit()
        rule_id = rule.id
    assert (await a.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    r = await a.post(f"/api/projects/{pid}/preview/runs", json={"input": "A-private-input-7f3"})
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    r = await a.post(f"/api/projects/{pid}/preview/conversations", json={})
    assert r.status_code == 201, r.text
    conversation_id = r.json()["conversation_id"]
    other_agent, _ = await _create_project(a)
    ids = {
        "project_id": pid,
        "agent_id": pid,
        "employee_id": pid,
        "run_id": run_id,
        "task_id": run_id,
        "conversation_id": conversation_id,
    }
    never = {
        "A's test session key": app.state.preview_keys[(pid, owner)],
        "A's run": run_id,
        "A's chat": conversation_id,
        "A's run input": "A-private-input-7f3",
        "A's prompt": "A refund bot",
        "A's always-allow rule": rule_id,
        "other agent": other_agent,
    }
    return ids, never


async def _a_session_intact(a: httpx.AsyncClient, ids: dict[str, str], key: str) -> None:
    """A's own test session runs on, with its key, and still answers A's run."""
    app = a._transport.app  # type: ignore[attr-defined]
    pid = ids["project_id"]
    owner = (await a.get("/api/auth/me")).json()["id"]
    assert (await a.get(f"/api/projects/{pid}/preview")).json()["status"] == "running"
    assert app.state.preview_keys[(pid, owner)] == key
    r = await a.get(f"/api/projects/{pid}/preview/runs/{ids['run_id']}")
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("who", ["stranger", "colleague", "use", "editor"])
async def test_route_sweep_isolation_shared_chat_agent(
    app,
    kdb,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
    who,
):
    """Every parametrised route on A's built chat agent, with A's own test session in use:
    a stranger and a colleague without a share find nothing (404); someone it is shared with
    for use reaches only their own test session and a copy (TRY_USE_ALLOWED, everything else 404
    or 403); a co-editor's test session and copy answer the same. None of B's answers carries A's
    session key, A's runs or chats in it, A's prompt or A's other agents, and A's session runs
    on throughout."""
    from test_generate_build import settle
    from test_generate_runner import Upstream as AgentUpstream

    from zerolag.orgs import shares as org_shares

    AgentUpstream(upstream_mock)
    assert set(TRY_ALLOWED) <= TRY_ROUTES <= set(ISOLATION_CASES)
    a = await _user_client(app, "a@example.com")
    b = await _user_client(app, "b@example.com")
    wrong: list[str] = []
    try:
        if who != "stranger":
            await _join_org(a, b, "b@example.com")
        ids, never = await _tried(a)
        pid = ids["project_id"]
        key = never["A's test session key"]
        if who == "use":
            r = await a.put(f"/api/agents/{pid}/shares", json={"audience": "organisation"})
            assert r.status_code == 200, r.text
        elif who == "editor":
            r = await a.post(f"/api/agents/{pid}/coeditors", json={"email": "b@example.com"})
            assert r.status_code == 201, r.text
        on_agent = [
            (m, p)
            for m, p in ISOLATION_CASES
            if any(f"{{{k}}}" in p for k in ("project_id", "agent_id", "employee_id"))
        ]
        # a co-editor works on the agent (the co-editor sweep covers those routes): here only
        # their own test session and copy
        routes = sorted(TRY_ROUTES) if who == "editor" else on_agent
        for method, path in routes:
            values = {p[1:-1]: ids.get(p[1:-1], "x") for p in _PARAM.findall(path)}
            url = _fill(path, values)
            if (
                who in ("use", "editor")
                and (method, path) in TRY_ROUTES
                and ((method, path) != ("POST", "/api/projects/{project_id}/preview"))
            ):
                r = await b.post(f"/api/projects/{pid}/preview", json={})
                assert r.status_code == 200, r.text
            attempt = TRY_BODIES.get((method, path)) or _attempt(method, path)
            r = await b.request(method, url, **attempt)
            allowed = {"use": TRY_USE_ALLOWED, "editor": TRY_ALLOWED}.get(who, {})
            want = allowed.get((method, path))
            if want is None and who in ("stranger", "colleague") and r.status_code != 404:
                wrong.append(f"{method} {url} -> {r.status_code}, not 404")
            elif want is None and r.status_code not in (403, 404):
                wrong.append(f"{method} {url} -> {r.status_code}, not 403/404: {r.text[:200]}")
            elif want is not None and r.status_code != want[0]:
                wrong.append(f"{method} {url} -> {r.status_code}, not {want[0]}: {r.text[:200]}")
            leaked = [k for k, v in never.items() if v in r.text]
            if r.is_success and leaked:
                wrong.append(f"{method} {url} shows A's {leaked}")
            await _a_session_intact(a, ids, key)
        await settle()  # a copy's build ends here
        for method, path in _api_routes(app):
            if method == "GET" and "{" not in path and not path.startswith("/api/admin/"):
                r = await b.get(path)
                leaked = [k for k, v in never.items() if v in r.text]
                if leaked:
                    wrong.append(f"GET {path} shows A's {leaked}")
        assert not wrong, "\n".join(wrong)
        async with app.state.sessionmaker() as s:  # the share is as A left it
            rows = await org_shares.shares_of(s, "agent", pid, ("organisation", "person"))
            assert [(x.audience_kind, x.level) for x in rows] == {
                "use": [("organisation", "use")],
                "editor": [("person", "edit")],
            }.get(who, [])
    finally:
        await a.aclose()
        await b.aclose()


# --- shared memory facts and app connections (Level 10 plan 4, Task 6) -------------------------
# A shares a fact and a Gmail connection (at `act`, approved by C) with A's Sales department, B
# in it. B's AI employee sends with it (a card for C) and drafts with it (a card for B). Each of
# a stranger, a colleague outside Sales (W), B and the approver C tries every memory, connection
# and approval route on A's things: memory and connection routes are A's alone (404, also for
# B and C); a card answers its requester and its approver only, as SHARED_CARD_ALLOWED says.
# No answer to anyone but A carries A's secrets, provider id, config, unshared facts or other
# connection; the approver never sees what the action returned, or B's draft; A, who shared
# the connection but doesn't approve it, sees neither B's arguments nor the result.
SECRET_REF = "ref-secret-7f3"
SECRET_CONFIG = "cfg-secret-7f3"
SHARED_FACT = "Invoices go out on the first Monday 7f3."
PRIVATE_FACT = "A-private-fact-7f3"
SENSITIVE_FACT = "A-sensitive-fact-7f3"
SHARED_CONN = "Team Gmail 7f3"
PRIVATE_CONN = "A-private-conn-7f3"
SEND_ARGS = {"recipient_email": "b-args-7f3@x.test", "body": "B-body-7f3"}
DRAFT_ARGS = {"to": "b-draft-7f3@x.test"}
SEND_RESULT = "B-result-7f3"
SHARED_CARD_ALLOWED: dict[str, dict[tuple[str, str, str], int | None]] = {
    # (method, path, which card) -> status; None: not tried (it would answer the card)
    "member": {
        ("GET", "/api/approvals/{approval_id}", "send"): 200,  # B's own AI employee asked
        ("POST", "/api/approvals/{approval_id}/decision", "send"): 403,  # C answers it
        ("GET", "/api/approvals/{approval_id}", "draft"): 200,  # a draft asks B
        ("POST", "/api/approvals/{approval_id}/decision", "draft"): None,  # B's own to answer
    },
    "approver": {
        ("GET", "/api/approvals/{approval_id}", "send"): 200,  # the arguments, to decide
        ("POST", "/api/approvals/{approval_id}/decision", "send"): None,  # answered below
    },
}


async def _shared_fact_and_connection(app, a, people: dict) -> dict:
    """A's shared fact and connection, A's private ones, and B's two cards on it."""
    from sqlalchemy import select
    from test_shared_connections import CREATE_DRAFT, SEND, _agent, _connect, _run, _token

    from zerolag.connections import crypto
    from zerolag.connections.models import ApprovalItem
    from zerolag.memory import checks
    from zerolag.memory.models import Memory

    ids = {k: (await c.get("/api/auth/me")).json()["id"] for k, c in people.items()}
    owner = (await a.get("/api/auth/me")).json()["id"]
    r = await a.post("/api/organisation/departments", json={"name": "Sales"})
    assert r.status_code == 201, r.text
    sales = r.json()["id"]
    r = await a.put(
        f"/api/organisation/departments/{sales}/members", json={"user_ids": [ids["member"]]}
    )
    assert r.status_code == 200, r.text
    facts = {}
    async with app.state.sessionmaker() as s:
        for key, text, sensitive in (
            ("shared", SHARED_FACT, False),
            ("private", PRIVATE_FACT, False),
            ("sensitive", SENSITIVE_FACT, True),
        ):
            row = Memory(
                owner_id=owner,
                text=text,
                kind="fact",
                basis="stated",
                applies_to="always",
                source_kind="chat",
                status="active",
                sensitive=sensitive,
                text_hash=checks.text_hash(text),
            )
            s.add(row)
            await s.flush()
            facts[key] = row.id
        await s.commit()
    r = await a.put(
        f"/api/memory/{facts['shared']}/shares", json={"audience": {"department_id": sales}}
    )
    assert r.status_code == 200, r.text
    conn = await _connect(
        app,
        owner,
        "gmail",
        SHARED_CONN,
        provider_ref=SECRET_REF,
        config={"auth_header": SECRET_CONFIG},
        secret_ciphertext=crypto.encrypt("sk-secret-7f3", app.state.settings),
    )
    other = await _connect(app, owner, "slack", PRIVATE_CONN, provider_ref="ref-other-7f3")
    r = await a.put(
        f"/api/connections/{conn.id}/shares",
        json={
            "audience": {"department_id": sales},
            "level": "act",
            "approver_id": ids["approver"],
        },
    )
    assert r.status_code == 200, r.text
    agent = await _agent(app, ids["member"], {"gmail": None})
    plain = await _token(app, ids["member"], "employee", agent_id=agent)
    cards = {}
    for key, action, args in (("send", SEND, SEND_ARGS), ("draft", CREATE_DRAFT, DRAFT_ARGS)):
        out = await _run(app, plain, action, args)
        assert out["status"] == "approval_required", out
        cards[key] = out["approval_id"]
    async with app.state.sessionmaker() as s:
        items = {
            k: await s.scalar(select(ApprovalItem.id).where(ApprovalItem.approval_id == v))
            for k, v in cards.items()
        }
    return {
        "facts": facts,
        "connections": {"shared": conn.id, "private": other.id},
        "cards": cards,
        "items": items,
        "sales": sales,
    }


async def _shared_things_intact(a, setup: dict) -> None:
    """A's facts, connections and shares are as A left them."""
    facts = {m["id"]: m["text"] for m in (await a.get("/api/memory")).json()["memories"]}
    assert facts == {
        setup["facts"]["shared"]: SHARED_FACT,
        setup["facts"]["private"]: PRIVATE_FACT,
        setup["facts"]["sensitive"]: SENSITIVE_FACT,
    }
    held = (await a.get(f"/api/memory/{setup['facts']['shared']}/shares")).json()["shares"]
    assert [s["audience_id"] for s in held] == [setup["sales"]]
    listed = (await a.get("/api/connections")).json()["connections"]
    assert {c["id"] for c in listed} == set(setup["connections"].values())
    held = (await a.get(f"/api/connections/{setup['connections']['shared']}/shares")).json()
    assert [(s["audience_id"], s["level"]) for s in held["shares"]] == [(setup["sales"], "act")]


async def test_route_sweep_isolation_shared_memory_and_connections(app, kdb):
    from test_shared_connections import CREATE_DRAFT, FETCH, SEND

    from zerolag.connections.fake import FakeProvider
    from zerolag.connections.provider import ActionInfo, AppInfo

    fake = FakeProvider()
    fake.apps = [AppInfo("gmail", "Gmail"), AppInfo("slack", "Slack")]
    fake.actions["gmail"] = [
        ActionInfo(FETCH, "Fetch emails", {"type": "object"}),
        ActionInfo(SEND, "Send an email"),
        ActionInfo(CREATE_DRAFT, "Create a draft"),
    ]
    fake.results[("gmail", SEND)] = {"sent": SEND_RESULT}
    app.state.connection_providers = {"composio": fake}
    a = await _user_client(app, "a@example.com")
    emails = {
        "stranger": "s@example.com",
        "colleague": "w@example.com",  # in A's organisation, not in Sales
        "member": "b@example.com",  # in Sales: the fact and the connection are shared with B
        "approver": "c@example.com",  # in A's organisation, not in Sales; approves its actions
    }
    people = {who: await _user_client(app, email) for who, email in emails.items()}
    wrong: list[str] = []
    base_never = {
        "provider id": SECRET_REF,
        "config": SECRET_CONFIG,
        "secret": "sk-secret-7f3",
        "unshared fact": PRIVATE_FACT,
        "sensitive fact": SENSITIVE_FACT,
        "unshared connection": PRIVATE_CONN,
        "other provider id": "ref-other-7f3",
    }
    never = {
        "stranger": base_never
        | {
            "shared fact": SHARED_FACT,
            "shared connection": SHARED_CONN,
            "B's arguments": SEND_ARGS["body"],
            "B's draft": DRAFT_ARGS["to"],
        },
        "member": base_never,
        "approver": base_never
        | {"shared fact": SHARED_FACT, "B's draft": DRAFT_ARGS["to"], "the result": SEND_RESULT},
    }
    never["colleague"] = never["stranger"]
    # A shared it and is not its approver: neither B's arguments nor what came back
    owner_never = {
        "B's arguments": SEND_ARGS["body"],
        "B's draft": DRAFT_ARGS["to"],
        "the result": SEND_RESULT,
    }

    async def lists(who: str, c: httpx.AsyncClient, avoid: dict[str, str]) -> None:
        for method, path in _api_routes(app):
            if method == "GET" and "{" not in path and not path.startswith("/api/admin/"):
                r = await c.get(path)
                leaked = [k for k, v in avoid.items() if v in r.text]
                if leaked:
                    wrong.append(f"{who}: GET {path} shows {leaked}")

    try:
        for key in ("colleague", "member", "approver"):
            await _join_org(a, people[key], emails[key])
        setup = await _shared_fact_and_connection(app, a, people)
        routes = [
            k
            for k in ISOLATION_CASES
            if k[1].startswith(("/api/memory/{", "/api/connections/{", "/api/approvals/{"))
        ]
        assert ("PUT", "/api/connections/{connection_id}/shares") in routes
        assert ("PUT", "/api/memory/{memory_id}/shares") in routes
        assert all(k[:2] in routes for v in SHARED_CARD_ALLOWED.values() for k in v)
        for who, c in people.items():
            for method, path in routes:
                for which in ("shared", "private", "send", "draft"):
                    if "{approval_id}" in path and which in ("shared", "private"):
                        continue
                    if "{approval_id}" not in path and which in ("send", "draft"):
                        continue
                    values = {
                        "memory_id": setup["facts"].get(which, ""),
                        "connection_id": setup["connections"].get(which, ""),
                        "approval_id": setup["cards"].get(which, ""),
                        "item_id": setup["items"].get(which, ""),
                    }
                    want = SHARED_CARD_ALLOWED.get(who, {}).get((method, path, which), 404)
                    if want is None:
                        continue
                    url = _fill(path, values)
                    r = await c.request(method, url, **_attempt(method, path))
                    if r.status_code != want:
                        wrong.append(f"{who}: {method} {url} -> {r.status_code}, not {want}")
                    leaked = [k for k, v in never[who].items() if v in r.text]
                    if r.is_success and leaked:
                        wrong.append(f"{who}: {method} {url} shows {leaked}")
                    await _shared_things_intact(a, setup)
            await lists(who, c, never[who])
        await lists("owner", a, owner_never)
        # The approver answers B's send; it runs as A, and only B sees what it returned.
        card = setup["cards"]["send"]
        r = await people["approver"].post(f"/api/approvals/{card}/decision", json={"approve": True})
        assert r.status_code == 200, r.text
        assert [call[0] for call in fake.calls] == [(await a.get("/api/auth/me")).json()["id"]]
        assert SEND_RESULT in (await people["member"].get(f"/api/approvals/{card}")).text
        seen = (await people["approver"].get(f"/api/approvals/{card}")).json()
        assert seen["status"] != "pending" and SEND_RESULT not in str(seen)
        for who, c in people.items():
            await lists(who, c, never[who])
            r = await c.get(f"/api/approvals/{card}")
            if who in ("stranger", "colleague") and r.status_code != 404:
                wrong.append(f"{who}: GET the answered card -> {r.status_code}")
        await lists("owner", a, owner_never)
        await _shared_things_intact(a, setup)
        assert not wrong, "\n".join(wrong)
    finally:
        await a.aclose()
        for c in people.values():
            await c.aclose()
