import asyncio
import contextlib
import os
from decimal import Decimal

import anthropic
import httpx
import httpx2
import pytest
from sqlalchemy import func, select

from zerolag.app import create_app
from zerolag.builder.capabilities import capabilities
from zerolag.builder.prd import PrdView
from zerolag.config import Settings
from zerolag.proxy.metering import UsageEvent

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("ZEROLAG_LIVE") != "1", reason="set ZEROLAG_LIVE=1"),
]


async def test_live_haiku_roundtrip(settings):
    # the real key comes from the repo .env, read only here; the database is the test one
    real = Settings(database_url=settings.database_url)
    assert real.anthropic_api_key.get_secret_value()
    app = create_app(real, upstream=None)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            r = await c.post(
                "/api/auth/signup", json={"email": "live@example.com", "password": "correct horse"}
            )
            assert r.status_code == 201
            token = (await c.post("/api/model-tokens", json={"name": "live"})).json()["token"]
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as http:
            sdk = anthropic.AsyncAnthropic(
                base_url="http://test/gateway",
                api_key=token,
                http_client=http,
                max_retries=0,
            )
            msg = await sdk.messages.create(
                model="claude-haiku-5-5",
                max_tokens=16,
                messages=[{"role": "user", "content": "Say ok"}],
            )
        assert msg.content and msg.content[0].text
        async with app.state.sessionmaker() as s:
            events = list((await s.scalars(select(UsageEvent))).all())
        assert len(events) == 1
        assert events[0].output_tokens > 0
        assert events[0].cost_usd > 0
    finally:
        await app.state.engine.dispose()
        await app.state.upstream.aclose()


async def test_live_openai_roundtrip(settings):
    # real provider keys come from the repo .env, read only here; the database is the test one
    real = Settings(database_url=settings.database_url)
    app = create_app(real, upstream=None)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            r = await c.post(
                "/api/auth/signup",
                json={"email": "live-openai@example.com", "password": "correct horse"},
            )
            assert r.status_code == 201
            token = (await c.post("/api/model-tokens", json={"name": "live"})).json()["token"]
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as http:
            sdk = anthropic.AsyncAnthropic(
                base_url="http://test/gateway",
                api_key=token,
                http_client=http,
                max_retries=0,
            )
            msg = await sdk.messages.create(
                model="openai/gpt-6-luna",
                max_tokens=16,
                messages=[{"role": "user", "content": "Say ok"}],
            )
            assert msg.content and msg.content[0].text
            async with app.state.sessionmaker() as s:
                events = list((await s.scalars(select(UsageEvent))).all())
            assert len(events) == 1
            assert events[0].output_tokens > 0
            assert events[0].cost_usd > 0
            assert events[0].estimated is False

            async with sdk.messages.stream(
                model="openai/gpt-6-luna",
                max_tokens=16,
                messages=[{"role": "user", "content": "Say ok"}],
            ) as stream:
                final = await stream.get_final_message()
            assert final.content and final.content[0].text
        async with app.state.sessionmaker() as s:
            events = list((await s.scalars(select(UsageEvent))).all())
        assert len(events) == 2
    finally:
        await app.state.engine.dispose()
        await app.state.upstream.aclose()


async def _builder_app_and_client(settings, email):
    real = Settings(database_url=settings.database_url)
    app = create_app(real, upstream=None)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    await client.__aenter__()
    r = await client.post("/api/auth/signup", json={"email": email, "password": "correct horse"})
    assert r.status_code == 201
    return app, client


async def _spend(app) -> Decimal:
    async with app.state.sessionmaker() as s:
        total = await s.scalar(select(func.coalesce(func.sum(UsageEvent.cost_usd), 0)))
    return Decimal(total)


def _last_assistant_text(project: dict) -> str:
    """All assistant text after the person's last message: the reply may be split across
    several messages (an explanation, then the list of what Zerolag can build)."""
    parts: list[str] = []
    for m in reversed(project["messages"]):
        if m["role"] == "user":
            break
        parts.append(m.get("text") or (m.get("question") or {}).get("text") or "")
    return " ".join(reversed(parts))


async def test_live_builder_in_scope(settings):
    app, client = await _builder_app_and_client(settings, "live-builder-in@example.com")
    try:
        async with contextlib.aclosing(client):
            project = (
                await client.post(
                    "/api/projects",
                    json={
                        "prompt": "Build an agent that answers questions about our refund "
                        "policy: 30 days, unused items, receipt needed."
                    },
                )
            ).json()
            turns = 1
            while project["status"] != "prd" and turns < 4:
                question = next(
                    (
                        m["question"]
                        for m in reversed(project["messages"])
                        if m.get("question") and "answer" not in m["question"]
                    ),
                    None,
                )
                assert question is not None, f"no question and no PRD: {project['messages'][-1]}"
                r = await client.post(
                    f"/api/projects/{project['id']}/messages",
                    json={"text": question["options"][0]["label"]},
                )
                assert r.status_code == 200
                project = r.json()
                turns += 1
        assert project["status"] == "prd", f"no PRD after {turns} turns"
        prd = PrdView.model_validate(project["prd"])
        assert prd.template == "chat"
        assert len(prd.examples) >= 3
        spend = await _spend(app)
        assert Decimal(0) < spend < Decimal("0.10"), spend
    finally:
        await app.state.engine.dispose()
        await app.state.upstream.aclose()


async def test_live_builder_out_of_scope(settings):
    app, client = await _builder_app_and_client(settings, "live-builder-out@example.com")
    try:
        async with contextlib.aclosing(client):
            project = (
                await client.post(
                    "/api/projects",
                    json={
                        "prompt": "Build an agent that reads my Gmail every morning and "
                        "replies to customers."
                    },
                )
            ).json()
        assert project["prd"] is None
        last = _last_assistant_text(project)
        assert last.startswith("I can't build that yet."), last
        c = capabilities(app.state.catalog, app.state.provider_keys)
        for line in (c.can_build, c.checked, c.use, c.history):
            assert f"- {line}" in last, last
        assert f"- Models: {', '.join(c.models)}" in last, last
        assert "App integrations (Gmail, Slack…), schedules and approvals (Level 5)" in last, last
        assert last.rstrip().endswith("?"), last
    finally:
        await app.state.engine.dispose()
        await app.state.upstream.aclose()


async def test_live_build_refund_agent(settings):
    """Refund prompt -> plan -> approve -> real build; costs a few cents (cap: $0.25)."""
    app, client = await _builder_app_and_client(settings, "live-build@example.com")
    try:
        async with contextlib.aclosing(client):
            project = (
                await client.post(
                    "/api/projects",
                    json={
                        "prompt": "Build an agent that answers questions about our refund "
                        "policy: 30 days, unused items, receipt needed."
                    },
                )
            ).json()
            turns = 1
            while project["status"] != "prd" and turns < 4:
                question = next(
                    (
                        m["question"]
                        for m in reversed(project["messages"])
                        if m.get("question") and "answer" not in m["question"]
                    ),
                    None,
                )
                assert question is not None, f"no question and no PRD: {project['messages'][-1]}"
                r = await client.post(
                    f"/api/projects/{project['id']}/messages",
                    json={"text": question["options"][0]["label"]},
                )
                assert r.status_code == 200
                project = r.json()
                turns += 1
            assert project["status"] == "prd", f"no PRD after {turns} turns"

            r = await client.post(f"/api/projects/{project['id']}/approve", json={})
            assert r.status_code == 200, r.text

            # The build is a background task on this app's event loop: keep the loop alive.
            build: dict = {}
            for _ in range(90):  # up to 180 s
                await asyncio.sleep(2)
                r = await client.get(f"/api/projects/{project['id']}/build")
                assert r.status_code == 200, r.text
                build = r.json()
                if build["status"] != "building":
                    break
            assert build["status"] == "ready", build
            assert build["cases"], build
            assert all(c["passed"] for c in build["cases"]), build["cases"]
            spend = await _spend(app)
            assert Decimal(0) < spend < Decimal("0.25"), spend
    finally:
        await app.state.engine.dispose()
        await app.state.upstream.aclose()
