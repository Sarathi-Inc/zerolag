"""`agent-connections oauth-app` (#216): the client secret is asked for, never a flag."""

import asyncio
from pathlib import Path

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


# --- `oauth-apps --from <dir>`: the chart's install Job (#278) ----------------------------

CATALOG = str(Path(__file__).resolve().parents[3] / "connectors" / "catalog")


def clients(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    (tmp_path / "..data").mkdir()  # as a mounted Secret has: skipped
    return ["oauth-apps", "--from", str(tmp_path), "--catalog", CATALOG]


def test_it_stores_every_client_in_the_directory(store, tmp_path, capsys):
    args = clients(tmp_path, {"gmail.client-id": "g-id\n", "gmail.client-secret": "g-secret\n",
                              "notion.client-id": "n-id"})  # fmt: skip
    assert cli.main(args) == 0
    apps = SecretOAuthApps(store)
    gmail, notion = asyncio.run(apps.get("gmail")), asyncio.run(apps.get("notion"))
    assert (gmail.client_id, gmail.client_secret) == ("g-id", "g-secret")
    assert (notion.client_id, notion.client_secret) == ("n-id", None)  # public
    out = capsys.readouterr().out
    assert "g-secret" not in out and "gmail, with its secret" in out and "notion, public" in out


@pytest.mark.parametrize("files, why", [
    ({"gmial.client-id": "x"}, "gmial: not a connector that signs in with OAuth"),
    ({"resend.client-id": "x"}, "resend: not a connector that signs in with OAuth"),
    ({"gmail.client-secret": "s"}, "gmail.client-secret: not <connector>.client-id"),
    ({"gmail.id": "x"}, "gmail.id: not <connector>.client-id"),
    ({"gmail.client-id": " "}, "gmail: its client ID is empty"),
    ({"gmail.client-id": "x", "gmail.client-secret": "\n"}, "gmail: its client secret is empty"),
])  # fmt: skip
def test_a_mistake_stores_nothing(store, tmp_path, capsys, files, why):
    files = {"slack.client-id": "fine", "slack.client-secret": "fine", **files}
    assert cli.main(clients(tmp_path, files)) == 2
    assert why in capsys.readouterr().err
    assert asyncio.run(store.list("apps")) == []  # not even the good one


def test_an_empty_directory_stores_nothing_and_is_fine(store, tmp_path):
    assert cli.main(clients(tmp_path, {})) == 0


def test_it_logs_in_with_a_kubernetes_role(store, tmp_path, monkeypatch):
    from agent_openbao import KubernetesLogin

    seen = []
    monkeypatch.setattr(cli, "OpenBaoKV", lambda addr, token: seen.append(token) or store)
    monkeypatch.delenv("OPENBAO_TOKEN")
    monkeypatch.setenv("OPENBAO_K8S_ROLE", "agent-builder-oauth-clients")
    assert cli.main(clients(tmp_path, {"slack.client-id": "x", "slack.client-secret": "y"})) == 0
    assert isinstance(seen[0], KubernetesLogin) and seen[0].role == "agent-builder-oauth-clients"


def test_without_a_login_it_stores_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENBAO_TOKEN", raising=False)
    monkeypatch.delenv("OPENBAO_K8S_ROLE", raising=False)
    assert cli.main(clients(tmp_path, {"slack.client-id": "x", "slack.client-secret": "y"})) == 2
