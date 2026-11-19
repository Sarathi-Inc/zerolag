"""The sandbox launcher and gateway, against a real Docker daemon (ADR 0010, #113).

Needs AGENT_BUILDER_SANDBOX_TESTS=1, Docker, an OCI registry (AGENT_BUILDER_REGISTRY),
OpenBao (AGENT_BUILDER_OPENBAO_ADDR / _TOKEN), cosign, the built pieces, and two
images: the piece runtime (AGENT_BUILDER_SANDBOX_BASE, default
agent-builder-piece-runtime:dev) and the sandbox image (AGENT_BUILDER_SANDBOX_IMAGE,
default agent-builder-sandbox:dev). The tier is runc with a recorded shared-kernel
acceptance, which is what a laptop and a CI runner have.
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
from agent_sandbox.launcher import LABEL, PREFIX
from agent_spec.catalog import load_catalog

ROOT = Path(__file__).resolve().parents[3]
ENABLED = os.environ.get("AGENT_BUILDER_SANDBOX_TESTS") == "1"
pytestmark = pytest.mark.skipif(not ENABLED, reason="set AGENT_BUILDER_SANDBOX_TESTS=1")
REGISTRY = os.environ.get("AGENT_BUILDER_REGISTRY", "")
OPENBAO = os.environ.get("AGENT_BUILDER_OPENBAO_ADDR", "")
OPENBAO_TOKEN = os.environ.get("AGENT_BUILDER_OPENBAO_TOKEN", "")
BASE = os.environ.get("AGENT_BUILDER_SANDBOX_BASE", "agent-builder-piece-runtime:dev")
IMAGE = os.environ.get("AGENT_BUILDER_SANDBOX_IMAGE", "agent-builder-sandbox:dev")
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

    def package(version):
        spec = {**SPEC, "version": version}
        built = build(
            spec,
            catalog=load_catalog(ROOT / "connectors" / "catalog"),
            pieces_lock=ROOT / "connectors" / "pieces.lock",
            pieces_dir=ROOT / "runtime" / "piece-runtime" / "pieces",
            pieces_meta=ROOT / "connectors" / "pieces",
            base=ImageRef.parse(base_tag).at(digest),
            target=ImageRef(REGISTRY, f"{scope}/issue-escalation"),
            registry=registry,
            platform=f"linux/{arch}",
        )
        return push(built, registry)

    signed, other_signed, unsigned = package("1.0.0"), package("1.0.2"), package("1.0.1")
    for ref in (signed, other_signed):
        cosign.sign(ref, key)

    gateway = f"ab-test-gateway-{scope}"
    started = sh("docker", "run", "-d", "--name", gateway, "-p", "127.0.0.1::8486", IMAGE)
    assert started.returncode == 0, started.stderr
    port = sh("docker", "port", gateway, "8486/tcp").stdout.strip().rsplit(":", 1)[1]
    yield {
        "signed": signed,
        "other_signed": other_signed,
        "unsigned": unsigned,
        "public": public,
        "gateway": gateway,
        "gateway_url": f"http://127.0.0.1:{port}",
        "scope": scope,
    }
    for container in Docker().containers(LABEL):
        if container["Labels"].get(f"{LABEL}.tenant", "").startswith(scope):
            sh("docker", "rm", "-f", container["Id"])
            sh("docker", "network", "rm", PREFIX + container["Labels"][f"{LABEL}.id"])
    sh("docker", "rm", "-f", gateway)


@pytest.fixture
def launcher(world):
    clock = Clock()
    config = LauncherConfig(
        public_key=world["public"],
        gateway_container=world["gateway"],
        gateway_url=world["gateway_url"],
        runtime="runc",
        multi_tenant=True,
        accept_shared_kernel=True,
        idle_timeout=600,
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


def exec_in(sandbox, script: str) -> str:
    out = sh("docker", "exec", PREFIX + sandbox.sandbox_id, "node", "-e", script)
    return (out.stdout + out.stderr).strip()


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
    # Allowed by the piece runtime's own guard, but the network has no route out.
    assert status == 200 and result["ok"] is False
    assert "network error" in result["error"]["message"], result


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
    assert host["Memory"] == host["MemorySwap"] == 512 * 2**20
    assert host["PidsLimit"] == 128 and host["NanoCpus"] == 10**9
    assert not host.get("Binds") and not info["Mounts"]
    assert host["LogConfig"]["Type"] == "none"
    assert info["Config"]["User"] == "1000:1000"
    network = Docker().inspect_network(PREFIX + sandbox.sandbox_id)
    assert network["Internal"] is True
    members = {c["Name"] for c in network["Containers"].values()}
    assert members == {PREFIX + sandbox.sandbox_id, world["gateway"]}
    # From inside: not root, no capabilities, nothing writable but a noexec /tmp.
    assert exec_in(sandbox, "console.log(process.getuid())") == "1000"
    caps = exec_in(
        sandbox,
        "console.log(require('fs').readFileSync('/proc/self/status','utf8').match(/CapEff:\\s+(\\w+)/)[1])",
    )
    assert caps == "0000000000000000"
    assert "EROFS" in exec_in(sandbox, "require('fs').writeFileSync('/app/x','x')")
    mounts = exec_in(sandbox, "console.log(require('fs').readFileSync('/proc/mounts','utf8'))")
    tmp = next(line for line in mounts.splitlines() if " /tmp " in line)
    assert "noexec" in tmp and "size=65536k" in tmp


def test_a_sandbox_reaches_nothing(world, launcher):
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
    )
    with pytest.raises(TierRefused, match="shares the host kernel"):
        Launcher(LauncherConfig(**config, runtime="runc", multi_tenant=True))
    Launcher(LauncherConfig(**config, runtime="runc", multi_tenant=False))  # single tenant: fine
    if "runsc" not in Docker().info().get("Runtimes", {}):
        with pytest.raises(TierRefused, match="isn't installed"):
            Launcher(LauncherConfig(**config, runtime="runsc"))
