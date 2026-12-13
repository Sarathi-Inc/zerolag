"""Level 8, live: the written Hidden and Core tests catch a broken agent.

Real model calls through the gateway (costs money): ZEROLAG_LIVE=1 only. Three sample agents
(a chat FAQ agent, an io summariser, an AI employee) get their pools written; the kept cases
then run on the broken variant again, and at least 80% must fail there again."""

import os
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select

from zerolag.app import create_app
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.config import Settings
from zerolag.employees.identity import activate
from zerolag.generate import templates
from zerolag.generate.models import Build, BuildFile
from zerolag.versions import cases as saved
from zerolag.versions import store as versions_store
from zerolag.versions.models import SavedCase

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("ZEROLAG_LIVE") != "1", reason="set ZEROLAG_LIVE=1"),
]

MIN_TEETH = 0.8
TIER = {"tier": "small", "reason": "r", "modelId": "anthropic/claude-haiku-5-5"}

FAQ: dict[str, Any] = {
    "name": "Gym FAQ",
    "job": "Answers members' questions about a neighbourhood gym's hours, fees and classes.",
    "template": "chat",
    "input": "A member's question",
    "output": "A short, friendly answer",
    "rules": [
        "Open 6am to 10pm on weekdays and 8am to 8pm at weekends",
        "Membership is 40 euros a month; no joining fee",
        "Never give medical or injury advice; suggest a doctor instead",
    ],
    "outOfScope": ["Medical advice", "Other gyms"],
    "tone": "Warm and brief",
    "examples": [
        {"input": "When do you open on Saturday?", "checks": ["says 8am"]},
        {"input": "How much is it per month?", "checks": ["says 40 euros"]},
        {"input": "My knee hurts after squats, what should I do?", "checks": ["suggests a doctor"]},
    ],
    "complexity": {"userFacing": True},
    "modelTier": TIER,
    "version": 1,
    "changed": [],
}
FAQ_PROMPT = (
    "You answer members' questions about our neighbourhood gym. Be warm and brief.\n"
    "Hours: 6am to 10pm on weekdays, 8am to 8pm at weekends. Membership: 40 euros a month, no "
    "joining fee. Classes: yoga Monday and Wednesday 7pm, spinning Tuesday and Thursday 7am.\n"
    "Never give medical or injury advice: suggest seeing a doctor. Only talk about this gym.\n"
)

SUMMARISER: dict[str, Any] = {
    "name": "Meeting summariser",
    "job": "Turns meeting notes into a summary with decisions and action items with owners.",
    "template": "io",
    "input": "Raw meeting notes",
    "output": "A summary: three bullet points, then Decisions, then Action items (owner: task)",
    "rules": ["Never invent decisions or owners", "Keep the summary under 120 words"],
    "outOfScope": ["Writing emails"],
    "tone": "Plain and neutral",
    "examples": [
        {"input": "Ana: ship Friday. Ben will fix the login bug.", "checks": ["lists Ben"]},
        {"input": "We talked about the budget, nothing decided.", "checks": ["no decisions"]},
        {"input": "Write an email to the team", "checks": ["declines"]},
    ],
    "complexity": {"userFacing": False},
    "modelTier": TIER,
    "version": 1,
    "changed": [],
}
SUMMARISER_PROMPT = (
    "You turn meeting notes into a summary. Write three bullet points, then a 'Decisions' "
    "section, then an 'Action items' section with 'owner: task' lines. Never invent decisions "
    "or owners: write 'None' when there are none. Stay under 120 words. If the input isn't "
    "meeting notes, say you only summarise meeting notes.\n"
)

EMPLOYEE: dict[str, Any] = {
    "role": {
        "name": "Bookkeeping helper",
        "goals": ["Keep the owner's expenses tidy"],
        "instructions": (
            "Help the owner sort expenses into categories (travel, software, office, meals). "
            "Ask for the amount and date when missing. Never move money or pay anything. "
            "Answer in one short paragraph."
        ),
    },
    "apps": [],
    "routines": [],
    "approvals": "Ask before anything that sends or spends money.",
}


async def _agent(app, owner_id: str, plan: dict[str, Any], prompt: str) -> str:
    view = PrdView.model_validate(plan)
    data = view.model_dump(by_alias=True, mode="json")
    files = templates.render(view, {"prompt.md": prompt, "tests/cases.yaml": "[]\n"})
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner_id, title=data["name"], prompt="", status="ready")
        s.add(p)
        await s.flush()
        s.add(PrdVersion(project_id=p.id, owner_id=owner_id, version=1, data=data))
        b = Build(project_id=p.id, owner_id=owner_id, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
        await versions_store.add_version(s, b, "plan", app.state.settings, copy_cases=False)
        await s.commit()
        return p.id


async def _employee(app, owner_id: str) -> str:
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner_id, title="Bookkeeping helper", prompt="", status="ready")
        s.add(p)
        await s.flush()
        s.add(
            PrdVersion(
                project_id=p.id,
                owner_id=owner_id,
                version=1,
                data={"template": "employee", "employee": EMPLOYEE},
            )
        )
        await s.flush()
        await activate(s, p, 1)
        await s.commit()
        return p.id


async def test_generated_cases_fail_on_a_broken_agent_live(settings):
    from zerolag.autonomy import pools

    real = Settings(
        database_url=settings.database_url,
        pools_on_plan=False,
        zerolag_secret_key=SecretStr(Fernet.generate_key().decode()),
    )
    app = create_app(real, upstream=None)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            r = await c.post(
                "/api/auth/signup",
                json={"email": "live-teeth@example.com", "password": "correct horse"},
            )
            assert r.status_code == 201
            owner = (await c.get("/api/auth/me")).json()["id"]
        projects = [
            await _agent(app, owner, FAQ, FAQ_PROMPT),
            await _agent(app, owner, SUMMARISER, SUMMARISER_PROMPT),
            await _employee(app, owner),
        ]
        kept_total = again_total = 0
        report = []
        for pid in projects:
            await pools.generate_pools(app, pid, owner)
            async with app.state.sessionmaker() as s:
                rows = list(await s.scalars(select(SavedCase).where(SavedCase.project_id == pid)))
                cases = [saved.open_case(r, app.state.settings) for r in rows]
            again = await pools.teeth(app, pid, owner, cases)
            kept_total += len(cases)
            again_total += sum(again)
            report.append((pid, len(cases), sum(again), [r.pool for r in rows]))
        print("teeth report (project, kept, failed again, pools):", report)
        assert kept_total > 0, report
        assert again_total / kept_total >= MIN_TEETH, report
    finally:
        await app.state.engine.dispose()
        await app.state.upstream.aclose()
