"""The gateway's routes and the launcher API's authentication, without Docker (#113)."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from agent_sandbox import LaunchRefused, Sandbox, SandboxConflict
from agent_sandbox.gateway import Handler as GatewayHandler
from agent_sandbox.service import make_handler

SID = "0123456789abcdef01234567"


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def call(method, url, body=None, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.fixture
def gateway():
    server, url = serve(GatewayHandler)
    yield url
    server.shutdown()


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", f"/sandboxes/{SID}/v1/run"),  # run is POST only
        ("POST", f"/sandboxes/{SID}/healthz"),
        ("POST", f"/sandboxes/{SID}/v1/pieces"),  # not forwarded
        ("POST", "/sandboxes/not-an-id/v1/run"),
        ("POST", f"/sandboxes/{SID}/v1/run/../../admin"),
        ("GET", f"/sandboxes/{SID}/mcp/notes/v1/call"),  # MCP calls are POST only
        ("POST", f"/sandboxes/{SID}/mcp/Notes/v1/call"),  # not a source name
        ("POST", f"/sandboxes/{SID}/mcp/notes/healthz"),
        ("POST", f"/sandboxes/{SID}/mcp/../v1/run"),
        ("GET", "/"),
    ],
)
def test_the_gateway_forwards_two_routes_and_nothing_else(gateway, method, path):
    assert call(method, gateway + path, body={} if method == "POST" else None)[0] == 404


@pytest.mark.parametrize("path", ["v1/run", "mcp/notes/v1/call"])
def test_a_sandbox_the_gateway_cant_reach_is_unavailable(gateway, path):
    status, body = call("POST", f"{gateway}/sandboxes/{SID}/{path}", body={})
    assert status == 503 and body["retryable"] is True
    assert body["sent"] is False  # nothing reached a sandbox: safe to retry (#115)


class FakeLauncher:
    def __init__(self):
        self.created = []

    def create(self, tenant_id, execution_id, package):
        if "@" not in package:
            raise LaunchRefused("a package is started by digest only")
        if execution_id == "taken":
            raise SandboxConflict("another package")
        self.created.append((tenant_id, execution_id, package))
        return Sandbox(
            SID, tenant_id, execution_id, package, "t" * 43, ("api.github.com",), "http://g", 1, 2
        )

    def get(self, sid):
        return None

    def destroy(self, sid):
        pass


def test_the_launcher_api_needs_its_token():
    launcher = FakeLauncher()
    server, url = serve(make_handler(launcher, "launcher-test-token-0123"))
    try:
        body = {
            "tenant_id": "acme",
            "execution_id": "e1",
            "package": "r.example/x@sha256:" + "a" * 64,
        }
        for token in (None, "wrong-token-000000000"):
            assert call("POST", f"{url}/v1/sandboxes", body, token)[0] == 401
            assert call("DELETE", f"{url}/v1/sandboxes/{SID}", token=token)[0] == 401
        assert launcher.created == []
        status, made = call("POST", f"{url}/v1/sandboxes", body, "launcher-test-token-0123")
        assert status == 200 and made["sandbox_id"] == SID
        tag = {**body, "package": "r.example/x:1"}
        assert call("POST", f"{url}/v1/sandboxes", tag, "launcher-test-token-0123")[0] == 422
        taken = {**body, "execution_id": "taken"}
        assert call("POST", f"{url}/v1/sandboxes", taken, "launcher-test-token-0123")[0] == 409
        assert call("POST", f"{url}/v1/sandboxes", {"x": 1}, "launcher-test-token-0123")[0] == 400
        assert call("GET", f"{url}/v1/sandboxes/{SID}", token="launcher-test-token-0123")[0] == 404
        assert call("GET", f"{url}/healthz")[0] == 200
    finally:
        server.shutdown()


class TierDocker:
    """Just enough Docker for the launcher's start-up checks."""

    def __init__(self, runtimes):
        self.runtimes = runtimes

    def info(self):
        return {"Runtimes": self.runtimes}

    def inspect_network(self, name):
        return {"Internal": False, "Options": {"com.docker.network.bridge.enable_icc": "false"}}


@pytest.mark.parametrize(
    "args, refused",
    [([], True), (["--debug"], True), (["--oci-seccomp"], False), (["-oci-seccomp=true"], False)],
)
def test_gvisor_must_apply_the_seccomp_profile(args, refused):
    from agent_sandbox import Launcher, LauncherConfig, TierRefused

    docker = TierDocker({"runc": {"path": "runc"}, "runsc": {"path": "runsc", "runtimeArgs": args}})
    config = LauncherConfig(public_key="k", gateway_container="g", gateway_url="http://g")
    if refused:
        with pytest.raises(TierRefused, match="oci-seccomp"):
            Launcher(config, docker=docker, cosign=object())
    else:
        assert Launcher(config, docker=docker, cosign=object()).config.runtime == "runsc"
