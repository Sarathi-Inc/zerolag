import os

import anthropic
import httpx
import httpx2
import pytest
from sqlalchemy import select

from zerolag.app import create_app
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
                base_url="http://test/proxy/anthropic",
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
                base_url="http://test/proxy/anthropic",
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
