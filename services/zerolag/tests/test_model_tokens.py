import httpx
from sqlalchemy import select

from zerolag.accounts.models import User
from zerolag.proxy import tokens
from zerolag.proxy.tokens import ModelToken

PW = "correct-horse-battery"


async def _signed_up_client(app, email):
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c


async def test_create_list_revoke_token(app):
    a = await _signed_up_client(app, "a@example.com")
    b = await _signed_up_client(app, "b@example.com")
    try:
        r = await a.post("/api/model-tokens", json={"name": "laptop"})
        assert r.status_code == 201
        body = r.json()
        plaintext = body["token"]
        assert plaintext.startswith("zlm_")
        assert body["prefix"] == plaintext[:12]
        assert body["name"] == "laptop"

        listed = (await a.get("/api/model-tokens")).json()
        assert len(listed) == 1
        assert "token" not in listed[0] and "token_hash" not in listed[0]
        assert listed[0]["purpose"] == "dev"
        assert listed[0]["revoked_at"] is None

        async with app.state.sessionmaker() as s:
            assert (await tokens.authenticate(s, plaintext)) is not None
            await s.commit()
            row = await s.scalar(select(ModelToken))
            assert row.last_used_at is not None

        assert (await b.get("/api/model-tokens")).json() == []

        assert (await a.delete(f"/api/model-tokens/{body['id']}")).status_code == 204
        listed = (await a.get("/api/model-tokens")).json()
        assert listed[0]["revoked_at"] is not None
        async with app.state.sessionmaker() as s:
            assert (await tokens.authenticate(s, plaintext)) is None
    finally:
        await a.aclose()
        await b.aclose()


async def test_authenticate_ignores_foreign_prefix(app):
    async with app.state.sessionmaker() as s:
        assert (await tokens.authenticate(s, "sk-ant-whatever")) is None
        assert (await tokens.authenticate(s, "zlm_unknown")) is None


async def test_token_routes_auth_before_content_type(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        assert (await c.post("/api/model-tokens")).status_code == 401


async def test_builder_tokens_expire_after_their_lifetime(app):
    from datetime import UTC, datetime, timedelta

    from zerolag.accounts.models import User

    async with app.state.sessionmaker() as s:
        user = User(email="a@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        fresh, _ = await tokens.issue_token(s, user.id, "builder", "b")
        old, old_row = await tokens.issue_token(s, user.id, "builder", "b")
        dev, dev_row = await tokens.issue_token(s, user.id, "dev", "d")
        long_ago = datetime.now(UTC) - tokens.BUILDER_TOKEN_TTL - timedelta(seconds=1)
        old_row.created_at = long_ago
        dev_row.created_at = long_ago
        await s.commit()
        assert tokens.BUILDER_TOKEN_TTL == timedelta(minutes=15)
        assert (await tokens.authenticate(s, fresh)) is not None
        assert (await tokens.authenticate(s, old)) is None
        assert (await tokens.authenticate(s, dev)) is not None  # people's own tokens don't expire


async def test_preview_tokens_expire_like_builder_tokens(app):
    """A preview token lives for one case run; the gateway refuses it after the same
    lifetime as a builder token, so a leaked or never-revoked one can't be used for long."""
    from datetime import UTC, datetime, timedelta

    from zerolag.accounts.models import User

    async with app.state.sessionmaker() as s:
        user = User(email="p@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        fresh, _ = await tokens.issue_token(s, user.id, "preview", "p")
        old, old_row = await tokens.issue_token(s, user.id, "preview", "p")
        old_row.created_at = datetime.now(UTC) - tokens.PREVIEW_TOKEN_TTL - timedelta(seconds=1)
        await s.commit()
        assert tokens.PREVIEW_TOKEN_TTL == tokens.BUILDER_TOKEN_TTL
        assert (await tokens.authenticate(s, fresh)) is not None
        assert (await tokens.authenticate(s, old)) is None


async def test_token_name_length_limits(app):
    a = await _signed_up_client(app, "len@example.com")
    try:
        assert (await a.post("/api/model-tokens", json={"name": ""})).status_code == 422
        assert (await a.post("/api/model-tokens", json={"name": "x" * 61})).status_code == 422
        assert (await a.post("/api/model-tokens", json={"name": "x" * 60})).status_code == 201
        assert (await a.post("/api/model-tokens", json={"name": "y"})).status_code == 201
    finally:
        await a.aclose()


async def test_at_most_ten_active_dev_tokens(app):
    a = await _signed_up_client(app, "ten@example.com")
    b = await _signed_up_client(app, "other@example.com")
    try:
        ids = []
        for i in range(10):
            r = await a.post("/api/model-tokens", json={"name": f"t{i}"})
            assert r.status_code == 201
            ids.append(r.json()["id"])
        r = await a.post("/api/model-tokens", json={"name": "eleventh"})
        assert r.status_code == 409
        assert r.json()["detail"] == "You have 10 tokens — revoke one first."
        # Another user's tokens don't count against this one, nor the reverse.
        assert (await b.post("/api/model-tokens", json={"name": "mine"})).status_code == 201
        # A revoked token frees a slot.
        assert (await a.delete(f"/api/model-tokens/{ids[0]}")).status_code == 204
        assert (await a.post("/api/model-tokens", json={"name": "again"})).status_code == 201
        assert (await a.post("/api/model-tokens", json={"name": "over"})).status_code == 409
    finally:
        await a.aclose()
        await b.aclose()


async def test_issue_token_rejects_bad_tool_caps(app):
    import pytest

    from zerolag.proxy.tokens import issue_token

    async with app.state.sessionmaker() as s:
        user = User(email="v@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        for bad in (0, -1, 1001, True, 1.5):
            with pytest.raises(ValueError, match="whole number from 1 to 1000"):
                await issue_token(s, user.id, "dev", "t", max_tool_calls=bad)
        for ok in (None, 1, 1000):
            await issue_token(s, user.id, "dev", "t", max_tool_calls=ok)


async def test_own_end_never_stretches_a_capped_purpose_past_six_hours(app):
    """A preview token with its own end (a saved test run's) may outlive the 15-minute
    default, but never more than six hours from when it was made, whatever end it carries."""
    from datetime import UTC, datetime, timedelta

    from zerolag.accounts.models import User

    now = datetime.now(UTC)
    async with app.state.sessionmaker() as s:
        user = User(email="cap@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        long_run, _ = await tokens.issue_token(
            s, user.id, "preview", "p", expires_at=now + timedelta(hours=2)
        )
        runaway, row = await tokens.issue_token(
            s, user.id, "preview", "p", expires_at=now + timedelta(days=30)
        )
        row.created_at = now - tokens.MAX_OWN_LIFETIME - timedelta(seconds=1)
        old_dev, dev_row = await tokens.issue_token(
            s, user.id, "dev", "d", expires_at=now + timedelta(days=30)
        )
        dev_row.created_at = now - timedelta(days=7)
        await s.commit()
        assert (await tokens.authenticate(s, long_run)) is not None
        assert (await tokens.authenticate(s, runaway)) is None
        # a purpose without a default lifetime keeps its own end, as before
        assert (await tokens.authenticate(s, old_dev)) is not None
