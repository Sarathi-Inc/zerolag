"""The launcher's Kubernetes backend (ADR 0017 §3, #232), against a fake API: what a
sandbox is made of, who may reach it and what it may reach, that nothing half-made is
left, collection, and the isolation self-test. tests/test_kind.py runs it on a cluster.
"""

import json

import pytest

from agent_sandbox import kubernetes as k8s
from agent_sandbox.kube import KubeError
from agent_sandbox.kubernetes import (
    EGR,
    L_ID,
    L_ROLE,
    SBX,
    KubeLauncherConfig,
    KubernetesLauncher,
)
from agent_sandbox.launcher import CleanupFailed, LaunchRefused, SandboxConflict, TierRefused

PACKAGE = "registry.example/acme/agent@sha256:" + "a" * 64
OTHER = "registry.example/acme/agent@sha256:" + "b" * 64


class FakeKube:
    """Resources by path; list by label selector; the Agent Sandbox controller makes a
    Sandbox's pod; pods become Ready with an address unless told otherwise."""

    def __init__(self):
        self.objects: dict[str, dict] = {}
        self.runtime_classes = {"gvisor"}
        self.never_ready: set[str] = set()
        self.logs: dict[str, str] = {}
        self.created: list[str] = []
        self.ips = iter(f"10.0.0.{i}" for i in range(2, 250))

    def _collection(self, path):
        return path.rsplit("/", 1)[0]

    def get(self, path):
        if path.startswith("/apis/node.k8s.io/v1/runtimeclasses/"):
            return {"metadata": {}} if path.rsplit("/", 1)[1] in self.runtime_classes else None
        return self.objects.get(path)

    def create(self, path, obj):
        name = obj["metadata"]["name"]
        key = f"{path}/{name}"
        if key in self.objects:
            raise KubeError(409, f"{name} exists")
        obj = json.loads(json.dumps(obj))
        self.objects[key] = obj
        self.created.append(f"{obj['kind']}/{name}")
        if obj["kind"] == "Sandbox":  # the controller: a pod of the same name
            pod = {
                "kind": "Pod",
                "metadata": {
                    "name": name,
                    "labels": obj["spec"]["podTemplate"]["metadata"]["labels"],
                },
                "spec": obj["spec"]["podTemplate"]["spec"],
            }
            ns_pods = path.replace("/apis/agents.x-k8s.io/v1beta1", "/api/v1").replace(
                "/sandboxes", "/pods"
            )
            self.objects[f"{ns_pods}/{name}"] = pod
            self._schedule(pod)
        elif obj["kind"] == "Pod":
            self._schedule(obj)
        return obj

    def _schedule(self, pod):
        name = pod["metadata"]["name"]
        if name in self.never_ready:
            pod["status"] = {"phase": "Pending", "containerStatuses": [
                {"state": {"waiting": {"reason": "ContainerCreating"}}}]}  # fmt: skip
        else:
            pod["status"] = {"phase": "Running", "podIP": next(self.ips),
                             "conditions": [{"type": "Ready", "status": "True"}]}  # fmt: skip
        if name in self.logs:
            pod["status"]["phase"] = "Succeeded"

    def delete(self, path):
        obj = self.objects.pop(path, None)
        if obj and obj["kind"] == "Sandbox":  # the controller removes its pod
            pods = path.replace("/apis/agents.x-k8s.io/v1beta1", "/api/v1").replace(
                "/sandboxes", "/pods"
            )
            self.objects.pop(pods, None)

    def list(self, path, selector):
        wanted = dict(s.split("=", 1) for s in selector.split(","))
        return [
            o for key, o in self.objects.items()
            if self._collection(key) == path
            and all(o["metadata"].get("labels", {}).get(k) == v for k, v in wanted.items())
        ]  # fmt: skip

    def log(self, namespace, pod, *, tail=200):
        return self.logs.get(pod, "")


class Clock:
    def __init__(self):
        self.now = 2_000_000_000.0

    def __call__(self):
        return self.now


def config(**kw):
    base = dict(
        public_key="KEY",
        namespace="agent-sandboxes",
        gateway_url="http://ab-sandbox-gateway.agent-builder:8486",
        gateway_namespace="agent-builder",
        gateway_selector={"app.kubernetes.io/component": "sandbox-gateway"},
        egress_image="egress:1",
        egress_deny_ranges=("203.0.113.0/24",),
        start_timeout=2.0,
    )
    return KubeLauncherConfig(**{**base, **kw})


@pytest.fixture
def world(monkeypatch):
    verified = []

    def verify(registry, ref, cosign, key):
        verified.append(str(ref))
        if "bad" in str(ref):
            raise LaunchRefused("the package isn't verified: bad signature")
        return ("api.github.com", "hooks.slack.com"), {}

    monkeypatch.setattr(k8s, "verify", verify)
    kube, clock = FakeKube(), Clock()
    launcher = KubernetesLauncher(config(), kube=kube, cosign=object(), clock=clock,
                                  sleep=lambda s: None)  # fmt: skip
    return {"kube": kube, "launcher": launcher, "clock": clock, "verified": verified}


def pod_of(world, name):
    return world["kube"].objects[f"/api/v1/namespaces/agent-sandboxes/pods/{name}"]


def policy(world, name):
    return world["kube"].objects[
        f"/apis/networking.k8s.io/v1/namespaces/agent-sandboxes/networkpolicies/{name}"
    ]["spec"]


def test_the_tier_is_checked_before_anything():
    kube = FakeKube()
    kube.runtime_classes = set()
    with pytest.raises(TierRefused, match="RuntimeClass 'gvisor' isn't installed"):
        KubernetesLauncher(config(), kube=kube, cosign=object())
    with pytest.raises(TierRefused, match="shared between tenants"):
        KubernetesLauncher(config(runtime_class=None), kube=kube, cosign=object())
    KubernetesLauncher(config(runtime_class=None, accept_shared_kernel=True), kube=kube,
                       cosign=object())  # a recorded risk acceptance  # fmt: skip
    KubernetesLauncher(config(runtime_class=None, multi_tenant=False), kube=kube, cosign=object())


def test_a_sandbox_is_a_gvisor_pod_under_the_baseline(world):
    sandbox = world["launcher"].create("acme", "exec_1", PACKAGE)
    assert world["verified"] == [PACKAGE]
    # Policies before anything runs; then the proxy; then the sandbox.
    assert world["kube"].created == [
        f"NetworkPolicy/{SBX}{sandbox.sandbox_id}", f"NetworkPolicy/{EGR}{sandbox.sandbox_id}",
        f"Pod/{EGR}{sandbox.sandbox_id}", f"Sandbox/{SBX}{sandbox.sandbox_id}",
    ]  # fmt: skip
    pod = pod_of(world, SBX + sandbox.sandbox_id)["spec"]
    assert pod["runtimeClassName"] == "gvisor"
    assert pod["automountServiceAccountToken"] is False and pod["enableServiceLinks"] is False
    assert pod["dnsPolicy"] == "None"  # no names: its proxy is an address
    assert pod["securityContext"]["runAsNonRoot"] and pod["securityContext"]["runAsUser"] == 1000
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert pod["restartPolicy"] == "Never"
    [c] = pod["containers"]
    assert c["image"] == PACKAGE
    assert c["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "privileged": False,
        "capabilities": {"drop": ["ALL"]},
    }
    assert c["resources"]["limits"] == {
        "cpu": "1.0",
        "memory": "512Mi",
        "ephemeral-storage": "128Mi",
    }
    env = {e["name"]: e["value"] for e in c["env"]}
    proxy_ip = pod_of(world, EGR + sandbox.sandbox_id)["status"]["podIP"]
    assert env["EGRESS_PROXY"] == f"http://{proxy_ip}:4750"
    assert env["PIECE_RUNTIME_TOKEN"] == sandbox.token and len(sandbox.token) > 30
    item = world["kube"].objects[
        f"/apis/agents.x-k8s.io/v1beta1/namespaces/agent-sandboxes/sandboxes/{SBX}{sandbox.sandbox_id}"
    ]
    assert item["spec"]["shutdownPolicy"] == "Delete"  # the controller ends it, launcher or not
    assert item["spec"]["shutdownTime"] == "2033-05-18T09:33:20Z"  # created + 6 h
    assert (
        sandbox.endpoint
        == f"http://ab-sandbox-gateway.agent-builder:8486/sandboxes/{sandbox.sandbox_id}"
    )
    assert sandbox.egress == ("api.github.com", "hooks.slack.com")


def test_only_the_gateway_reaches_a_sandbox_and_it_reaches_only_its_proxy(world):
    sid = world["launcher"].create("acme", "exec_1", PACKAGE).sandbox_id
    sbx = policy(world, SBX + sid)
    assert sbx["policyTypes"] == ["Ingress", "Egress"]
    [ingress] = sbx["ingress"]
    assert ingress["from"] == [{
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "agent-builder"}},
        "podSelector": {"matchLabels": {"app.kubernetes.io/component": "sandbox-gateway"}},
    }]  # fmt: skip
    assert ingress["ports"] == [{"protocol": "TCP", "port": 8484}]
    [egress] = sbx["egress"]
    assert egress["to"] == [{"podSelector": {"matchLabels": {L_ID: sid, L_ROLE: "egress"}}}]
    assert egress["ports"] == [{"protocol": "TCP", "port": 4750}]
    proxy = policy(world, EGR + sid)
    assert proxy["ingress"][0]["ports"] == [{"protocol": "TCP", "port": 4750}]
    dns, public = proxy["egress"]
    assert dns["to"][0]["podSelector"] == {"matchLabels": {"k8s-app": "kube-dns"}}
    block = public["to"][0]["ipBlock"]
    assert block["cidr"] == "0.0.0.0/0" and public["ports"] == [{"protocol": "TCP", "port": 443}]
    for private in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
                    "127.0.0.0/8", "100.64.0.0/10", "203.0.113.0/24"):  # fmt: skip
        assert private in block["except"], private
    egr = pod_of(world, EGR + sid)["spec"]
    assert "runtimeClassName" not in egr  # runc: our code, and it must resolve names
    assert egr["containers"][0]["volumeMounts"] == [{"name": "tmp", "mountPath": "/tmp"}]  # noqa: S108
    assert egr["volumes"][0]["emptyDir"]["sizeLimit"] == "1Mi"  # its allow-list, written at start
    listen = next(e for e in egr["containers"][0]["env"] if e["name"] == "EGRESS_LISTEN")
    assert listen["valueFrom"] == {"fieldRef": {"fieldPath": "status.podIP"}}


def test_an_unverified_package_starts_nothing(world):
    with pytest.raises(LaunchRefused, match="isn't verified"):
        world["launcher"].create("acme", "exec_1", "registry.example/bad@sha256:" + "c" * 64)
    assert world["kube"].objects == {}
    for bad in ("registry.example/acme/agent:latest", "not a ref"):
        with pytest.raises(LaunchRefused):
            world["launcher"].create("acme", "exec_1", bad)
    with pytest.raises(LaunchRefused, match="invalid tenant_id"):
        world["launcher"].create("acme corp!", "exec_1", PACKAGE)


def test_one_sandbox_per_execution(world):
    first = world["launcher"].create("acme", "exec_1", PACKAGE)
    again = world["launcher"].create("acme", "exec_1", PACKAGE)
    assert again.sandbox_id == first.sandbox_id and again.token == first.token
    with pytest.raises(SandboxConflict):
        world["launcher"].create("acme", "exec_1", OTHER)
    assert world["launcher"].get(first.sandbox_id).sandbox_id == first.sandbox_id
    assert world["launcher"].get("0" * 24) is None and world["launcher"].get("../x") is None


def test_a_sandbox_that_never_starts_leaves_nothing(world):
    from agent_sandbox.launcher import sandbox_id

    world["kube"].never_ready.add(SBX + sandbox_id("acme", "exec_1"))
    with pytest.raises(LaunchRefused, match="didn't become ready"):
        world["launcher"].create("acme", "exec_1", PACKAGE)
    assert world["kube"].objects == {}  # policies, proxy and sandbox all gone


def test_a_broken_proxy_means_no_sandbox(world):
    sid = world["launcher"].create("acme", "exec_1", PACKAGE).sandbox_id
    pod_of(world, EGR + sid)["status"]["phase"] = "Failed"
    assert world["launcher"].get(sid) is None  # it couldn't reach anything


def test_destroying_and_collecting(world):
    launcher, clock = world["launcher"], world["clock"]
    a = launcher.create("acme", "exec_a", PACKAGE).sandbox_id
    b = launcher.create("acme", "exec_b", PACKAGE).sandbox_id
    c = launcher.create("acme", "exec_c", PACKAGE).sandbox_id
    launcher.destroy(a)
    assert not [k for k in world["kube"].objects if a in k]
    clock.now += 300
    assert launcher.collect() == []  # within the start grace
    launcher.get(b)  # b is in use
    clock.now += 500  # c idle: 800 s since use > 600
    assert launcher.collect() == [c]
    pod_of(world, SBX + b)["status"]["phase"] = "Failed"
    assert launcher.collect() == [b]  # broken
    # Leftovers of a sandbox that's gone: collected too.
    d = launcher.create("acme", "exec_d", PACKAGE).sandbox_id
    world["kube"].objects.pop(
        f"/apis/agents.x-k8s.io/v1beta1/namespaces/agent-sandboxes/sandboxes/{SBX}{d}"
    )
    launcher.collect()
    assert not [k for k in world["kube"].objects if d in k]
    with pytest.raises(LaunchRefused):
        launcher.destroy("not-an-id")


def test_a_sandbox_past_its_lifetime_is_collected(world):
    launcher, clock = world["launcher"], world["clock"]
    sid = launcher.create("acme", "exec_1", PACKAGE).sandbox_id
    for _ in range(80):  # in use all along, but 6 h is the limit
        clock.now += 300
        launcher.get(sid)
    assert sid in launcher.collect()


def test_mcp_servers_run_as_sandboxes_of_their_own(world, monkeypatch):
    monkeypatch.setattr(
        k8s, "verify", lambda *a: ((), {"notes": "registry.example/mcp@sha256:" + "d" * 64})
    )
    sandbox = world["launcher"].create("acme", "exec_1", PACKAGE)
    assert sandbox.mcp == ("notes",)
    mcp = pod_of(world, f"ab-mcp-{sandbox.sandbox_id}-notes")
    assert (
        mcp["metadata"]["labels"][L_ROLE] == "mcp" and mcp["spec"]["runtimeClassName"] == "gvisor"
    )
    env = {e["name"]: e["value"] for e in mcp["spec"]["containers"][0]["env"]}
    assert env["HTTPS_PROXY"].endswith(":4750") and env["MCP_HOST_TOKEN"] == sandbox.token
    mcp["status"]["phase"] = "Failed"
    assert world["launcher"].get(sandbox.sandbox_id) is None  # it needs its MCP servers


def test_the_self_test_passes_only_when_every_check_does(world):
    from agent_sandbox.launcher import sandbox_id

    launcher, kube = world["launcher"], world["kube"]
    probe = SBX + sandbox_id("self-test", f"probe-{int(world['clock']())}")
    good = {"checks": {"proxy-reachable": {"ok": True, "detail": "connected"},
                       "blocks-api-server": {"ok": True, "detail": "TimeoutError"},
                       "gvisor-kernel": {"ok": True, "detail": "Linux version 4.4.0 gVisor"}},
            "ok": True}  # fmt: skip
    kube.logs[probe] = "starting\n" + json.dumps(good)
    report = launcher.self_test("probe:1", {"api-server": "10.96.0.1:443"})
    assert report == good
    assert kube.objects == {}  # the probe is cleaned up
    spec = next(s for s in kube.created if s.startswith("Sandbox/"))
    assert spec == f"Sandbox/{probe}"
    leak = {"ok": False, "detail": "10.96.0.1:443: connected"}
    bad = {**good, "checks": {**good["checks"], "blocks-api-server": leak}}
    world["clock"].now += 1
    kube.logs[SBX + sandbox_id("self-test", f"probe-{int(world['clock']())}")] = json.dumps(bad)
    with pytest.raises(TierRefused, match=r"blocks-api-server: 10\.96\.0\.1:443: connected"):
        launcher.self_test("probe:1", {"api-server": "10.96.0.1:443"})
    assert kube.objects == {}


def test_cleanup_that_fails_says_so(world, monkeypatch):
    sid = world["launcher"].create("acme", "exec_1", PACKAGE).sandbox_id

    def refuse(path):
        raise KubeError(403, "forbidden")

    monkeypatch.setattr(world["kube"], "delete", refuse)
    with pytest.raises(CleanupFailed, match="forbidden"):
        world["launcher"].destroy(sid)


def test_the_gateway_finds_only_running_sandbox_pods(world):
    from agent_sandbox.gateway import KubeResolver

    sid = world["launcher"].create("acme", "exec_1", PACKAGE).sandbox_id
    resolve = KubeResolver(world["kube"], "agent-sandboxes")
    assert resolve(SBX + sid) == pod_of(world, SBX + sid)["status"]["podIP"]
    assert resolve(EGR + sid) is None  # the proxy isn't the gateway's to call
    assert resolve(SBX + "0" * 24) is None
    pod_of(world, SBX + sid)["metadata"]["labels"][L_ID] = "f" * 24  # another sandbox's
    assert resolve(SBX + sid) is None
    pod_of(world, SBX + sid)["metadata"]["labels"][L_ID] = sid
    pod_of(world, SBX + sid)["status"]["phase"] = "Pending"
    assert resolve(SBX + sid) is None


def test_the_probe_reports_what_it_reached():
    import contextlib
    import socket
    import threading

    from agent_sandbox.probe import main as probe

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()

    def accept():
        with contextlib.suppress(OSError):  # closed at the end
            for _ in range(3):
                listener.accept()[0].close()

    threading.Thread(target=accept, daemon=True).start()
    port = listener.getsockname()[1]
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    gone = closed.getsockname()[1]
    closed.close()
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = probe([f"--proxy=127.0.0.1:{port}", "--gvisor=0",
                      f"--forbidden=reachable=127.0.0.1:{port}",
                      f"--forbidden=unreachable=127.0.0.1:{gone}"])  # fmt: skip
    report = json.loads(out.getvalue())
    assert report["checks"]["proxy-reachable"]["ok"] is True
    assert report["checks"]["blocks-reachable"]["ok"] is False  # it got through: a failure
    assert report["checks"]["blocks-unreachable"]["ok"] is True
    assert report["ok"] is False and code == 1
    listener.close()


def test_self_test_targets_are_addresses():
    from agent_sandbox.service import resolved

    assert resolved({"local": "localhost:8485", "ip": "10.96.0.1:443"}) in (
        {"local": "127.0.0.1:8485", "ip": "10.96.0.1:443"},
        {"local": "[::1]:8485", "ip": "10.96.0.1:443"},
    )
    with pytest.raises(TierRefused, match="doesn't resolve"):
        resolved({"gateway": "no-such-host.invalid:80"})


def test_the_public_key_setting(monkeypatch, tmp_path):
    from agent_packaging import cosign as cosign_module
    from agent_sandbox.service import public_key_from_env

    pem = "-----BEGIN PUBLIC KEY-----\nkey\n-----END PUBLIC KEY-----\n"
    monkeypatch.setenv("SANDBOX_PUBLIC_KEY", pem)
    assert public_key_from_env() == pem
    (tmp_path / "package.pub").write_text(pem)
    monkeypatch.setenv("SANDBOX_PUBLIC_KEY", str(tmp_path / "package.pub"))
    assert public_key_from_env() == pem
    seen = {}

    def read(value, *, address, token):
        seen.update(value=value, address=address, token=token())
        return pem

    monkeypatch.setattr(cosign_module, "load_public_key", read)
    import agent_packaging

    monkeypatch.setattr(agent_packaging, "load_public_key", read)
    monkeypatch.setenv("SANDBOX_PUBLIC_KEY", "openbao://agent-packages")
    monkeypatch.setenv("OPENBAO_ADDR", "http://openbao:8200")
    monkeypatch.setenv("OPENBAO_TOKEN", "s.verify")
    assert public_key_from_env() == pem
    assert seen == {"value": "openbao://agent-packages", "address": "http://openbao:8200",
                    "token": "s.verify"}  # its own login  # fmt: skip


def test_a_sandbox_waits_behind_its_isolation_gate(world):
    from agent_sandbox.kubernetes import KubernetesLauncher as Launcher

    gated = Launcher(
        config(gate_image="agent-builder-sandbox:1", gate_targets={"api-server": "10.96.0.1:443"}),
        kube=world["kube"], cosign=object(), clock=world["clock"], sleep=lambda s: None,
    )  # fmt: skip
    sid = gated.create("acme", "exec_gate", PACKAGE).sandbox_id
    pod = pod_of(world, SBX + sid)["spec"]
    [gate] = pod["initContainers"]
    proxy = pod_of(world, EGR + sid)["status"]["podIP"]
    assert gate["image"] == "agent-builder-sandbox:1"
    assert gate["command"] == ["python", "-m", "agent_sandbox.probe"]
    assert gate["args"] == [f"--proxy={proxy}:4750", "--gvisor=0", "--timeout=1", "--wait=2",
                            "--forbidden=api-server=10.96.0.1:443"]  # fmt: skip
    assert gate["securityContext"] == pod["containers"][0]["securityContext"]  # the baseline
    ungated = world["launcher"].create("acme", "exec_plain", PACKAGE).sandbox_id
    assert "initContainers" not in pod_of(world, SBX + ungated)["spec"]


def test_the_gate_waits_until_isolation_holds_and_no_longer():
    import contextlib
    import io
    import socket
    import threading
    import time

    from agent_sandbox.probe import main as probe

    proxy, leak = socket.socket(), socket.socket()
    for s in (proxy, leak):
        s.bind(("127.0.0.1", 0))
        s.listen()

    def serve(s):
        with contextlib.suppress(OSError):
            while True:
                s.accept()[0].close()

    for s in (proxy, leak):
        threading.Thread(target=serve, args=(s,), daemon=True).start()
    closed = "127.0.0.1:9"  # nothing listens: standing in for the always-forbidden ones
    args = [
        f"--proxy=127.0.0.1:{proxy.getsockname()[1]}",
        "--gvisor=0",
        "--timeout=0.5",
        f"--forbidden=leak=127.0.0.1:{leak.getsockname()[1]}",
        f"--forbidden=metadata={closed}",
        f"--forbidden=internet-direct={closed}",
    ]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):  # it never holds: fails at its deadline
        started = time.monotonic()
        assert probe([*args, "--wait=1.5"]) == 1
    assert time.monotonic() - started >= 1.5
    threading.Timer(1.0, leak.close).start()  # the policy arrives a second in
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert probe([*args, "--wait=10"]) == 0
    assert json.loads(out.getvalue())["checks"]["blocks-leak"]["ok"] is True
    proxy.close()


def test_with_the_self_test_every_sandbox_is_gated(monkeypatch):
    from agent_sandbox import kube, service
    from agent_sandbox.kubernetes import KubernetesLauncher as Launcher

    tested = []
    monkeypatch.setattr(kube.Kube, "in_cluster", classmethod(lambda cls: FakeKube()))
    monkeypatch.setattr(Launcher, "self_test", lambda self, image, targets: tested.append(self))
    for name, value in {
        "SANDBOX_PUBLIC_KEY": "-----BEGIN PUBLIC KEY-----\nk\n", "SANDBOX_GATEWAY_URL": "http://g",
        "SANDBOX_GATEWAY_NAMESPACE": "agent-builder", "SANDBOX_GATEWAY_SELECTOR": "a=b",
        "SANDBOX_PROBE_IMAGE": "agent-builder-sandbox:1", "KUBERNETES_SERVICE_HOST": "127.0.0.1",
        "KUBERNETES_SERVICE_PORT": "443", "POD_IP": "127.0.0.1", "SANDBOX_MULTI_TENANT": "1",
    }.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    launcher = service.kubernetes_launcher()
    assert tested == [launcher]
    assert launcher.config.gate_image == "agent-builder-sandbox:1"
    assert launcher.config.gate_targets == {
        "api-server": "127.0.0.1:443",
        "launcher": "127.0.0.1:8485",
    }
    monkeypatch.setenv("SANDBOX_MULTI_TENANT", "0")
    monkeypatch.setenv("SANDBOX_SELF_TEST", "0")
    assert service.kubernetes_launcher().config.gate_image is None  # single-tenant, opted out
