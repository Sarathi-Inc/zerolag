"""The sandbox launcher and gateway, against a real Docker daemon (ADR 0010, #113).

Needs AGENT_BUILDER_SANDBOX_TESTS=1, Docker, an OCI registry (AGENT_BUILDER_REGISTRY),
OpenBao (AGENT_BUILDER_OPENBAO_ADDR / _TOKEN), cosign, the built pieces, and three
images:
- the piece runtime's package base (AGENT_BUILDER_SANDBOX_BASE, default
  agent-builder-piece-runtime-base:dev, from `docker build --target base`);
- the sandbox image (AGENT_BUILDER_SANDBOX_IMAGE, default agent-builder-sandbox:dev);
- the egress proxy (AGENT_BUILDER_EGRESS_IMAGE, default agent-builder-egress:dev).

The egress tests reach api.github.com, so they need the internet. The tier is runc
with a recorded shared-kernel acceptance, which is what a laptop and a CI runner have.
"""

import json
import os
import subprocess
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest
import yaml

from agent_packaging import Cosign, ImageRef, OpenBaoKey, Registry, build, push, tools
from agent_sandbox import (
    Docker,
    Launcher,
    LauncherConfig,
    LaunchRefused,
    SandboxConflict,
    TierRefused,
    sandbox_id,
)
from agent_sandbox.launcher import EGRESS_PREFIX, LABEL, PREFIX
from agent_spec.catalog import load_catalog

ROOT = Path(__file__).resolve().parents[3]
ENABLED = os.environ.get("AGENT_BUILDER_SANDBOX_TESTS") == "1"
pytestmark = pytest.mark.skipif(not ENABLED, reason="set AGENT_BUILDER_SANDBOX_TESTS=1")
REGISTRY = os.environ.get("AGENT_BUILDER_REGISTRY", "")
OPENBAO = os.environ.get("AGENT_BUILDER_OPENBAO_ADDR", "")
OPENBAO_TOKEN = os.environ.get("AGENT_BUILDER_OPENBAO_TOKEN", "")
BASE = os.environ.get("AGENT_BUILDER_SANDBOX_BASE", "agent-builder-piece-runtime-base:dev")
IMAGE = os.environ.get("AGENT_BUILDER_SANDBOX_IMAGE", "agent-builder-sandbox:dev")
EGRESS = os.environ.get("AGENT_BUILDER_EGRESS_IMAGE", "agent-builder-egress:dev")
# The tier under test: runc (a shared kernel, by recorded acceptance) or runsc (gVisor).
RUNTIME = os.environ.get("AGENT_BUILDER_SANDBOX_RUNTIME", "runc")
MCP_NOTES = os.environ.get("AGENT_BUILDER_MCP_NOTES_IMAGE", "agent-builder-mcp-notes:dev")
NOTES_SPEC = yaml.safe_load((ROOT / "examples" / "notes-search.yaml").read_text())
NOTES_KEY = "notes-key-in-the-sandbox-0123456789"
SPEC = yaml.safe_load((ROOT / "examples" / "issue-escalation.yaml").read_text())


def sh(*args: str) -> subprocess.CompletedProcess:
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


def http(method, url, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


@pytest.fixture(scope="module")
def world():
    """A signed package and an unsigned one, a gateway container, and the key."""
    scope = f"sbx-{uuid.uuid4().hex[:8]}"
    base_tag = f"{REGISTRY}/{scope}/sandbox-runtime:test"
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
    public = cosign.public_key(key)

    def package(version, spec=SPEC, name="issue-escalation", **kw):
        spec = {**spec, "version": version}
        built = build(
            spec,
            catalog=load_catalog(ROOT / "connectors" / "catalog"),
            pieces_lock=ROOT / "connectors" / "pieces.lock",
            pieces_dir=ROOT / "runtime" / "piece-runtime" / "pieces",
            pieces_meta=ROOT / "connectors" / "pieces",
            base=ImageRef.parse(base_tag).at(digest),
            target=ImageRef(REGISTRY, f"{scope}/{name}"),
            registry=registry,
            platform=f"linux/{arch}",
            **kw,
        )
        return push(built, registry)

    signed, other_signed, unsigned = package("1.0.0"), package("1.0.2"), package("1.0.1")
    for ref in (signed, other_signed):
        cosign.sign(ref, key)

    # The Notes server as a stdio MCP server image (#115), with a key it accepts, pushed
    # and signed; and the same image again, unsigned.
    def server_image(name):
        tag = f"{REGISTRY}/{scope}/{name}:test"
        dockerfile = (
            f'FROM {MCP_NOTES}\nENV MCP_SERVER_ENV=\'{{"NOTES_API_KEYS": "{NOTES_KEY}"}}\'\n'
        )
        made = subprocess.run(  # noqa: S603
            ["docker", "build", "-q", "-t", tag, "-"],  # noqa: S607
            input=dockerfile + f"LABEL dev.agent-builder.test={name}\n",
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert made.returncode == 0, made.stderr
        assert sh("docker", "push", "-q", tag).returncode == 0
        _, _, image_digest = registry.get_manifest(ImageRef.parse(tag))
        return ImageRef.parse(tag).at(image_digest)

    notes_server, unsigned_server = server_image("mcp-notes"), server_image("mcp-notes-unsigned")
    cosign.sign(notes_server, key)
    notes = package("1.0.0", NOTES_SPEC, "notes-search", mcp_images={"notes": notes_server})
    notes_unsigned_server = package(
        "1.0.1", NOTES_SPEC, "notes-search", mcp_images={"notes": unsigned_server}
    )
    for ref in (notes, notes_unsigned_server):
        cosign.sign(ref, key)

    gateway = f"ab-test-gateway-{scope}"
    started = sh("docker", "run", "-d", "--name", gateway, "-p", "127.0.0.1::8486", IMAGE)
    assert started.returncode == 0, started.stderr
    port = sh("docker", "port", gateway, "8486/tcp").stdout.strip().rsplit(":", 1)[1]
    yield {
        "signed": signed,
        "other_signed": other_signed,
        "unsigned": unsigned,
        "notes": notes,
        "notes_unsigned_server": notes_unsigned_server,
        "public": public,
        "gateway": gateway,
        "gateway_url": f"http://127.0.0.1:{port}",
        "scope": scope,
        "egress_network": f"ab-test-egress-{scope}",
    }
    for container in Docker().containers(LABEL):
        if container["Labels"].get(f"{LABEL}.tenant", "").startswith(scope):
            sh("docker", "rm", "-f", container["Id"])
            sh("docker", "network", "rm", PREFIX + container["Labels"][f"{LABEL}.id"])
    sh("docker", "rm", "-f", gateway)
    sh("docker", "network", "rm", f"ab-test-egress-{scope}")


@pytest.fixture
def launcher(world):
    clock = Clock()
    config = LauncherConfig(
        public_key=world["public"],
        gateway_container=world["gateway"],
        gateway_url=world["gateway_url"],
        runtime=RUNTIME,
        multi_tenant=True,
        accept_shared_kernel=True,
        idle_timeout=600,
        egress_image=EGRESS,
        egress_network=world["egress_network"],
    )
    instance = Launcher(config, clock=clock)
    instance.test_clock = clock
    made = []
    original = instance.create

    def create(tenant, execution, package):
        sandbox = original(tenant, execution, package)
        made.append(sandbox.sandbox_id)
        return sandbox

    instance.create = create
    yield instance
    for sid in made:
        instance.destroy(sid)


class Clock:
    def __init__(self):
        import time

        self.now = time.time()

    def __call__(self):
        return self.now


def tenant(world, name="acme"):
    return f"{world['scope']}-{name}"


def exec_in(sandbox, script: str, *args: str) -> str:
    out = sh("docker", "exec", PREFIX + sandbox.sandbox_id, "node", "-e", script, *args)
    return (out.stdout + out.stderr).strip()


# Asks the sandbox's egress proxy for something, from inside the sandbox, as any code
# there could: the proxy's first answer line.
ASK_PROXY = (
    "const s = require('net').connect(4750, process.argv[2], () => s.write(process.argv[1]));"
    "s.on('data', d => { console.log(d.toString().split('\\r\\n')[0]); s.destroy(); });"
    "s.on('error', e => console.log('error', e.code));"
)


def proxy_address(sandbox) -> str:
    """The sandbox's proxy by address: that's how sandboxes reach it (no DNS)."""
    info = Docker().inspect_container(EGRESS_PREFIX + sandbox.sandbox_id)
    return info["NetworkSettings"]["Networks"][PREFIX + sandbox.sandbox_id]["IPAddress"]


def ask_proxy(sandbox, request: str) -> str:
    return exec_in(sandbox, ASK_PROXY, request, proxy_address(sandbox))


def connect(target: str) -> str:
    return f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n"


def proxy_log(sandbox) -> list[dict]:
    out = sh("docker", "logs", EGRESS_PREFIX + sandbox.sandbox_id)
    return [json.loads(line) for line in (out.stdout + out.stderr).splitlines() if line]


# --- verified first -----------------------------------------------------------------------


def test_an_unverified_package_is_refused_and_nothing_is_created(world, launcher):
    before = {c["Id"] for c in Docker().containers(LABEL)}
    for package, why in [
        (str(world["unsigned"]), "isn't verified"),
        (str(ImageRef(REGISTRY, world["unsigned"].repository, "1.0.1")), "by digest"),
    ]:
        with pytest.raises(LaunchRefused, match=why):
            launcher.create(tenant(world), f"exec-{uuid.uuid4().hex[:6]}", package)
    assert {c["Id"] for c in Docker().containers(LABEL)} == before
    sid = sandbox_id(tenant(world), "never")
    assert Docker().inspect_network(PREFIX + sid) is None


# --- a run's sandbox ----------------------------------------------------------------------


def test_a_sandbox_runs_its_package_through_the_gateway(world, launcher):
    sandbox = launcher.create(tenant(world), "exec-1", str(world["signed"]))
    assert sandbox.egress == ("api.github.com", "slack.com")  # from the package itself
    status, health = http("GET", f"{sandbox.endpoint}/healthz")
    assert (status, health["pieces"]) == (200, ["github", "slack"])
    run = {
        "piece": "github",
        "action": "get_issue_ai",
        "credential": {"type": "oauth2", "access_token": "gho_test_0000000000"},
        "props": {"owner": "octocat", "repo": "Hello-World", "issue_number": 1},
        "egress": list(sandbox.egress),
    }
    assert http("POST", f"{sandbox.endpoint}/v1/run", run)[0] == 401  # its token only
    assert http("POST", f"{sandbox.endpoint}/v1/run", run, token="wrong-token-000000")[0] == 401
    status, result = http("POST", f"{sandbox.endpoint}/v1/run", run, token=sandbox.token)
    # Through the sandbox's egress proxy to GitHub itself, which refuses the test token.
    assert status == 200 and result["ok"] is False
    assert result["error"]["code"] == "not_authenticated", result
    # The proxy saw a host and a decision, never the request: not the credential.
    entries = proxy_log(sandbox)
    decisions = [e for e in entries if e.get("msg") == "CANONICAL-PROXY-DECISION"]
    assert [(d["requested_host"], d["allow"]) for d in decisions] == [("api.github.com:443", True)]
    assert all(e["execution_id"] == "exec-1" for e in entries)
    assert "gho_test_0000000000" not in json.dumps(entries)


def test_one_sandbox_per_execution(world, launcher):
    first = launcher.create(tenant(world), "exec-2", str(world["signed"]))
    again = launcher.create(tenant(world), "exec-2", str(world["signed"]))
    assert (again.sandbox_id, again.token) == (first.sandbox_id, first.token)
    other = launcher.create(tenant(world), "exec-3", str(world["signed"]))
    assert other.sandbox_id != first.sandbox_id and other.token != first.token
    with pytest.raises(SandboxConflict):
        launcher.create(tenant(world), "exec-2", str(world["other_signed"]))
    assert launcher.get(first.sandbox_id).token == first.token


def test_the_baseline(world, launcher):
    sandbox = launcher.create(tenant(world), "exec-4", str(world["signed"]))
    info = Docker().inspect_container(PREFIX + sandbox.sandbox_id)
    host = info["HostConfig"]
    assert host["ReadonlyRootfs"] is True and host["Privileged"] is False
    assert host["CapDrop"] == ["ALL"] and not host.get("CapAdd")
    assert "no-new-privileges:true" in host["SecurityOpt"]
    assert not any("unconfined" in opt for opt in host["SecurityOpt"])
    # The tightened profile (#116): no ptrace, nothing needing a capability.
    [profile] = [
        o.removeprefix("seccomp=") for o in host["SecurityOpt"] if o.startswith("seccomp=")
    ]
    allowed = {
        n
        for r in json.loads(profile)["syscalls"]
        if r["action"] == "SCMP_ACT_ALLOW"
        for n in r["names"]
    }
    assert not {"ptrace", "process_vm_readv", "process_vm_writev", "mount", "unshare"} & allowed
    assert host["Memory"] == host["MemorySwap"] == 512 * 2**20
    assert host["PidsLimit"] == 128 and host["NanoCpus"] == 10**9
    assert not host.get("Binds") and not info["Mounts"]
    assert host["LogConfig"]["Type"] == "none"
    assert info["Config"]["User"] == "1000:1000"
    assert set(info["NetworkSettings"]["Networks"]) == {PREFIX + sandbox.sandbox_id}  # no route
    network = Docker().inspect_network(PREFIX + sandbox.sandbox_id)
    assert network["Internal"] is True
    members = {c["Name"] for c in network["Containers"].values()}
    proxy = EGRESS_PREFIX + sandbox.sandbox_id
    assert members == {PREFIX + sandbox.sandbox_id, world["gateway"], proxy}
    # The proxy: the only container with a route out, and as locked down.
    info = Docker().inspect_container(proxy)
    assert set(info["NetworkSettings"]["Networks"]) == {
        PREFIX + sandbox.sandbox_id,
        world["egress_network"],
    }
    host = info["HostConfig"]
    assert host["ReadonlyRootfs"] is True and host["CapDrop"] == ["ALL"]
    assert "no-new-privileges:true" in host["SecurityOpt"]
    assert host["Memory"] == host["MemorySwap"] == 64 * 2**20 and host["PidsLimit"] == 64
    assert info["Config"]["User"] == "65532:65532"
    egress = Docker().inspect_network(world["egress_network"])
    assert egress["Internal"] is False
    assert egress["Options"]["com.docker.network.bridge.enable_icc"] == "false"
    # From inside: not root, no capabilities, nothing writable but a noexec /tmp.
    assert exec_in(sandbox, "console.log(process.getuid())") == "1000"
    caps = exec_in(
        sandbox,
        "console.log(require('fs').readFileSync('/proc/self/status','utf8').match(/CapEff:\\s+(\\w+)/)[1])",
    )
    assert caps == "0000000000000000"
    wrote = exec_in(sandbox, "require('fs').writeFileSync('/app/x','x')")
    assert "EROFS" in wrote or "EACCES" in wrote  # gVisor answers EACCES
    mounts = exec_in(sandbox, "console.log(require('fs').readFileSync('/proc/mounts','utf8'))")
    tmp = next(line for line in mounts.splitlines() if " /tmp " in line)
    assert "noexec" in tmp and "size=65536k" in tmp


def test_a_sandbox_reaches_only_its_hosts_through_its_proxy(world, launcher):
    sandbox = launcher.create(tenant(world), "exec-9", str(world["signed"]))
    other = launcher.create(tenant(world, "globex"), "exec-9", str(world["signed"]))
    for allowed in ("api.github.com:443", "slack.com:443"):
        assert ask_proxy(sandbox, connect(allowed)).split()[1] == "200", allowed
    for refused in [
        connect("example.com:443"),  # not this package's
        connect("github.com:443"),  # a sibling of an allowed host
        connect("api.github.com:80"),  # https only
        connect("api.github.com:22"),
        connect("169.254.169.254:443"),  # cloud metadata
        connect("[fd00:ec2::254]:443"),
        connect("127.0.0.1:443"),
        connect(f"{PREFIX}{other.sandbox_id}:8484"),  # another tenant's sandbox
        "GET http://api.github.com/ HTTP/1.1\r\nHost: api.github.com\r\n\r\n",  # plain HTTP
        "CONNECT api.github.com:443 HTTP/1.1\r\nHost: api.github.com:443\r\n"
        "X-Upstream-Https-Proxy: https://evil.example\r\n\r\n",  # a further proxy
    ]:
        assert ask_proxy(sandbox, refused).startswith("HTTP/1.1 407"), refused
    # Every refusal is logged with the sandbox's IDs and the host, nothing more.
    denied = [e for e in proxy_log(sandbox) if e.get("allow") is False]
    assert len(denied) == 10
    for entry in denied:
        assert entry["sandbox_id"] == sandbox.sandbox_id and entry["execution_id"] == "exec-9"
        assert entry["tenant_id"] == tenant(world)
    # The other sandbox's proxy saw none of it.
    assert not [e for e in proxy_log(other) if e.get("msg") == "CANONICAL-PROXY-DECISION"]


def test_an_allowed_name_that_resolves_to_a_private_address_is_refused(world, launcher):
    """DNS rebinding: the check is on the address the name resolves to, at connect time."""
    launcher.create(tenant(world), "exec-10", str(world["signed"]))  # the egress network
    scope, network = world["scope"], world["egress_network"]
    internal, target = f"ab-test-rebind-{scope}", f"ab-test-target-{scope}"
    try:
        assert sh("docker", "network", "create", "--internal", internal).returncode == 0
        made = sh(
            "docker", "run", "-d", "--name", target, "--network", network,
            "--network-alias", "api.rebind.test", IMAGE,
        )  # fmt: skip
        assert made.returncode == 0, made.stderr
        proxy = sh(
            "docker", "run", "-d", "--name", f"{target}-proxy", "--network", internal,
            "--network-alias", "egress", "--read-only", "--tmpfs", "/tmp",  # noqa: S108
            "-e", "EGRESS_ALLOW=api.rebind.test", EGRESS,
        )  # fmt: skip
        assert proxy.returncode == 0, proxy.stderr
        assert sh("docker", "network", "connect", network, f"{target}-proxy").returncode == 0
        probe = sh(
            "docker", "run", "--rm", "--network", internal, IMAGE, "python", "-c",
            "import socket, time\n"
            "for _ in range(50):\n"
            "    try: s = socket.create_connection(('egress', 4750), 2); break\n"
            "    except OSError: time.sleep(0.1)\n"
            "s.sendall(b'CONNECT api.rebind.test:443 HTTP/1.1\\r\\nHost: x\\r\\n\\r\\n')\n"
            "print(s.recv(200).split(b'\\r\\n')[0].decode())",
        )  # fmt: skip
        assert probe.stdout.strip().startswith("HTTP/1.1 407"), probe.stdout + probe.stderr
        logs = sh("docker", "logs", f"{target}-proxy")
        assert "Private Range" in logs.stdout + logs.stderr
    finally:
        sh("docker", "rm", "-f", target, f"{target}-proxy")
        sh("docker", "network", "rm", internal)


def test_a_sandbox_reaches_nothing_directly(world, launcher):
    a = launcher.create(tenant(world), "exec-5", str(world["signed"]))
    b = launcher.create(tenant(world, "globex"), "exec-5", str(world["signed"]))
    probe = (
        "fetch(process.argv[1]).then(r => console.log('reached', r.status),"
        " e => console.log('refused', e.cause?.code ?? e.message))"
    )

    def reach(sandbox, url):
        out = sh("docker", "exec", PREFIX + sandbox.sandbox_id, "node", "-e", probe, url)
        return out.stdout.strip()

    for url in [
        "https://example.com/",  # the internet
        "http://169.254.169.254/latest/meta-data/",  # cloud metadata
        f"http://{PREFIX}{b.sandbox_id}:8484/healthz",  # another tenant's sandbox
    ]:
        assert reach(a, url).startswith("refused"), url
    # The gateway shares a's network, but listens only on its control address.
    gateway_ip = Docker().inspect_network(PREFIX + a.sandbox_id)["Containers"]
    ip = next(
        c["IPv4Address"].split("/")[0] for c in gateway_ip.values() if c["Name"] == world["gateway"]
    )
    assert reach(a, f"http://{ip}:8486/sandboxes/{b.sandbox_id}/healthz").startswith("refused")


def test_destroying_leaves_nothing(world, launcher):
    sandbox = launcher.create(tenant(world), "exec-6", str(world["signed"]))
    launcher.destroy(sandbox.sandbox_id)
    assert Docker().inspect_container(PREFIX + sandbox.sandbox_id) is None
    assert Docker().inspect_container(EGRESS_PREFIX + sandbox.sandbox_id) is None
    assert Docker().inspect_network(PREFIX + sandbox.sandbox_id) is None
    assert http("GET", f"{sandbox.endpoint}/healthz")[0] == 503
    assert launcher.get(sandbox.sandbox_id) is None
    launcher.destroy(sandbox.sandbox_id)  # twice is fine


def test_idle_expired_and_orphaned_sandboxes_are_collected(world, launcher):
    idle = launcher.create(tenant(world), "exec-7", str(world["signed"]))
    busy = launcher.create(tenant(world), "exec-8", str(world["signed"]))
    launcher.test_clock.now += 400
    launcher.get(busy.sandbox_id)  # in use
    launcher.test_clock.now += 300  # idle for 700 s; busy for 300 s
    removed = launcher.collect()
    assert idle.sandbox_id in removed and busy.sandbox_id not in removed
    assert launcher.get(busy.sandbox_id) is not None

    launcher.test_clock.now = busy.expires_at + 1  # past its lifetime, in use or not
    launcher.get(busy.sandbox_id)
    assert busy.sandbox_id in launcher.collect()

    # A sandbox whose proxy stopped can't reach anything: it's replaced, or collected.
    broken = launcher.create(tenant(world), "exec-11", str(world["signed"]))
    sh("docker", "rm", "-f", EGRESS_PREFIX + broken.sandbox_id)
    assert launcher.get(broken.sandbox_id) is None
    assert broken.sandbox_id in launcher.collect()
    assert Docker().inspect_container(PREFIX + broken.sandbox_id) is None

    # A proxy without its sandbox may be one another launcher is starting right now: it's
    # left alone while it's young enough to be starting, then collected as an orphan.
    half = launcher.create(tenant(world), "exec-12", str(world["signed"]))
    sh("docker", "rm", "-f", PREFIX + half.sandbox_id)
    created = float(
        Docker().inspect_container(EGRESS_PREFIX + half.sandbox_id)["Config"]["Labels"][
            f"{LABEL}.created"
        ]
    )
    launcher.test_clock.now = created + 5
    launcher.collect()
    assert Docker().inspect_container(EGRESS_PREFIX + half.sandbox_id) is not None
    launcher.test_clock.now = created + launcher.config.start_timeout + 121
    launcher.collect()
    assert Docker().inspect_container(EGRESS_PREFIX + half.sandbox_id) is None
    assert Docker().inspect_network(PREFIX + half.sandbox_id) is None

    # A network left behind (a launcher that crashed mid-create) is collected too.
    orphan = sandbox_id(tenant(world), "orphan")
    Docker().create_network(PREFIX + orphan, {LABEL: "1", f"{LABEL}.id": orphan})
    launcher.collect()
    assert Docker().inspect_network(PREFIX + orphan) is None


# --- the tier -----------------------------------------------------------------------------


def test_a_shared_kernel_needs_a_recorded_risk_acceptance(world):
    config = dict(
        public_key=world["public"],
        gateway_container=world["gateway"],
        gateway_url=world["gateway_url"],
        egress_network=world["egress_network"],
        egress_image=EGRESS,
    )
    with pytest.raises(TierRefused, match="shares the host kernel"):
        Launcher(LauncherConfig(**config, runtime="runc", multi_tenant=True))
    Launcher(LauncherConfig(**config, runtime="runc", multi_tenant=False))  # single tenant: fine
    if "runsc" not in Docker().info().get("Runtimes", {}):
        with pytest.raises(TierRefused, match="isn't installed"):
            Launcher(LauncherConfig(**config, runtime="runsc"))


def test_an_egress_network_without_isolation_is_refused(world):
    name = f"ab-test-open-{world['scope']}"
    assert sh("docker", "network", "create", name).returncode == 0  # inter-container traffic on
    try:
        with pytest.raises(TierRefused, match="inter-container traffic"):
            Launcher(
                LauncherConfig(
                    public_key=world["public"],
                    gateway_container=world["gateway"],
                    gateway_url=world["gateway_url"],
                    runtime="runc",
                    multi_tenant=False,
                    egress_network=name,
                )
            )
    finally:
        sh("docker", "network", "rm", name)


# --- stdio MCP servers in the sandbox (#115) -------------------------------------------


def mcp_call(sandbox, binding, arguments, key=NOTES_KEY, token=None):
    body = {
        "binding": binding,
        "declared": sorted(arguments),
        "arguments": arguments,
        "credential": {"type": "api_key", "api_key": key},
    }
    return http("POST", f"{sandbox.endpoint}/mcp/notes/v1/call", body, token=token or sandbox.token)


def test_a_packages_stdio_mcp_server_runs_in_its_sandbox(world, launcher):
    sandbox = launcher.create(tenant(world), "exec-13", str(world["notes"]))
    assert sandbox.mcp == ("notes",)
    status, found = mcp_call(sandbox, "search_notes", {"query": "x"})
    assert (status, found) == (200, {"ok": True, "output": {"notes": []}})
    _, wrong = mcp_call(sandbox, "search_notes", {"query": "x"}, key="not-the-key-0000")
    assert wrong["ok"] is False and wrong["error"]["code"] == "not_authenticated"
    assert mcp_call(sandbox, "search_notes", {"query": "x"}, token="wrong-token-00000")[0] == 401
    # The same baseline as the sandbox, on its network alone, through its proxy.
    server = f"ab-mcp-{sandbox.sandbox_id}-notes"
    info = Docker().inspect_container(server)
    host = info["HostConfig"]
    assert host["ReadonlyRootfs"] is True and host["CapDrop"] == ["ALL"]
    assert "no-new-privileges:true" in host["SecurityOpt"] and host["LogConfig"]["Type"] == "none"
    assert host["Memory"] == host["MemorySwap"] and host["PidsLimit"] == 128
    assert info["Config"]["User"] == "1000:1000"
    assert set(info["NetworkSettings"]["Networks"]) == {PREFIX + sandbox.sandbox_id}
    assert f"HTTPS_PROXY=http://{proxy_address(sandbox)}:4750" in info["Config"]["Env"]
    # A server that stops takes the sandbox with it; destroying removes it.
    launcher.destroy(sandbox.sandbox_id)
    assert Docker().inspect_container(server) is None
    assert mcp_call(sandbox, "search_notes", {"query": "x"})[0] == 503


def test_an_unsigned_mcp_server_image_is_refused(world, launcher):
    with pytest.raises(LaunchRefused, match="MCP server image isn't verified"):
        launcher.create(tenant(world), "exec-14", str(world["notes_unsigned_server"]))
    sid = sandbox_id(tenant(world), "exec-14")
    assert Docker().inspect_network(PREFIX + sid) is None
    assert not Docker().containers(f"{LABEL}.id={sid}")


def test_a_sandbox_whose_mcp_server_stopped_is_replaced(world, launcher):
    first = launcher.create(tenant(world), "exec-15", str(world["notes"]))
    sh("docker", "rm", "-f", f"ab-mcp-{first.sandbox_id}-notes")
    assert launcher.get(first.sandbox_id) is None
    again = launcher.create(tenant(world), "exec-15", str(world["notes"]))
    assert again.token != first.token  # a fresh sandbox: it owned no state
    assert mcp_call(again, "search_notes", {"query": "x"})[1]["ok"] is True
