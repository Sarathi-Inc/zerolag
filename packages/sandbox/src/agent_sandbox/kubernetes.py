"""The sandbox launcher on Kubernetes (ADR 0017 §3, #232).

The same contract as the Docker launcher (ADR 0010 §3-5): a run's sandbox is made only
from a package verified by digest, one per execution, with its own egress proxy, under
the baseline, destroyed when the run ends, idles or reaches its lifetime; nothing half-
made is left behind; and the launcher keeps no state of its own (labels and annotations
say everything, so a restarted launcher picks up where it left off).

On a cluster, in the sandboxes namespace, a sandbox is:

* **an Agent Sandbox `Sandbox`** (agents.x-k8s.io), whose pod (of the same name) runs
  the package under the RuntimeClass (gVisor in multi-tenant mode), non-root, read-only,
  no capabilities, seccomp RuntimeDefault, no ServiceAccount token, no service links, no
  DNS (it reaches its proxy by address), CPU, memory and ephemeral-storage limits, and a
  size-limited in-memory /tmp. `shutdownTime` is its lifetime: the controller deletes it
  then, even if the launcher is gone.
* **its egress proxy**, a pod (runc: it's our platform code and must resolve names)
  allowing exactly the package's catalog hosts, listening on its own pod address.
* **a pod per stdio MCP server** the package pins (#115), as a `Sandbox` too.
* **two NetworkPolicies:** the sandbox (and its MCP servers) may reach only its proxy,
  and only the sandbox gateway may reach them; the proxy takes only its sandbox's
  traffic and reaches only DNS and public addresses on 443. A namespace-wide default
  deny (the chart's) covers anything else.

The worker reaches a sandbox through the sandbox gateway, as on Docker
(`/sandboxes/<id>/...`); the gateway finds the pod's address in the API.

Before serving, `self_test()` starts a probe sandbox the same way and checks from inside
it that isolation is real (`agent_sandbox.probe`): a cluster that ignores NetworkPolicy,
or a RuntimeClass that isn't gVisor, refuses to start the launcher.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from agent_packaging import Cosign, ImageRef, Registry

from .kube import Kube, KubeError
from .launcher import (
    _ID,
    _SANDBOX_ID,
    EGRESS_PORT,
    PORT,
    CleanupFailed,
    LaunchRefused,
    Limits,
    Sandbox,
    SandboxConflict,
    TierRefused,
    sandbox_id,
    verify,
)

log = logging.getLogger("agent_sandbox.kubernetes")

GROUP = "agent-builder.dev"
L_SANDBOX, L_ID, L_ROLE = f"{GROUP}/sandbox", f"{GROUP}/sandbox-id", f"{GROUP}/role"
A = f"{GROUP}/"  # annotations: tenant, execution, package, egress, created, expires, mcp
SBX, EGR, MCP = "ab-sbx-", "ab-egr-", "ab-mcp-"
SANDBOXES = "agents.x-k8s.io/v1beta1"
# Never reachable from a sandbox's proxy, beyond what Smokescreen refuses after DNS:
# private, loopback, link-local (metadata), carrier-grade NAT and multicast ranges.
PRIVATE = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "224.0.0.0/4",
)


@dataclass(frozen=True)
class KubeLauncherConfig:
    public_key: str  # PEM: packages must be signed by this key
    namespace: str  # where sandboxes run (the chart's agent-sandboxes)
    gateway_url: str  # the sandbox gateway, as the worker reaches it
    gateway_namespace: str  # the platform's namespace, where the gateway runs
    gateway_selector: dict[str, str]  # its pods' labels: the only callers of a sandbox
    runtime_class: str | None = "gvisor"  # None: the cluster's default (runc)
    multi_tenant: bool = True
    accept_shared_kernel: bool = False
    egress_image: str = "agent-builder-egress:dev"
    egress_deny_ranges: tuple[str, ...] = ()  # the cluster's own public addresses, say
    dns_selector: dict[str, str] = field(default_factory=lambda: {"k8s-app": "kube-dns"})
    dns_namespace: str = "kube-system"
    image_pull_secret: str | None = None
    idle_timeout: float = 600.0
    max_lifetime: float = 6 * 3600.0
    start_timeout: float = 120.0
    limits: Limits = field(default_factory=Limits)
    user: int = 1000
    registry_user: str | None = None
    registry_password: str | None = None
    insecure_registries: tuple[str, ...] = ()
    # The isolation gate (#235): an init container (this image's probe) that holds each
    # sandbox's workload until what it mustn't reach (host:port by name) times out and
    # its proxy answers. None: no gate (single-tenant without the self-test).
    gate_image: str | None = None
    gate_targets: dict[str, str] = field(default_factory=dict)


class KubernetesLauncher:
    def __init__(
        self,
        config: KubeLauncherConfig,
        *,
        kube: Kube,
        cosign: Cosign | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config, self.kube, self.clock, self.sleep = config, kube, clock, sleep
        if cosign is None:
            from agent_packaging import tools

            cosign = Cosign(tools.cosign(), insecure_registries=config.insecure_registries)
        self.cosign = cosign
        self._last_used: dict[str, float] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._check_tier()

    # --- paths -----------------------------------------------------------------------

    @property
    def _ns(self) -> str:
        return self.config.namespace

    def _sandboxes(self, name: str = "") -> str:
        return f"/apis/{SANDBOXES}/namespaces/{self._ns}/sandboxes" + (f"/{name}" if name else "")

    def _pods(self, name: str = "") -> str:
        return f"/api/v1/namespaces/{self._ns}/pods" + (f"/{name}" if name else "")

    def _policies(self, name: str = "") -> str:
        base = f"/apis/networking.k8s.io/v1/namespaces/{self._ns}/networkpolicies"
        return base + (f"/{name}" if name else "")

    # --- the tier --------------------------------------------------------------------

    def _check_tier(self) -> None:
        cls = self.config.runtime_class
        if cls is not None:
            if self.kube.get(f"/apis/node.k8s.io/v1/runtimeclasses/{cls}") is None:
                raise TierRefused(f"the RuntimeClass '{cls}' isn't installed in the cluster")
        elif self.config.multi_tenant:
            if not self.config.accept_shared_kernel:
                raise TierRefused(
                    "no RuntimeClass means runc: a kernel shared between tenants; use gVisor "
                    "(runtime_class), or record a risk acceptance with accept_shared_kernel"
                )
            log.warning("isolation tier: runc, multi-tenant, by risk acceptance")

    # --- lifecycle -------------------------------------------------------------------

    def create(self, tenant_id: str, execution_id: str, package: str) -> Sandbox:
        for name, value in (("tenant_id", tenant_id), ("execution_id", execution_id)):
            if not _ID.match(value):
                raise LaunchRefused(f"invalid {name}")
        try:
            ref = ImageRef.parse(package)
        except ValueError as exc:
            raise LaunchRefused(str(exc)) from None
        if ref.digest is None:
            raise LaunchRefused("a package is started by digest only")
        sid = sandbox_id(tenant_id, execution_id)
        with self._lock(sid):
            existing = self.kube.get(self._sandboxes(SBX + sid))
            if existing is not None:
                notes = existing["metadata"].get("annotations", {})
                if notes.get(A + "package") != str(ref):
                    raise SandboxConflict(
                        f"execution {execution_id} has a sandbox for another package"
                    )
                found = self._found(sid)
                if found is not None:
                    self._last_used[sid] = self.clock()
                    return found
                self._remove(sid)  # stopped or broken: it owns no state, so start again
            registry = Registry(
                ref.host,
                username=self.config.registry_user,
                password=self.config.registry_password,
                insecure=ref.host in self.config.insecure_registries,
            )
            egress, mcp = verify(registry, ref, self.cosign, self.config.public_key)
            return self._start(sid, tenant_id, execution_id, ref, egress, mcp)

    def get(self, sid: str) -> Sandbox | None:
        if not _SANDBOX_ID.match(sid):
            return None
        found = self._found(sid)
        if found is not None:
            self._last_used[sid] = self.clock()
        return found

    def destroy(self, sid: str) -> None:
        if not _SANDBOX_ID.match(sid):
            raise LaunchRefused("invalid sandbox id")
        with self._lock(sid):
            self._remove(sid)

    def collect(self) -> list[str]:
        """Destroy sandboxes past their idle timeout or lifetime, broken ones, and what a
        removed sandbox left behind (a proxy, a policy)."""
        now, removed = self.clock(), []
        grace = self.config.start_timeout + 120.0
        seen: set[str] = set()
        for item in self.kube.list(self._sandboxes(), f"{L_SANDBOX}=1,{L_ROLE}=sandbox"):
            labels, notes = item["metadata"]["labels"], item["metadata"].get("annotations", {})
            sid = labels.get(L_ID, "")
            if not _SANDBOX_ID.match(sid):
                continue
            seen.add(sid)
            if now - float(notes.get(A + "created", "0")) < grace:
                continue  # being started
            last = self._last_used.setdefault(sid, now)  # unknown (a restart): from now
            expired = now >= float(notes.get(A + "expires", "0"))
            idle = now - last >= self.config.idle_timeout
            broken = self._found(sid) is None
            if expired or idle or broken:
                why = "lifetime" if expired else "idle" if idle else "not running"
                log.info("collecting sandbox %s (%s)", sid, why)
                self.destroy(sid)
                removed.append(sid)
        # Leftovers of a sandbox that's gone: its proxy, its MCP servers, its policies.
        leftovers = {
            p["metadata"]["labels"].get(L_ID, "")
            for p in self.kube.list(self._pods(), f"{L_SANDBOX}=1")
        } | {
            p["metadata"]["labels"].get(L_ID, "")
            for p in self.kube.list(self._policies(), f"{L_SANDBOX}=1")
        }
        for sid in sorted(leftovers - seen):
            if _SANDBOX_ID.match(sid):
                with self._lock(sid):
                    self._remove(sid)
        return removed

    # --- making one -----------------------------------------------------------------

    def _start(
        self,
        sid: str,
        tenant_id: str,
        execution_id: str,
        ref: ImageRef,
        egress: tuple[str, ...],
        mcp: dict[str, str],
    ) -> Sandbox:
        now = self.clock()
        notes = {
            A + "tenant": tenant_id,
            A + "execution": execution_id,
            A + "package": str(ref),
            A + "egress": ",".join(egress),
            A + "created": f"{now:.3f}",
            A + "expires": f"{now + self.config.max_lifetime:.3f}",
            A + "mcp": ",".join(sorted(mcp)),
            A + "runtime": self.config.runtime_class or "runc",
        }
        token = secrets.token_urlsafe(32)
        try:
            # Policies first: nothing of the sandbox runs a moment without them.
            for policy in self._network_policies(sid):
                self.kube.create(self._policies(), policy)
            self.kube.create(self._pods(), self._egress_pod(sid, egress, tenant_id, execution_id))
            proxy = f"http://{self._wait_pod_ip(EGR + sid)}:{EGRESS_PORT}"
            for source, image in sorted(mcp.items()):
                self.kube.create(
                    self._sandboxes(),
                    self._sandbox_spec(sid, image, token, notes, proxy, role="mcp", source=source),
                )
            self.kube.create(
                self._sandboxes(), self._sandbox_spec(sid, str(ref), token, notes, proxy)
            )
            self._wait_ready(SBX + sid)
            for source in sorted(mcp):
                self._wait_ready(f"{MCP}{sid}-{source}")
        except BaseException:
            try:
                self._remove(sid)  # nothing half-made is left behind
            except CleanupFailed as exc:
                log.error("couldn't clean up after a failed start: %s", exc)
            raise
        self._last_used[sid] = now
        log.info("started sandbox %s for %s/%s", sid, tenant_id, execution_id)
        found = self._found(sid)
        if found is None:
            raise LaunchRefused("the sandbox disappeared as it started")
        return found

    def _labels(self, sid: str, role: str) -> dict[str, str]:
        return {L_SANDBOX: "1", L_ID: sid, L_ROLE: role}

    def _sandbox_spec(
        self,
        sid: str,
        image: str,
        token: str,
        notes: dict[str, str],
        proxy: str,
        *,
        role: str = "sandbox",
        source: str | None = None,
    ) -> dict[str, Any]:
        """An Agent Sandbox: the run's package (or an MCP server's image) under the baseline."""
        limits = self.config.limits
        name = SBX + sid if role == "sandbox" else f"{MCP}{sid}-{source}"
        labels = self._labels(sid, role) | ({f"{GROUP}/mcp-source": source} if source else {})
        if role == "sandbox":
            env = [
                {"name": "PIECE_RUNTIME_TOKEN", "value": token},
                {"name": "PIECE_RUNTIME_CONCURRENCY", "value": "4"},
                {"name": "EGRESS_PROXY", "value": proxy},
            ]
            probe = ["node", "-e",
                     "fetch('http://127.0.0.1:8484/healthz')"
                     ".then(r => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]  # fmt: skip
        else:
            env = (
                [{"name": "MCP_HOST_TOKEN", "value": token}]
                + [
                    {"name": n, "value": proxy}
                    for n in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
                ]
                + [{"name": n, "value": "127.0.0.1,localhost"} for n in ("NO_PROXY", "no_proxy")]
            )
            probe = ["python", "-c",
                     "import urllib.request; urllib.request.urlopen("
                     f"'http://127.0.0.1:{PORT}/healthz', timeout=2)"]  # fmt: skip
        pod: dict[str, Any] = {
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,  # no service addresses in its environment
            "restartPolicy": "Never",
            "dnsPolicy": "None",  # it needs no names: its proxy is an address
            "dnsConfig": {"nameservers": ["127.0.0.1"]},
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": self.config.user,
                "runAsGroup": self.config.user,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "sandbox",
                    "image": image,
                    "imagePullPolicy": "IfNotPresent",
                    "env": env,
                    "ports": [{"name": "runtime", "containerPort": PORT}],
                    "readinessProbe": {"exec": {"command": probe}, "periodSeconds": 2},
                    "resources": {
                        "limits": {
                            "cpu": str(limits.cpus),
                            "memory": f"{limits.memory_mb}Mi",
                            "ephemeral-storage": f"{limits.tmp_mb * 2}Mi",
                        },
                        "requests": {"cpu": "50m", "memory": f"{min(128, limits.memory_mb)}Mi"},
                    },
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "privileged": False,
                        "capabilities": {"drop": ["ALL"]},
                    },
                    "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}],  # noqa: S108
                }
            ],
            "volumes": [
                {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": f"{limits.tmp_mb}Mi"}}
            ],
        }
        if self.config.runtime_class:
            pod["runtimeClassName"] = self.config.runtime_class
        if self.config.gate_image:
            pod["initContainers"] = [self._gate(proxy, pod["containers"][0]["securityContext"])]
        if self.config.image_pull_secret:
            pod["imagePullSecrets"] = [{"name": self.config.image_pull_secret}]
        return {
            "apiVersion": SANDBOXES,
            "kind": "Sandbox",
            "metadata": {"name": name, "labels": labels, "annotations": notes},
            "spec": {
                # The controller deletes it at the end of its lifetime, launcher or not.
                "shutdownTime": datetime.fromtimestamp(float(notes[A + "expires"]), UTC).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                "shutdownPolicy": "Delete",
                "failedPodPolicy": "Retain",  # a crashed sandbox isn't restarted: it's replaced
                "podTemplate": {"metadata": {"labels": labels}, "spec": pod},
            },
        }

    def _gate(self, proxy: str, security: dict[str, Any]) -> dict[str, Any]:
        """Nothing of the package runs until its isolation is in force (agent_sandbox.probe):
        a CNI may let a new pod's first connections through before applying its policies."""
        return {
            "name": "isolation-gate",
            "image": self.config.gate_image,
            "imagePullPolicy": "IfNotPresent",
            "command": ["python", "-m", "agent_sandbox.probe"],
            "args": [
                f"--proxy={proxy.removeprefix('http://')}",
                "--gvisor=0",
                "--timeout=1",
                f"--wait={self.config.start_timeout:.0f}",
                *(f"--forbidden={n}={t}" for n, t in sorted(self.config.gate_targets.items())),
            ],
            "resources": {
                "limits": {"cpu": "250m", "memory": "128Mi"},
                "requests": {"cpu": "10m", "memory": "32Mi"},
            },
            "securityContext": dict(security),
        }

    def _egress_pod(
        self, sid: str, egress: tuple[str, ...], tenant_id: str, execution_id: str
    ) -> dict[str, Any]:
        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": EGR + sid,
                "labels": self._labels(sid, "egress"),
                "annotations": {A + "tenant": tenant_id, A + "execution": execution_id},
            },
            "spec": {
                "automountServiceAccountToken": False,
                "enableServiceLinks": False,
                "restartPolicy": "Never",
                "securityContext": {
                    "runAsNonRoot": True,
                    "runAsUser": 65532,
                    "runAsGroup": 65532,
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "containers": [
                    {
                        "name": "egress",
                        "image": self.config.egress_image,
                        "imagePullPolicy": "IfNotPresent",
                        "env": [
                            {"name": "EGRESS_ALLOW", "value": ",".join(egress)},
                            {
                                "name": "EGRESS_DENY_RANGES",
                                "value": ",".join(self.config.egress_deny_ranges),
                            },
                            {"name": "EGRESS_SANDBOX_ID", "value": sid},
                            {"name": "EGRESS_TENANT_ID", "value": tenant_id},
                            {"name": "EGRESS_EXECUTION_ID", "value": execution_id},
                            # It listens on its own pod address, nowhere else.
                            {
                                "name": "EGRESS_LISTEN",
                                "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}},
                            },
                        ],
                        "ports": [{"name": "proxy", "containerPort": EGRESS_PORT}],
                        "readinessProbe": {"tcpSocket": {"port": EGRESS_PORT}, "periodSeconds": 2},
                        "resources": {
                            "limits": {"cpu": "250m", "memory": "64Mi"},
                            "requests": {"cpu": "10m", "memory": "32Mi"},
                        },
                        "securityContext": {
                            "allowPrivilegeEscalation": False,
                            "readOnlyRootFilesystem": True,
                            "privileged": False,
                            "capabilities": {"drop": ["ALL"]},
                        },
                        # It writes its allow-list here as it starts (as on Docker: a tmpfs).
                        "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}],  # noqa: S108
                    }
                ],
                "volumes": [{"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "1Mi"}}],
            },
        }

    def _network_policies(self, sid: str) -> list[dict[str, Any]]:
        """Who reaches the sandbox, and what it reaches: its proxy, and nothing else."""
        mine = {L_ID: sid}
        workload = {
            "matchLabels": mine,
            "matchExpressions": [{"key": L_ROLE, "operator": "In", "values": ["sandbox", "mcp"]}],
        }
        proxy = {"matchLabels": mine | {L_ROLE: "egress"}}
        gateway = {
            "namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": self.config.gateway_namespace}
            },
            "podSelector": {"matchLabels": self.config.gateway_selector},
        }
        dns = {
            "namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": self.config.dns_namespace}
            },
            "podSelector": {"matchLabels": self.config.dns_selector},
        }
        public = {
            "ipBlock": {
                "cidr": "0.0.0.0/0",
                "except": sorted(set(PRIVATE) | set(self.config.egress_deny_ranges)),
            }
        }
        return [
            self._policy(
                SBX + sid, sid, workload,
                ingress=[{"from": [gateway], "ports": [{"protocol": "TCP", "port": PORT}]}],
                egress=[{"to": [{"podSelector": proxy}],
                         "ports": [{"protocol": "TCP", "port": EGRESS_PORT}]}],
            ),
            self._policy(
                EGR + sid, sid, proxy,
                ingress=[{"from": [{"podSelector": workload}],
                          "ports": [{"protocol": "TCP", "port": EGRESS_PORT}]}],
                egress=[
                    {"to": [dns], "ports": [{"protocol": "UDP", "port": 53},
                                            {"protocol": "TCP", "port": 53}]},
                    {"to": [public], "ports": [{"protocol": "TCP", "port": 443}]},
                ],
            ),
        ]  # fmt: skip

    def _policy(
        self, name: str, sid: str, selector: dict[str, Any], *, ingress: list, egress: list
    ) -> dict[str, Any]:
        return {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": name, "labels": self._labels(sid, "policy")},
            "spec": {
                "podSelector": selector,
                "policyTypes": ["Ingress", "Egress"],
                "ingress": ingress,
                "egress": egress,
            },
        }

    # --- reading ---------------------------------------------------------------------

    def _ready(self, pod: dict[str, Any] | None) -> bool:
        if not pod or pod.get("status", {}).get("phase") != "Running":
            return False
        conditions = pod["status"].get("conditions") or []
        return any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)

    def _found(self, sid: str) -> Sandbox | None:
        """The sandbox, if it and everything it needs (its proxy, its MCP servers) runs."""
        item = self.kube.get(self._sandboxes(SBX + sid))
        if item is None or not self._ready(self.kube.get(self._pods(SBX + sid))):
            return None
        if not self._ready(self.kube.get(self._pods(EGR + sid))):
            return None
        notes = item["metadata"].get("annotations", {})
        mcp = tuple(m for m in notes.get(A + "mcp", "").split(",") if m)
        if not all(self._ready(self.kube.get(self._pods(f"{MCP}{sid}-{m}"))) for m in mcp):
            return None
        env = item["spec"]["podTemplate"]["spec"]["containers"][0]["env"]
        token = next(e["value"] for e in env if e["name"] == "PIECE_RUNTIME_TOKEN")
        return Sandbox(
            sandbox_id=sid,
            tenant_id=notes[A + "tenant"],
            execution_id=notes[A + "execution"],
            package=notes[A + "package"],
            token=token,
            egress=tuple(h for h in notes.get(A + "egress", "").split(",") if h),
            endpoint=f"{self.config.gateway_url.rstrip('/')}/sandboxes/{sid}",
            created_at=float(notes[A + "created"]),
            expires_at=float(notes[A + "expires"]),
            mcp=mcp,
        )

    def _wait_pod_ip(self, name: str) -> str:
        deadline = time.monotonic() + self.config.start_timeout
        while time.monotonic() < deadline:
            pod = self.kube.get(self._pods(name))
            if self._ready(pod) and pod["status"].get("podIP"):  # type: ignore[index]
                return pod["status"]["podIP"]  # type: ignore[index]
            if pod and pod.get("status", {}).get("phase") in ("Failed", "Succeeded"):
                raise LaunchRefused(f"{name} stopped while starting")
            self.sleep(0.5)
        raise LaunchRefused(f"{name} didn't become ready in time")

    def _wait_ready(self, name: str) -> None:
        deadline = time.monotonic() + self.config.start_timeout
        reason = "not scheduled"
        while time.monotonic() < deadline:
            pod = self.kube.get(self._pods(name))
            if self._ready(pod):
                return
            status = (pod or {}).get("status", {})
            if status.get("phase") in ("Failed", "Succeeded"):
                raise LaunchRefused(f"{name} stopped while starting ({status.get('phase')})")
            waiting = [
                c.get("state", {}).get("waiting", {}).get("reason")
                for c in status.get("containerStatuses") or []
            ]
            if any(w in ("ErrImagePull", "ImagePullBackOff", "InvalidImageName") for w in waiting):
                raise LaunchRefused(
                    f"{name}: its image can't be pulled ({', '.join(filter(None, waiting))})"
                )
            reason = ", ".join(filter(None, waiting)) or status.get("phase") or reason
            self.sleep(0.5)
        raise LaunchRefused(f"{name} didn't become ready in time ({reason})")

    # --- removing --------------------------------------------------------------------

    def _lock(self, sid: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(sid, threading.Lock())

    def _remove(self, sid: str) -> None:
        sandboxes = self.kube.list(self._sandboxes(), f"{L_ID}={sid}")
        try:
            for item in sandboxes:
                self.kube.delete(self._sandboxes(item["metadata"]["name"]))
            self.kube.delete(self._pods(EGR + sid))
            for pod in self.kube.list(self._pods(), f"{L_ID}={sid}"):
                self.kube.delete(self._pods(pod["metadata"]["name"]))  # what the controller left
            # Policies last: the pods they guard are going first.
            for name in (SBX + sid, EGR + sid):
                self.kube.delete(self._policies(name))
        except KubeError as exc:
            raise CleanupFailed(f"sandbox {sid}: {exc}") from None
        # Verified gone (pods finish terminating; the policies stay until they have).
        deadline = time.monotonic() + 60.0
        while True:
            left = self.kube.list(self._sandboxes(), f"{L_ID}={sid}") + self.kube.list(
                self._pods(), f"{L_ID}={sid}"
            )
            if not left:
                break
            if time.monotonic() > deadline:
                names = [i["metadata"]["name"] for i in left]
                raise CleanupFailed(f"sandbox {sid} is still there after removal: {names}")
            self.sleep(0.5)
        self._last_used.pop(sid, None)
        log.info("removed sandbox %s", sid)

    # --- the self-test ---------------------------------------------------------------

    def self_test(self, probe_image: str, targets: dict[str, str]) -> dict[str, Any]:
        """Start a probe sandbox exactly as a run's (its policies, its proxy, its runtime)
        and check isolation from inside it (agent_sandbox.probe). `targets` are what it
        must NOT reach, as host:port: the API server, the gateway, the launcher itself.
        Raises TierRefused, with what failed, unless every check passes."""
        sid = sandbox_id("self-test", f"probe-{int(self.clock())}")
        now = self.clock()
        notes = {
            A + "tenant": "self-test", A + "execution": "probe", A + "package": probe_image,
            A + "egress": "", A + "created": f"{now:.3f}",
            A + "expires": f"{now + 600:.3f}", A + "mcp": "", A + "probe": "1",
        }  # fmt: skip
        try:
            for policy in self._network_policies(sid):
                self.kube.create(self._policies(), policy)
            self.kube.create(self._pods(), self._egress_pod(sid, (), "self-test", "probe"))
            proxy_ip = self._wait_pod_ip(EGR + sid)
            spec = self._sandbox_spec(
                sid, probe_image, "probe", notes, f"http://{proxy_ip}:{EGRESS_PORT}"
            )
            container = spec["spec"]["podTemplate"]["spec"]["containers"][0]
            container["command"] = ["python", "-m", "agent_sandbox.probe"]
            container["args"] = [
                f"--proxy={proxy_ip}:{EGRESS_PORT}",
                f"--gvisor={'1' if self.config.runtime_class else '0'}",
                *(f"--forbidden={name}={target}" for name, target in sorted(targets.items())),
            ]
            container.pop("readinessProbe")
            spec["spec"]["podTemplate"]["spec"]["restartPolicy"] = "Never"
            self.kube.create(self._sandboxes(), spec)
            report = self._probe_report(SBX + sid)
        finally:
            try:
                self._remove(sid)
            except CleanupFailed as exc:
                log.error("the self-test's probe wasn't cleaned up: %s", exc)
        failed = [name for name, check in report["checks"].items() if not check["ok"]]
        if failed:
            raise TierRefused(
                "isolation self-test failed: "
                + "; ".join(f"{n}: {report['checks'][n]['detail']}" for n in failed)
            )
        log.info("isolation self-test passed: %s", json.dumps(report["checks"]))
        return report

    def _probe_report(self, name: str) -> dict[str, Any]:
        deadline = time.monotonic() + self.config.start_timeout
        while time.monotonic() < deadline:
            pod = self.kube.get(self._pods(name))
            phase = (pod or {}).get("status", {}).get("phase")
            if phase in ("Succeeded", "Failed"):
                text = self.kube.log(self._ns, name)
                for line in reversed(text.splitlines()):
                    if line.startswith("{"):
                        return json.loads(line)
                raise TierRefused(f"the isolation probe gave no report ({phase}): {text[-300:]}")
            self.sleep(1.0)
        raise TierRefused("the isolation probe didn't finish in time")
