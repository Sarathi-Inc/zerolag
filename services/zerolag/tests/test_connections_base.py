import pytest
from cryptography.fernet import Fernet

from zerolag.connections import crypto
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import Connection
from zerolag.connections.provider import ActionInfo, AppInfo, ConnectionProvider


def test_crypto_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZEROLAG_SECRET_KEY", Fernet.generate_key().decode())
    token = crypto.encrypt("s3cret")
    assert token != "s3cret"
    assert crypto.decrypt(token) == "s3cret"


def test_crypto_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZEROLAG_SECRET_KEY", "")
    with pytest.raises(
        crypto.ConnectionsError, match="Custom connections need ZEROLAG_SECRET_KEY set."
    ):
        crypto.encrypt("x")


async def test_fake_provider_satisfies_protocol() -> None:
    fake = FakeProvider()
    provider: ConnectionProvider = fake
    fake.apps.append(AppInfo(slug="gmail", name="Gmail"))
    fake.actions["gmail"] = [ActionInfo(name="GMAIL_FETCH", description="d")]
    fake.results[("gmail", "GMAIL_FETCH")] = {"messages": []}
    conn = Connection(id="con_1", owner_id="u", provider="composio", app="gmail", status="active")
    assert [a.slug for a in await provider.list_apps("u", "gma", 5)] == ["gmail"]
    assert (await provider.list_actions("u", "gmail"))[0].name == "GMAIL_FETCH"
    assert (await provider.connect("u", "gmail", "https://x")).redirect_url
    assert await provider.refresh_status("u", conn) == "active"
    assert await provider.execute("u", conn, "GMAIL_FETCH", {}) == {"messages": []}
    await provider.disconnect("u", conn)
    assert fake.disconnected == ["con_1"]
