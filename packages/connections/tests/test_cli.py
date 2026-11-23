"""`agent-connections oauth-app` (#216): the client secret is asked for, never a flag."""

import asyncio

import pytest

from agent_connections import InMemorySecretStore, SecretOAuthApps, cli


@pytest.fixture
def store(monkeypatch):
    store = InMemorySecretStore()
    monkeypatch.setattr(cli, "OpenBaoKV", lambda addr, token: store)
    monkeypatch.setenv("OPENBAO_TOKEN", "t")
    return store


def test_it_stores_the_client_with_the_secret_it_asks_for(store, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: asked.append(prompt) or "s3cret")
    assert cli.main(["oauth-app", "gmail", "--client-id", "id-1"]) == 0
    app = asyncio.run(SecretOAuthApps(store).get("gmail"))
    assert (app.client_id, app.client_secret) == ("id-1", "s3cret")
    assert asked == ["gmail client secret: "]
    assert "s3cret" not in capsys.readouterr().out


def test_a_public_client_has_no_secret_and_an_empty_one_is_refused(store, monkeypatch):
    assert cli.main(["oauth-app", "slack", "--client-id", "id-2", "--public"]) == 0
    assert asyncio.run(SecretOAuthApps(store).get("slack")).client_secret is None
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "")
    assert cli.main(["oauth-app", "github", "--client-id", "id-3"]) == 2


def test_it_needs_a_token(monkeypatch):
    monkeypatch.delenv("OPENBAO_TOKEN", raising=False)
    assert cli.main(["oauth-app", "gmail", "--client-id", "x", "--public"]) == 2
    with pytest.raises(SystemExit):
        cli.main(["oauth-app", "gmail", "--client-secret", "no"])  # there's no such flag
