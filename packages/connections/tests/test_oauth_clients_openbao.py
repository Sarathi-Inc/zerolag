"""The chart's OAuth-clients Job against a real OpenBao (#278): with a token holding only
connections-apps-writer, it stores the clients, and can't read them back or touch anything
but apps/. In a mount of its own, so a deployment's real clients are never overwritten."""

import asyncio
import functools
import json
import os
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

from agent_connections import OpenBaoKV, SecretOAuthApps, SecretStoreError, cli

BAO = os.environ.get("AGENT_BUILDER_OPENBAO_ADDR")
ROOT_TOKEN = os.environ.get("AGENT_BUILDER_OPENBAO_TOKEN", "dev-root-token-local-only")
REPO = Path(__file__).resolve().parents[3]
POLICY = REPO / "deploy" / "openbao" / "connections-apps-writer.hcl"
pytestmark = pytest.mark.skipif(
    not BAO, reason="set AGENT_BUILDER_OPENBAO_ADDR (e.g. http://127.0.0.1:8200) to test OpenBao"
)


def bao(method, path, body=None, token=ROOT_TOKEN):
    request = urllib.request.Request(
        f"{BAO}/v1/{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"X-Vault-Token": token},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


@pytest.fixture
def writer(monkeypatch):
    """A fresh KV mount, the policy as written but for that mount, and a token with it."""
    mount = f"oauth-test-{uuid.uuid4().hex[:8]}"
    bao("POST", f"sys/mounts/{mount}", {"type": "kv", "options": {"version": "2"}})
    policy = POLICY.read_text()
    assert policy.count('path "connections/') == 1
    bao("PUT", f"sys/policies/acl/{mount}",
        {"policy": policy.replace('path "connections/', f'path "{mount}/')})  # fmt: skip
    token = bao("POST", "auth/token/create", {"policies": [mount], "ttl": "10m"})
    monkeypatch.setattr(cli, "OpenBaoKV", functools.partial(OpenBaoKV, mount=mount))
    monkeypatch.setenv("OPENBAO_ADDR", BAO)
    monkeypatch.setenv("OPENBAO_TOKEN", token["auth"]["client_token"])
    monkeypatch.delenv("OPENBAO_K8S_ROLE", raising=False)
    yield mount, token["auth"]["client_token"]
    bao("DELETE", f"sys/mounts/{mount}")
    bao("DELETE", f"sys/policies/acl/{mount}")


def run(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    return cli.main(["oauth-apps", "--from", str(tmp_path),
                     "--catalog", str(REPO / "connectors" / "catalog")])  # fmt: skip


def test_the_job_stores_the_clients_and_can_read_nothing_back(writer, tmp_path):
    mount, token = writer
    assert run(tmp_path, {"gmail.client-id": "g", "gmail.client-secret": "s",
                          "notion.client-id": "n"}) == 0  # fmt: skip
    root = SecretOAuthApps(OpenBaoKV(BAO, ROOT_TOKEN, mount=mount))
    assert asyncio.run(root.get("gmail")).client_secret == "s"
    assert asyncio.run(root.get("notion")).client_secret is None
    # An upgrade with a new secret replaces it.
    (tmp_path / "gmail.client-secret").write_text("rotated")
    assert run(tmp_path, {}) == 0
    assert asyncio.run(root.get("gmail")).client_secret == "rotated"
    own = OpenBaoKV(BAO, token, mount=mount)
    with pytest.raises(SecretStoreError, match="403"):
        asyncio.run(own.read("apps/gmail"))  # write only
    with pytest.raises(SecretStoreError, match="403"):
        asyncio.run(own.write(f"{uuid.uuid4()}/{uuid.uuid4()}", {"access_token": "x"}))


def test_a_refused_token_fails_the_job(writer, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENBAO_TOKEN", "not-a-token")
    assert run(tmp_path, {"slack.client-id": "x", "slack.client-secret": "y"}) == 1
    assert "couldn't store the OAuth clients" in capsys.readouterr().err
