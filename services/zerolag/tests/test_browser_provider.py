import json

import httpx
import pytest
from sqlalchemy import select, text

from zerolag.browser.browserbase import (
    MSG_BUSY,
    MSG_DOWN,
    MSG_KEY,
    BrowserbaseProvider,
    browserbase_configured,
)
from zerolag.browser.fake import FakeBrowserProvider
from zerolag.browser.models import BrowserProfile
from zerolag.browser.provider import BrowserError
from zerolag.config import Settings
from zerolag.connections.crypto import decrypt, encrypt

KEY = "bb_secret_key_123"
BASE = "https://bb.test/v1"


def make(handler):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return BrowserbaseProvider(KEY, "proj_1", BASE, http)


async def test_session_create_close_and_context_calls():
    seen = []

    def h(req):
        assert req.headers["X-BB-API-Key"] == KEY
        body = json.loads(req.content) if req.content else None
        seen.append((req.method, req.url.path, body))
        p = req.url.path
        if p == "/v1/sessions" and req.method == "POST":
            return httpx.Response(200, json={"id": "s1", "connectUrl": "wss://cdp.test/s1"})
        if p == "/v1/sessions/s1/debug":
            return httpx.Response(200, json={"debuggerFullscreenUrl": "https://live.test/s1"})
        if p == "/v1/sessions/s1" and req.method == "POST":
            return httpx.Response(200, json={})
        if p == "/v1/contexts" and req.method == "POST":
            return httpx.Response(200, json={"id": "ctx_1"})
        if p == "/v1/contexts/ctx_1" and req.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(500)

    bb = make(h)
    s = await bb.create_session("u1", context_id="ctx_1", keep_alive_s=120)
    assert (s.id, s.cdp_url, s.live_view_url) == ("s1", "wss://cdp.test/s1", "https://live.test/s1")
    create = seen[0][2]
    assert create["projectId"] == "proj_1" and create["timeout"] == 120
    assert create["browserSettings"] == {"context": {"id": "ctx_1", "persist": True}}
    await bb.close("s1")
    assert seen[-1] == (
        "POST",
        "/v1/sessions/s1",
        {"projectId": "proj_1", "status": "REQUEST_RELEASE"},
    )
    assert await bb.create_context("u1") == "ctx_1"
    await bb.delete_context("ctx_1")
    assert seen[-1][:2] == ("DELETE", "/v1/contexts/ctx_1")


async def test_session_without_profile_has_no_context_and_survives_missing_live_view():
    bodies = []

    def h(req):
        if req.url.path == "/v1/sessions":
            bodies.append(json.loads(req.content))
            return httpx.Response(200, json={"id": "s1", "connectUrl": "wss://x"})
        return httpx.Response(500)

    s = await make(h).create_session("u1", context_id=None, keep_alive_s=30)
    assert "browserSettings" not in bodies[0]
    assert s.live_view_url is None


async def test_session_minutes():
    def h(req):
        return httpx.Response(
            200, json={"startedAt": "2026-12-04T10:00:00Z", "endedAt": "2026-12-04T10:03:30Z"}
        )

    assert await make(h).session_minutes("s1") == pytest.approx(3.5)


@pytest.mark.parametrize(
    ("status", "sentence"),
    [(401, MSG_KEY), (429, MSG_BUSY), (500, MSG_DOWN), (503, MSG_DOWN)],
)
async def test_errors_are_plain_sentences(status, sentence):
    bb = make(lambda req: httpx.Response(status, text=f"{KEY} https://bb.test"))
    with pytest.raises(BrowserError) as e:
        await bb.create_context("u1")
    assert str(e.value) == sentence
    assert KEY not in str(e.value) and "bb.test" not in str(e.value)


async def test_network_error_is_plain():
    def h(req):
        raise httpx.ConnectError("boom https://bb.test " + KEY)

    with pytest.raises(BrowserError) as e:
        await make(h).create_context("u1")
    assert str(e.value) == MSG_DOWN and e.value.__cause__ is None


async def test_close_tolerates_gone_session():
    await make(lambda req: httpx.Response(404)).close("s1")


def test_configured_needs_key_and_project():
    assert not browserbase_configured(
        Settings(_env_file=None, browserbase_api_key="", browserbase_project_id="p")
    )
    assert browserbase_configured(
        Settings(_env_file=None, browserbase_api_key="k", browserbase_project_id="p")
    )


async def test_fake_provider_tracks_calls():
    f = FakeBrowserProvider()
    s = await f.create_session("u1", context_id="c", keep_alive_s=10)
    await f.close(s.id)
    assert f.closed == [s.id] and f.created_with == ["c"]


async def test_profile_context_id_encrypted_at_rest(_engine):
    from cryptography.fernet import Fernet
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from zerolag.accounts.models import User

    secret = "ctx_plain_value_42"
    cfg = Settings(_env_file=None, zerolag_secret_key=Fernet.generate_key().decode())
    async with async_sessionmaker(_engine, expire_on_commit=False)() as db:
        u = User(email="b@b.c", password_hash="x")
        db.add(u)
        await db.flush()
        db.add(BrowserProfile(owner_id=u.id, name="work", context_ciphertext=encrypt(secret, cfg)))
        await db.flush()
        raw = (await db.execute(text("SELECT context_ciphertext FROM browser_profiles"))).scalar()
        assert secret not in raw
        row = (await db.execute(select(BrowserProfile))).scalar_one()
        assert decrypt(row.context_ciphertext, cfg) == secret
        await db.rollback()
