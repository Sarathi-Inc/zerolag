"""A whole run from a verified package, its pieces in the run's sandbox (ADR 0010 §7, #115).

examples/issue-escalation.yaml, packaged on the slim runtime base and signed, runs on
Temporal. The worker gets the run's sandbox from the real launcher, and the GitHub
piece calls api.github.com through the gateway and the sandbox's egress proxy. GitHub
rejects the test token, which is the answer we expect: the run fails as
not_authenticated and the connection needs authorising again. Then the run's sandbox
is released.

Needs what packages/sandbox's Docker tests need (AGENT_BUILDER_SANDBOX_TESTS=1, Docker,
a registry, OpenBao, cosign, the images, the internet) and a database.
"""

import json
import os
import subprocess
import threading
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
import pytest_asyncio
import yaml
from test_first_connectors import MESSAGE, stack  # noqa: F401 - the fixture
from worker_support import terminate_open

from agent_engine import FakeModels, RunContext, RunStatus
from agent_engine.errors import SpecNotValid
from agent_packaging import Cosign, ImageRef, OpenBaoKey, Registry, build, push, tools
from agent_sandbox import Docker, Launcher, LauncherConfig, sandbox_id
from agent_sandbox.launcher import EGRESS_PREFIX, PREFIX
from agent_sandbox.service import make_handler
from agent_spec.catalog import load_catalog
from agent_worker import TemporalEngine, build_worker
from agent_worker.connectors import CatalogConnectors
from agent_worker.sandboxes import SandboxLauncher

ROOT = Path(__file__).resolve().parents[3]
ENABLED = os.environ.get("AGENT_BUILDER_SANDBOX_TESTS") == "1" and os.environ.get(
    "AGENT_BUILDER_DATABASE_URL"
)
pytestmark = pytest.mark.skipif(
    not ENABLED, reason="set AGENT_BUILDER_SANDBOX_TESTS=1 and AGENT_BUILDER_DATABASE_URL"
)
REGISTRY = os.environ.get("AGENT_BUILDER_REGISTRY", "")
OPENBAO = os.environ.get("AGENT_BUILDER_OPENBAO_ADDR", "")
OPENBAO_TOKEN = os.environ.get("AGENT_BUILDER_OPENBAO_TOKEN", "")
BASE = os.environ.get("AGENT_BUILDER_SANDBOX_BASE", "agent-builder-piece-runtime-base:dev")
IMAGE = os.environ.get("AGENT_BUILDER_SANDBOX_IMAGE", "agent-builder-sandbox:dev")
EGRESS = os.environ.get("AGENT_BUILDER_EGRESS_IMAGE", "agent-builder-egress:dev")
MCP_NOTES = os.environ.get("AGENT_BUILDER_MCP_NOTES_IMAGE", "agent-builder-mcp-notes:dev")
NOTES_KEY = "notes-key-for-a-sandboxed-run-0123456789"
TOKEN = "launcher-test-token-" + uuid.uuid4().hex


def sh(*args):
    return subprocess.run(list(args), capture_output=True, text=True, timeout=120)  # noqa: S603


def bao(method, path, body=None):
    request = urllib.request.Request(
        f"{OPENBAO}/v1/{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"X-Vault-Token": OPENBAO_TOKEN, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


@pytest_asyncio.fixture
async def sandboxed(stack):  # noqa: F811
    """A package signed with a fresh key, a gateway, and the launcher's API."""
    scope = f"run-{uuid.uuid4().hex[:8]}"
    base_tag = f"{REGISTRY}/{scope}/runtime-base:test"
    assert sh("docker", "tag", BASE, base_tag).returncode == 0, f"no image {BASE}"
    assert sh("docker", "push", "-q", base_tag).returncode == 0
    registry = Registry(REGISTRY)
    _, _, digest = registry.get_manifest(ImageRef.parse(base_tag))
    arch = json.loads(sh("docker", "version", "--format", "{{json .Server}}").stdout)["Arch"]
    mounts = bao("GET", "sys/mounts")
    if "transit/" not in mounts.get("data", mounts):
        bao("POST", "sys/mounts/transit", {"type": "transit"})
    key_name = f"agent-packages-{scope}"
    bao("POST", f"transit/keys/{key_name}", {"type": "ecdsa-p256"})
    key = OpenBaoKey(key_name, OPENBAO, OPENBAO_TOKEN)
    cosign = Cosign(tools.cosign())
    spec = yaml.safe_load((ROOT / "examples" / "issue-escalation.yaml").read_text())

    def package(version, source=spec, name="issue-escalation", **kw):
        return push(
            build(
                {**source, "version": version},
                catalog=load_catalog(ROOT / "connectors" / "catalog"),
                pieces_lock=ROOT / "connectors" / "pieces.lock",
                pieces_dir=ROOT / "runtime" / "piece-runtime" / "pieces",
                pieces_meta=ROOT / "connectors" / "pieces",
                base=ImageRef.parse(base_tag).at(digest),
                target=ImageRef(REGISTRY, f"{scope}/{name}"),
                registry=registry,
                platform=f"linux/{arch}",
                **kw,
            ),
            registry,
        )

    signed, unsigned = package("1.0.0"), package("1.0.1")
    cosign.sign(signed, key)
    # The Notes server image (#115), accepting one key, signed; and a package pinning it.
    server_tag = f"{REGISTRY}/{scope}/mcp-notes:test"
    made = subprocess.run(  # noqa: S603
        ["docker", "build", "-q", "-t", server_tag, "-"],  # noqa: S607
        input=f'FROM {MCP_NOTES}\nENV MCP_SERVER_ENV=\'{{"NOTES_API_KEYS": "{NOTES_KEY}"}}\'\n',
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert made.returncode == 0, made.stderr
    assert sh("docker", "push", "-q", server_tag).returncode == 0
    _, _, server_digest = registry.get_manifest(ImageRef.parse(server_tag))
    server = ImageRef.parse(server_tag).at(server_digest)
    cosign.sign(server, key)
    notes_spec = yaml.safe_load((ROOT / "examples" / "notes-search.yaml").read_text())
    notes = package("1.0.0", notes_spec, "notes-search", mcp_images={"notes": server})
    cosign.sign(notes, key)
    gateway = f"ab-test-gateway-{scope}"
    started = sh("docker", "run", "-d", "--name", gateway, "-p", "127.0.0.1::8486", IMAGE)
    assert started.returncode == 0, started.stderr
    port = sh("docker", "port", gateway, "8486/tcp").stdout.strip().rsplit(":", 1)[1]
    public = cosign.public_key(key)
    launcher = Launcher(
        LauncherConfig(
            public_key=public,
            gateway_container=gateway,
            gateway_url=f"http://127.0.0.1:{port}",
            runtime=os.environ.get("AGENT_BUILDER_SANDBOX_RUNTIME", "runc"),
            multi_tenant=True,
            accept_shared_kernel=True,
            egress_image=EGRESS,
            egress_network=f"ab-test-egress-{scope}",
        )
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(launcher, TOKEN))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {
        **stack,
        "signed": signed,
        "unsigned": unsigned,
        "notes": notes,
        "public": public,
        "launcher": launcher,
        "client": SandboxLauncher(f"http://127.0.0.1:{server.server_address[1]}", TOKEN),
    }
    server.shutdown()
    for container in Docker().containers("dev.agent-builder.sandbox"):
        if (
            container["Labels"]
            .get("dev.agent-builder.sandbox.package", "")
            .startswith(f"{REGISTRY}/{scope}/")
        ):
            launcher.destroy(container["Labels"]["dev.agent-builder.sandbox.id"])
    sh("docker", "rm", "-f", gateway)
    sh("docker", "network", "rm", f"ab-test-egress-{scope}")


async def test_a_run_executes_its_package_in_its_own_sandbox(env, sandboxed):
    github = await sandboxed["connect"]("github")
    slack = await sandboxed["connect"]("slack")
    context = RunContext(
        sandboxed["tenant"], "alice", connections={"github": github, "slack": slack}
    )
    queue = f"q-{uuid.uuid4().hex[:8]}"
    connectors = CatalogConnectors(
        catalog=sandboxed["catalog"],
        connections=sandboxed["service"],
        pieces=CatalogConnectors.pieces_from_lock(str(ROOT / "connectors" / "pieces.lock")),
        sandboxes=sandboxed["client"],
    )
    engine = await TemporalEngine.from_package(
        env.client,
        str(sandboxed["signed"]),
        public_key=sandboxed["public"],
        task_queue=queue,
        context=context,
        catalog=sandboxed["catalog"],
        connections=sandboxed["service"],
    )
    inputs = {"owner": "octocat", "repo": "Hello-World", "issue_number": 1, "channel": "C0123"}
    started = []
    try:
        async with build_worker(
            env.client,
            task_queue=queue,
            models=FakeModels({"draft": {"text": MESSAGE}}),
            connectors=connectors,
            sandboxes=sandboxed["client"],
            max_cached_workflows=0,
        ):
            run = await engine.start(inputs)
            started.append(run.execution_id)
            # The record settles first; the workflow then releases the sandbox and ends.
            await env.client.get_workflow_handle(run.execution_id).result()
    finally:
        await terminate_open(env, started)

    # GitHub itself answered, through the run's sandbox and its proxy: the token from the
    # local OAuth fake isn't one of GitHub's.
    assert run.status is RunStatus.FAILED, run
    assert run.error["code"] == "not_authenticated", run.error
    connection = await sandboxed["service"].get(sandboxed["tenant"], "alice", github)
    assert connection.status == "needs_reauth"
    # The run executed its package's spec, and says which package.
    assert run.package == str(sandboxed["signed"])
    assert (run.agent_id, run.agent_version) == ("issue-escalation", "1.0.0")
    admitted = next(e for e in run.trace if e["event"] == "admitted")
    assert admitted["package"] == str(sandboxed["signed"])
    # The run is over, so its sandbox is gone: container, proxy and network.
    sid = sandbox_id(sandboxed["tenant"], run.execution_id)
    assert Docker().inspect_container(PREFIX + sid) is None
    assert Docker().inspect_container(EGRESS_PREFIX + sid) is None
    assert Docker().inspect_network(PREFIX + sid) is None


async def test_an_unsigned_package_never_becomes_a_run(env, sandboxed):
    with pytest.raises(SpecNotValid, match="isn't verified"):
        await TemporalEngine.from_package(
            env.client, str(sandboxed["unsigned"]), public_key=sandboxed["public"]
        )
    tag = ImageRef(REGISTRY, sandboxed["unsigned"].repository, "1.0.1")
    with pytest.raises(SpecNotValid, match="by digest"):
        await TemporalEngine.from_package(env.client, str(tag), public_key=sandboxed["public"])


async def test_a_custom_mcp_connector_runs_in_the_runs_sandbox(env, sandboxed):
    """examples/notes-search.yaml: the Notes server, a stdio MCP server, runs in the
    run's sandbox from the image its package pins, never on the worker (#115)."""
    notes = await sandboxed["service"].create_with_secret(
        sandboxed["tenant"],
        "alice",
        connector_id="notes",
        display_name="Notes",
        credential={"api_key": NOTES_KEY},
    )
    context = RunContext(sandboxed["tenant"], "alice", connections={"notes": notes.id})
    queue = f"q-{uuid.uuid4().hex[:8]}"
    connectors = CatalogConnectors(
        catalog=sandboxed["catalog"],
        connections=sandboxed["service"],
        sandboxes=sandboxed["client"],  # and no mcp_servers: nothing runs on the worker
    )
    engine = await TemporalEngine.from_package(
        env.client,
        str(sandboxed["notes"]),
        public_key=sandboxed["public"],
        task_queue=queue,
        context=context,
        catalog=sandboxed["catalog"],
        connections=sandboxed["service"],
    )
    started = []
    try:
        async with build_worker(
            env.client,
            task_queue=queue,
            connectors=connectors,
            sandboxes=sandboxed["client"],
            max_cached_workflows=0,
        ):
            run = await engine.start({"query": "invoice"})
            started.append(run.execution_id)
            await env.client.get_workflow_handle(run.execution_id).result()
    finally:
        await terminate_open(env, started)
    assert run.status is RunStatus.SUCCEEDED, run.error
    assert run.output == {"notes": []}
    assert run.package == str(sandboxed["notes"])
    sid = sandbox_id(sandboxed["tenant"], run.execution_id)
    assert Docker().inspect_container(f"ab-mcp-{sid}-notes") is None  # released with the run
