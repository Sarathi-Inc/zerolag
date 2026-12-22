"""Native agents deployed for the router tests: a project with a ready chat build, its
`AgentRuntime` pointing at the native deployed scope, and the agent's key and model token
sealed as a deploy keeps them. The model is either Zerolag's own gateway (answered by the
upstream mock) or a fake model the test scripts (`fake_model`)."""

import copy
import secrets
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import httpx2
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from pydantic import SecretStr

from agents.fakes import MODEL_URL, PRD, PROMPT, TOOLS_URL, FakeGateway, FakeModel
from zerolag.accounts.models import User
from zerolag.agents import router as native_router
from zerolag.agents.scope import AgentScope
from zerolag.assistant.runtime import seal
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.config import Settings
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.templates import render
from zerolag.proxy.tokens import hash_token, issue_token
from zerolag.runtime.models import AgentRuntime


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest_asyncio.fixture(autouse=True)
async def _close_native(app) -> AsyncIterator[None]:
    """Every native agent app a test opened is closed with it (the API's shutdown does it)."""
    yield
    await native_router.shutdown(app)


@dataclass
class Deployed:
    owner_id: str
    project_id: str
    runtime_id: str
    build_id: str
    slug: str
    key: str
    token: str

    @property
    def name(self) -> str:
        return AgentScope(self.project_id, "deployed").name()

    @property
    def runs(self) -> str:
        return f"/agents/{self.slug}/v1/runs"

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}


async def new_owner(app, email: str | None = None) -> str:
    async with app.state.sessionmaker() as s:
        user = User(email=email or f"{uuid.uuid4().hex[:10]}@x.io", password_hash="x")
        s.add(user)
        await s.commit()
        return user.id


async def add_build(app, project_id: str, owner_id: str, prompt: str = PROMPT, **prd: Any) -> str:
    data = copy.deepcopy(PRD)
    data.update(prd)
    files = render(PrdView.model_validate(data), {"prompt.md": prompt})
    async with app.state.sessionmaker() as s:
        b = Build(project_id=project_id, owner_id=owner_id, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
        await s.commit()
        return b.id


async def deploy_native(
    app, owner_id: str | None = None, prompt: str = PROMPT, **prd: Any
) -> Deployed:
    """A chat agent deployed natively: running, its key and a real `agent` model token sealed."""
    owner_id = owner_id or await new_owner(app)
    data = PrdView.model_validate(copy.deepcopy(PRD)).model_dump(by_alias=True, mode="json")
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner_id, title="Refund helper", prompt="A refund bot", status="ready")
        s.add(p)
        await s.flush()
        s.add(PrdVersion(project_id=p.id, owner_id=owner_id, version=1, data=data))
        await s.commit()
        pid = p.id
    build_id = await add_build(app, pid, owner_id, prompt, **prd)
    key = f"zla_{secrets.token_urlsafe(24)}"
    slug = f"agent-{uuid.uuid4().hex[:8]}"
    settings = app.state.settings
    async with app.state.sessionmaker() as s:
        rt = AgentRuntime(project_id=pid, owner_id=owner_id, slug=slug)
        s.add(rt)
        await s.flush()
        token, row = await issue_token(s, owner_id, "agent", "Deployed agent", agent_id=rt.id)
        rt.deployed_build_id = build_id
        rt.deployed_container = AgentScope(pid, "deployed").name()
        rt.deployed_status = "running"
        rt.agent_key_hash = hash_token(key)
        rt.agent_key_sealed = seal(key, settings)
        rt.agent_token_sealed = seal(token, settings)
        rt.agent_token_id = row.id
        rt.deployed_at = datetime.now(UTC)
        await s.commit()
        return Deployed(owner_id, pid, rt.id, build_id, slug, key, token)


def public_client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def use_fake_model(app, fake: FakeModel) -> None:
    """Native agents made from now on call `fake` instead of Zerolag's gateway."""
    app.state.native_model_http = httpx2.AsyncClient(
        transport=httpx2.MockTransport(fake.handler), base_url=MODEL_URL
    )
    app.state.native_tools_http = httpx2.AsyncClient(
        transport=httpx2.MockTransport(FakeGateway().handler), base_url=TOOLS_URL
    )
