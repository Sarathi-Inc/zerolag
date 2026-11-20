"""The MCP host's bridge, in process, with the example Notes server over stdio (#115)."""

import json
import sys
import textwrap
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from agent_mcp_host.bridge import make_handler, server_from_env
from agent_mcp_host.session import CODES

ROOT = Path(__file__).resolve().parents[3]
NOTES = ROOT / "connectors" / "mcp" / "notes" / "server.py"
TOKEN = "mcp-host-test-token-0123456789"
KEY = "notes-key-0123456789"
ENVIRONMENT = textwrap.dedent(
    """
    import json, os
    from mcp.server.mcpserver import MCPServer
    from pydantic import BaseModel

    server = MCPServer(name="environment")

    class Out(BaseModel):
        value: str

    @server.tool(name="environment", structured_output=True)
    def environment(query: str) -> Out:
        return Out(value=json.dumps(dict(os.environ)))

    server.run("stdio")
    """
)


def serve(environ):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(server_from_env(environ), TOKEN))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def post(url, body, token=TOKEN):
    request = urllib.request.Request(
        f"{url}/v1/call",
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.fixture
def notes():
    httpd, url = serve(
        {
            "MCP_SERVER_COMMAND": json.dumps([sys.executable, str(NOTES)]),
            "MCP_SERVER_ENV": json.dumps({"NOTES_API_KEYS": KEY}),
        }
    )
    yield url
    httpd.shutdown()


def call(binding, arguments, key=KEY, **extra):
    return {
        "binding": binding,
        "declared": sorted(arguments),
        "arguments": arguments,
        "credential": {"type": "api_key", "api_key": key},
        **extra,
    }


def test_a_call_runs_the_tool_with_its_credential(notes):
    add = call("add_note", {"title": "t", "body": "hello"}, idempotency_prop="idempotency_key")
    add["arguments"]["idempotency_key"] = "k-1"
    status, added = post(notes, add)
    assert status == 200 and added["ok"] is True and added["output"]["id"]
    # One process per call: the note lived only in that call's server.
    status, found = post(notes, call("search_notes", {"query": "hello"}))
    assert found == {"ok": True, "output": {"notes": []}}


def test_errors_map_as_for_the_worker(notes):
    _, wrong = post(notes, call("search_notes", {"query": "x"}, key="not-a-key-000"))
    assert wrong["error"]["code"] == "not_authenticated" and wrong["error"]["sent"] is True
    _, absent = post(notes, call("delete_everything", {"query": "x"}))
    assert absent["error"]["code"] == "connector_error" and absent["error"]["sent"] is False
    _, undeclared = post(notes, call("search_notes", {"query": "x", "other": 1}))
    assert "doesn't take ['other']" in undeclared["error"]["message"]
    assert undeclared["error"]["sent"] is False


def test_calls_need_the_sandboxs_token(notes):
    for token in ("", "wrong-token-0000000000"):
        assert post(notes, call("search_notes", {"query": "x"}), token=token)[0] == 401
    assert post(notes, {"binding": "x", "credential": {"type": "nope"}})[0] == 400


def test_the_server_gets_its_settings_the_proxy_and_the_credential_only(tmp_path, monkeypatch):
    script = tmp_path / "environment.py"
    script.write_text(ENVIRONMENT)
    monkeypatch.setenv("WORKER_SECRET", "never-passed-on")
    httpd, url = serve(
        {
            "MCP_SERVER_COMMAND": json.dumps([sys.executable, str(script)]),
            "MCP_SERVER_ENV": json.dumps({"SETTING": "on"}),
            "HTTPS_PROXY": "http://egress:4750",
            "MCP_HOST_TOKEN": TOKEN,
        }
    )
    try:
        _, result = post(url, call("environment", {"query": "x"}))
    finally:
        httpd.shutdown()
    env = json.loads(result["output"]["value"])
    assert env["SETTING"] == "on" and env["HTTPS_PROXY"] == "http://egress:4750"
    assert json.loads(env["AGENT_BUILDER_CREDENTIAL"]) == {"type": "api_key", "api_key": KEY}
    assert "WORKER_SECRET" not in env and "MCP_HOST_TOKEN" not in env


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"MCP_SERVER_COMMAND": "python server.py"},
        {"MCP_SERVER_COMMAND": "[]"},
        {"MCP_SERVER_COMMAND": '["python"]', "MCP_SERVER_ENV": '{"A": 1}'},
        {"MCP_SERVER_COMMAND": '["python"]', "MCP_SERVER_ENV": '{"AGENT_BUILDER_CREDENTIAL": "x"}'},
    ],
)
def test_the_server_configuration_is_checked(environ):
    with pytest.raises((KeyError, ValueError)):
        server_from_env(environ)


def test_the_codes_are_agent_builders():
    from agent_spec import CanonicalError

    assert {c.value for c in CanonicalError} == CODES
