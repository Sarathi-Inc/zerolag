"""The sandbox launcher (ADR 0010 §3-5, #113).

The only component with the container runtime's socket. For each execution it creates
one sandbox from that run's verified package, and destroys it when the run ends, when
it's been idle too long, or at its maximum lifetime:

* **Verified first.** The package's signature (cosign, against the configured public
  key) and its contents (every file against its index) are checked by digest before
  anything is created. The image is then pulled by that same digest.
* **Its own network.** Each sandbox gets an internal network: no route out, no
  published ports, and no other sandbox on it. Only the gateway and the sandbox's own
  egress proxy join it.
* **Its MCP servers** (#115): each stdio MCP server the package pins runs in its own
  container on the sandbox's network, from its signed image, with the same baseline
  and the same proxy.
* **Its own egress proxy** (§6, #114): Smokescreen, allowing exactly the package's
  catalog egress hosts (never the caller's), over HTTPS, and refusing private, loopback,
  link-local and metadata addresses after DNS resolution. It's the only container on
  both the sandbox's network and the egress network, the one network with a route out.
* **The baseline** (§5): non-root, read-only root filesystem, no capabilities,
  no-new-privileges, Docker's default seccomp profile tightened (never unconfined), CPU,
  memory (no swap), PID and open-file limits, a size-limited noexec tmpfs, no mounts,
  no logs kept.
* **The tier.** The runtime is `runsc` (gVisor) or `runc`. In multi-tenant mode a
  shared kernel (`runc`) is refused unless `accept_shared_kernel` is set.

The launcher keeps no durable state: everything it needs is in the containers' and
networks' labels, so a restarted launcher picks up where it left off, and garbage
collection removes whatever outlived its run.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agent_packaging import Cosign, ImageRef, Registry, verified_package

from .docker import Docker, DockerError

log = logging.getLogger("agent_sandbox.launcher")

LABEL = "dev.agent-builder.sandbox"
PREFIX = "ab-sbx-"
EGRESS_PREFIX = "ab-egr-"
MCP_PREFIX = "ab-mcp-"  # ab-mcp-<sandbox id>-<source>: a stdio MCP server's host (#115)
PORT = 8484
EGRESS_PORT = 4750
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")
_SANDBOX_ID = re.compile(r"^[0-9a-f]{24}$")
_SOURCE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")


class LaunchRefused(Exception):
    """The package isn't verified, or the request isn't acceptable. Nothing was created."""


class TierRefused(Exception):
    """The configured isolation tier isn't available or isn't allowed here."""


class SandboxConflict(Exception):
    """A sandbox already exists for this execution, with a different package."""


class CleanupFailed(Exception):
    pass


@dataclass(frozen=True)
class Limits:
    memory_mb: int = 512
    cpus: float = 1.0
    pids: int = 128
    tmp_mb: int = 64
    open_files: int = 1024


@dataclass(frozen=True)
class LauncherConfig:
    public_key: str  # PEM: packages must be signed by this key
    gateway_container: str  # the gateway's container name, joined to every sandbox network
    gateway_url: str  # how callers reach the gateway, e.g. http://127.0.0.1:8486
    runtime: str = "runsc"
    multi_tenant: bool = True
    accept_shared_kernel: bool = False
    idle_timeout: float = 600.0
    max_lifetime: float = 6 * 3600.0
    start_timeout: float = 60.0
    limits: Limits = field(default_factory=Limits)
    user: str = "1000:1000"
    registry_user: str | None = None
    registry_password: str | None = None
    # The egress proxy (#114): its image, the shared network it reaches out on, and
    # address ranges to refuse beyond the private ones (the platform's public IPs).
    egress_image: str = "agent-builder-egress:dev"
    egress_network: str = "agent-builder-egress"
    egress_deny_ranges: tuple[str, ...] = ()
    # The seccomp profile (JSON). None: the bundled one, Docker's default tightened
    # (scripts/seccomp_profile.py, #116). Never "unconfined".
    seccomp_profile: str | None = None
    # The egress proxy's runtime. runc: it's our platform code (Smokescreen), under the
    # full baseline, and it must resolve DNS, which Docker's embedded resolver can't
    # serve inside gVisor. The sandbox reaches it by address, with no DNS at all.
    egress_runtime: str = "runc"


@dataclass(frozen=True)
class Sandbox:
    sandbox_id: str
    tenant_id: str
    execution_id: str
    package: str
    token: str
    egress: tuple[str, ...]
    endpoint: str  # the gateway's base URL for this sandbox
    created_at: float
    expires_at: float
    mcp: tuple[str, ...] = ()  # the stdio MCP servers in it, by catalog source (#115)

    def public(self) -> dict[str, Any]:
        return {
            "sandbox_id": self.sandbox_id,
            "tenant_id": self.tenant_id,
            "execution_id": self.execution_id,
            "package": self.package,
            "token": self.token,
            "egress": list(self.egress),
            "endpoint": self.endpoint,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "mcp": list(self.mcp),
        }


def _seccomp(profile: str | None) -> str:
    """The profile as compact JSON, checked: it must deny by default."""
    if profile is None:
        from importlib.resources import files

        profile = files("agent_sandbox").joinpath("seccomp.json").read_text()
    data = json.loads(profile)
    if not str(data.get("defaultAction", "")).startswith(("SCMP_ACT_ERRNO", "SCMP_ACT_KILL")):
        raise TierRefused("a seccomp profile must deny what it doesn't allow")
    return json.dumps(data, separators=(",", ":"))


def verify(
    registry: Registry, ref: ImageRef, cosign: Cosign, public_key: str
) -> tuple[tuple[str, ...], dict[str, str]]:
    """The signature, then the contents, then each MCP server image's own signature.
    Returns the package's egress allow-list and its MCP servers. Both backends (Docker,
    Kubernetes) start nothing they haven't verified this way."""
    from agent_packaging import PackagingError, RegistryError, SignatureError

    try:
        opened = verified_package(registry, ref, cosign, public_key)
    except (SignatureError, PackagingError, RegistryError) as exc:
        log.warning("refused package %s: %s", ref, exc)
        raise LaunchRefused(f"the package isn't verified: {exc}") from None
    hosts: set[str] = set()
    for path, data in opened.files.items():
        if path.startswith("agent/catalog/") and path.endswith(".json"):
            hosts.update(json.loads(data).get("egress", []))
    for source, image in opened.mcp_servers.items():
        if not _SOURCE.match(source):
            raise LaunchRefused(f"not an MCP server name: {source!r}")
        try:  # pinned by the package, and signed in its own right
            cosign.verify(ImageRef.parse(image), public_key)
        except (SignatureError, ValueError) as exc:
            log.warning("refused %s's MCP server %s: %s", ref, image, exc)
            raise LaunchRefused(f"{source}'s MCP server image isn't verified: {exc}") from None
    return tuple(sorted(hosts)), dict(opened.mcp_servers)


def sandbox_id(tenant_id: str, execution_id: str) -> str:
    return hashlib.sha256(f"{tenant_id}\0{execution_id}".encode()).hexdigest()[:24]


class Launcher:
    def __init__(
        self,
        config: LauncherConfig,
        *,
        docker: Docker | None = None,
        cosign: Cosign | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.docker = docker or Docker()
        if cosign is None:
            from agent_packaging import tools

            cosign = Cosign(tools.cosign())
        self.cosign = cosign
        self.clock = clock
        self._last_used: dict[str, float] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._check_tier()
        self._seccomp = _seccomp(config.seccomp_profile)
        self._ensure_egress_network()

    # --- the tier ---------------------------------------------------------------------

    def _check_tier(self) -> None:
        registered = self.docker.info().get("Runtimes", {}) or {}
        runtimes = set(registered)
        if self.config.runtime == "runsc" and "runsc" in registered:
            # gVisor ignores a container's seccomp profile unless told to apply it.
            args = registered["runsc"].get("runtimeArgs") or []
            if not any(a.lstrip("-") in ("oci-seccomp", "oci-seccomp=true") for a in args):
                raise TierRefused(
                    "runsc must be registered with --oci-seccomp, or it ignores the sandbox's "
                    "seccomp profile: `runsc install -- --oci-seccomp`"
                )
        if self.config.egress_runtime not in runtimes:
            raise TierRefused(
                f"the egress proxy's runtime '{self.config.egress_runtime}' isn't installed"
            )
        if self.config.runtime not in runtimes:
            raise TierRefused(
                f"the container runtime '{self.config.runtime}' isn't installed "
                f"(available: {sorted(runtimes)})"
            )
        if self.config.runtime != "runsc" and self.config.multi_tenant:
            if not self.config.accept_shared_kernel:
                raise TierRefused(
                    f"'{self.config.runtime}' shares the host kernel between tenants; "
                    "use runsc (gVisor), or record a risk acceptance with accept_shared_kernel"
                )
            log.warning(
                "isolation tier: %s with a shared kernel, multi-tenant, by risk acceptance",
                self.config.runtime,
            )

    # --- lifecycle --------------------------------------------------------------------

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
            existing = self.docker.inspect_container(PREFIX + sid)
            if existing is not None:
                labels = existing["Config"]["Labels"]
                if labels.get(f"{LABEL}.package") != str(ref):
                    raise SandboxConflict(
                        f"execution {execution_id} has a sandbox for another package"
                    )
                if existing["State"].get("Running") and self._helpers_running(sid, labels):
                    self._last_used[sid] = self.clock()
                    return self._sandbox(existing)
                self._remove(sid)  # stopped or crashed: it owns no state, so start again
            egress, mcp = self._verify(ref)
            return self._start(sid, tenant_id, execution_id, ref, egress, mcp)

    def get(self, sid: str) -> Sandbox | None:
        if not _SANDBOX_ID.match(sid):
            return None
        container = self.docker.inspect_container(PREFIX + sid)
        if container is None or not container["State"].get("Running"):
            return None
        if not self._helpers_running(sid, container["Config"]["Labels"]):
            return None
        self._last_used[sid] = self.clock()
        return self._sandbox(container)

    def destroy(self, sid: str) -> None:
        if not _SANDBOX_ID.match(sid):
            raise LaunchRefused("invalid sandbox id")
        with self._lock(sid):
            self._remove(sid)

    def collect(self) -> list[str]:
        """Destroy sandboxes past their idle timeout or lifetime, and orphaned networks."""
        now, removed = self.clock(), []
        # A sandbox is made in steps (network, proxy, container), and another launcher on
        # the same host may be making one right now: what's younger than a start can
        # take is never orphaned or stopped yet.
        grace = self.config.start_timeout + 120.0

        def starting(labels: dict[str, str]) -> bool:
            return now - float(labels.get(f"{LABEL}.created", "0")) < grace

        for container in self.docker.containers(LABEL):
            labels = container.get("Labels", {})
            sid = labels.get(f"{LABEL}.id", "")
            if not _SANDBOX_ID.match(sid):
                continue
            if labels.get(f"{LABEL}.role") in ("egress", "mcp"):
                # A proxy whose sandbox is gone. (A sandbox whose proxy stopped is
                # collected as stopped, below: it can't reach anything.)
                if not starting(labels) and self.docker.inspect_container(PREFIX + sid) is None:
                    self.destroy(sid)
                continue
            last = self._last_used.setdefault(sid, now)  # unknown (a restart): from now
            expired = now >= float(labels.get(f"{LABEL}.expires", "0"))
            idle = now - last >= self.config.idle_timeout
            running = container.get("State") == "running"
            if not running and starting(labels):
                continue  # being started
            stopped = not running or not self._helpers_running(sid, labels)
            if expired or idle or stopped:
                why = "lifetime" if expired else "idle" if idle else "stopped"
                log.info("collecting sandbox %s (%s)", sid, why)
                self.destroy(sid)
                removed.append(sid)
        for network in self.docker.networks(LABEL):
            labels = network.get("Labels", {})
            sid = labels.get(f"{LABEL}.id", "")
            if starting(labels):
                continue
            if _SANDBOX_ID.match(sid) and self.docker.inspect_container(PREFIX + sid) is None:
                with self._lock(sid):
                    self._remove(sid)
        return removed

    # --- internals ---------------------------------------------------------------------

    def _lock(self, sid: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(sid, threading.Lock())

    def _registry(self, host: str) -> Registry:
        return Registry(
            host, username=self.config.registry_user, password=self.config.registry_password
        )

    def _verify(self, ref: ImageRef) -> tuple[tuple[str, ...], dict[str, str]]:
        return verify(self._registry(ref.host), ref, self.cosign, self.config.public_key)

    def _start(
        self,
        sid: str,
        tenant_id: str,
        execution_id: str,
        ref: ImageRef,
        egress: tuple[str, ...],
        mcp: dict[str, str] | None = None,
    ) -> Sandbox:
        mcp = mcp or {}
        now = self.clock()
        labels = {
            LABEL: "1",
            f"{LABEL}.id": sid,
            f"{LABEL}.tenant": tenant_id,
            f"{LABEL}.execution": execution_id,
            f"{LABEL}.package": str(ref),
            f"{LABEL}.egress": ",".join(egress),
            f"{LABEL}.runtime": self.config.runtime,
            f"{LABEL}.created": f"{now:.3f}",
            f"{LABEL}.expires": f"{now + self.config.max_lifetime:.3f}",
            f"{LABEL}.mcp": ",".join(sorted(mcp)),
        }
        sandbox_labels = {**labels, f"{LABEL}.role": "sandbox"}
        auth = None
        if self.config.registry_user:
            auth = {
                "username": self.config.registry_user,
                "password": self.config.registry_password or "",
            }
        try:
            self.docker.pull(str(ref), auth)
            network = PREFIX + sid
            self.docker.create_network(network, labels)
            self.docker.connect(network, self.config.gateway_container)
            proxy = self._start_egress(sid, network, egress, labels)
            token = secrets.token_urlsafe(32)
            for source, image in sorted(mcp.items()):
                self.docker.pull(image, auth)
                name = f"{MCP_PREFIX}{sid}-{source}"
                spec = self._mcp_spec(image, network, token, labels, source, proxy)
                self.docker.create_container(name, spec)
                self.docker.start(name)
            self.docker.create_container(
                network, self._spec(ref, network, token, sandbox_labels, proxy)
            )
            self.docker.start(network)
            self._wait_healthy(network)
            for source in sorted(mcp):
                self._wait_healthy(f"{MCP_PREFIX}{sid}-{source}")
            if not self._egress_running(sid):
                proxy = self.docker.inspect_container(EGRESS_PREFIX + sid) or {}
                state = proxy.get("State", {})
                tail = self.docker.logs(EGRESS_PREFIX + sid)[-600:]
                raise LaunchRefused(
                    f"the sandbox's egress proxy stopped as it started "
                    f"(exit {state.get('ExitCode')}, oom {state.get('OOMKilled')}): {tail}"
                )
        except BaseException:
            self._remove(sid)  # nothing half-made is left behind
            raise
        self._last_used[sid] = now
        log.info("started sandbox %s for %s/%s", sid, tenant_id, execution_id)
        container = self.docker.inspect_container(network)
        if container is None:
            raise LaunchRefused("the sandbox disappeared as it started")
        return self._sandbox(container)

    def _spec(
        self,
        ref: ImageRef,
        network: str,
        token: str,
        labels: dict[str, str],
        proxy: str = f"http://egress:{EGRESS_PORT}",
    ) -> dict[str, Any]:
        limits = self.config.limits
        health = (
            "fetch('http://127.0.0.1:8484/healthz')"
            ".then(r => process.exit(r.ok ? 0 : 1), () => process.exit(1))"
        )
        return {
            "Image": str(ref),
            "User": self.config.user,
            "Env": [
                f"PIECE_RUNTIME_TOKEN={token}",
                "PIECE_RUNTIME_CONCURRENCY=4",
                f"EGRESS_PROXY={proxy}",
            ],
            "Labels": labels,
            "Healthcheck": {
                "Test": ["CMD", "node", "-e", health],
                "Interval": 5_000_000_000,
                "Timeout": 2_000_000_000,
                "Retries": 3,
                "StartPeriod": int(self.config.start_timeout * 1e9),
                "StartInterval": 200_000_000,
            },
            "NetworkingConfig": {"EndpointsConfig": {network: {}}},
            "HostConfig": {
                "NetworkMode": network,
                "Runtime": self.config.runtime,
                "ReadonlyRootfs": True,
                "CapDrop": ["ALL"],
                "SecurityOpt": self._security_opts(),
                "Privileged": False,
                "Memory": limits.memory_mb * 2**20,
                "MemorySwap": limits.memory_mb * 2**20,  # no swap
                "NanoCpus": int(limits.cpus * 1e9),
                "PidsLimit": limits.pids,
                "Ulimits": [
                    {"Name": "nofile", "Soft": limits.open_files, "Hard": limits.open_files}
                ],
                # The sandbox's own /tmp (a path inside it, not ours): noexec, size-limited.
                "Tmpfs": {"/tmp": f"rw,noexec,nosuid,nodev,size={limits.tmp_mb}m"},  # noqa: S108
                "IpcMode": "private",
                "RestartPolicy": {"Name": "no"},
                "LogConfig": {"Type": "none"},  # a piece's output could hold its inputs
                "Binds": [],
                "Mounts": [],
            },
        }

    # --- the egress proxy ----------------------------------------------------------------

    def _ensure_egress_network(self) -> None:
        name = self.config.egress_network
        network = self.docker.inspect_network(name)
        if network is None:
            self.docker.create_egress_network(name, {LABEL + ".egress-network": "1"})
        elif (
            network.get("Internal")
            or (network.get("Options") or {}).get("com.docker.network.bridge.enable_icc") != "false"
        ):
            raise TierRefused(
                f"the egress network '{name}' must be a bridge with inter-container traffic "
                "off, and a route out"
            )

    def _start_egress(
        self, sid: str, network: str, egress: tuple[str, ...], labels: dict[str, str]
    ) -> str:
        """Start the sandbox's proxy. Returns its URL on the sandbox's network."""
        if self.docker.inspect_network(self.config.egress_network) is None:
            self._ensure_egress_network()  # removed since we started
        image = self.config.egress_image
        if not self.docker.image_exists(image):
            self.docker.pull(image)
        name = EGRESS_PREFIX + sid
        self.docker.create_container(name, self._egress_spec(network, egress, labels))
        # The route out, joined before it starts: the proxy listens only on the
        # sandbox's network (its "egress" alias), never on this one.
        self.docker.connect(self.config.egress_network, name)
        self.docker.start(name)
        # By address: a sandbox needs no DNS at all (and gVisor can't use Docker's).
        address = self.docker.inspect_container(name)["NetworkSettings"]["Networks"][network][
            "IPAddress"
        ]
        if not address:
            raise LaunchRefused("the sandbox's egress proxy has no address")
        return f"http://{address}:{EGRESS_PORT}"

    def _egress_spec(
        self, network: str, egress: tuple[str, ...], labels: dict[str, str]
    ) -> dict[str, Any]:
        return {
            "Image": self.config.egress_image,
            "User": "65532:65532",
            "Env": [
                f"EGRESS_ALLOW={','.join(egress)}",
                f"EGRESS_DENY_RANGES={','.join(self.config.egress_deny_ranges)}",
                f"EGRESS_SANDBOX_ID={labels[f'{LABEL}.id']}",
                f"EGRESS_TENANT_ID={labels[f'{LABEL}.tenant']}",
                f"EGRESS_EXECUTION_ID={labels[f'{LABEL}.execution']}",
            ],
            "Labels": {**labels, f"{LABEL}.role": "egress"},
            "NetworkingConfig": {"EndpointsConfig": {network: {"Aliases": ["egress"]}}},
            "HostConfig": {
                "NetworkMode": network,
                "Runtime": self.config.egress_runtime,
                "ReadonlyRootfs": True,
                "CapDrop": ["ALL"],
                "SecurityOpt": self._security_opts(),
                "Privileged": False,
                "Memory": 64 * 2**20,
                "MemorySwap": 64 * 2**20,
                "NanoCpus": 250_000_000,
                "PidsLimit": 64,
                "Ulimits": [{"Name": "nofile", "Soft": 1024, "Hard": 1024}],
                "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=1m"},  # noqa: S108 - its own
                "IpcMode": "private",
                "RestartPolicy": {"Name": "no"},
                # Its log is the egress record: hosts and decisions, never contents.
                "LogConfig": {"Type": "json-file", "Config": {"max-size": "1m", "max-file": "2"}},
                "Binds": [],
                "Mounts": [],
            },
        }

    def _mcp_spec(
        self,
        image: str,
        network: str,
        token: str,
        labels: dict[str, str],
        source: str,
        proxy: str = f"http://egress:{EGRESS_PORT}",
    ) -> dict[str, Any]:
        """A stdio MCP server's host: the sandbox's baseline, its network and proxy."""
        spec = self._spec(ImageRef.parse(image), network, token, labels, proxy)
        spec["Env"] = [
            f"MCP_HOST_TOKEN={token}",
            # The server's HTTP clients go through the sandbox's proxy, which allows
            # its catalog hosts over HTTPS only.
            f"HTTPS_PROXY={proxy}",
            f"https_proxy={proxy}",
            f"HTTP_PROXY={proxy}",
            f"http_proxy={proxy}",
            # Its own loopback (the health check, a server's local helpers) never goes
            # through the proxy, which would refuse it anyway.
            "NO_PROXY=127.0.0.1,localhost",
            "no_proxy=127.0.0.1,localhost",
        ]
        spec["Labels"] = {**labels, f"{LABEL}.role": "mcp", f"{LABEL}.mcp-source": source}
        spec["Healthcheck"] = {
            **spec["Healthcheck"],
            "Test": [
                "CMD",
                "python",
                "-c",
                "import urllib.request; urllib.request.urlopen("
                f"'http://127.0.0.1:{PORT}/healthz', timeout=2)",
            ],
        }
        spec["NetworkingConfig"] = {"EndpointsConfig": {network: {"Aliases": [f"mcp-{source}"]}}}
        return spec

    def _helpers_running(self, sid: str, labels: dict[str, str]) -> bool:
        """The sandbox's proxy and MCP servers: without them it can't do its job."""
        if not self._egress_running(sid):
            return False
        for source in filter(None, labels.get(f"{LABEL}.mcp", "").split(",")):
            server = self.docker.inspect_container(f"{MCP_PREFIX}{sid}-{source}")
            if not (server and server["State"].get("Running")):
                return False
        return True

    def _security_opts(self) -> list[str]:
        return ["no-new-privileges:true", f"seccomp={self._seccomp}"]

    def _egress_running(self, sid: str) -> bool:
        proxy = self.docker.inspect_container(EGRESS_PREFIX + sid)
        return bool(proxy and proxy["State"].get("Running"))

    def _wait_healthy(self, name: str) -> None:
        deadline = time.monotonic() + self.config.start_timeout
        state: dict[str, Any] = {}
        while time.monotonic() < deadline:
            container = self.docker.inspect_container(name)
            state = (container or {}).get("State", {})
            if not state.get("Running"):
                raise LaunchRefused(f"{name} stopped while starting ({state.get('Status')})")
            if state.get("Health", {}).get("Status") == "healthy":
                return
            time.sleep(0.2)
        checks = state.get("Health", {}).get("Log") or [{}]
        last = str(checks[-1].get("Output", "")).strip()[-300:]
        raise LaunchRefused(f"{name} didn't become healthy in time: {last}")

    def _sandbox(self, container: dict[str, Any]) -> Sandbox:
        labels = container["Config"]["Labels"]
        env = dict(e.split("=", 1) for e in container["Config"]["Env"] if "=" in e)
        sid = labels[f"{LABEL}.id"]
        return Sandbox(
            sandbox_id=sid,
            tenant_id=labels[f"{LABEL}.tenant"],
            execution_id=labels[f"{LABEL}.execution"],
            package=labels[f"{LABEL}.package"],
            token=env["PIECE_RUNTIME_TOKEN"],
            egress=tuple(h for h in labels[f"{LABEL}.egress"].split(",") if h),
            endpoint=f"{self.config.gateway_url.rstrip('/')}/sandboxes/{sid}",
            created_at=float(labels[f"{LABEL}.created"]),
            expires_at=float(labels[f"{LABEL}.expires"]),
            mcp=tuple(m for m in labels.get(f"{LABEL}.mcp", "").split(",") if m),
        )

    def _mcp_containers(self, sid: str) -> list[str]:
        """The sandbox's MCP server containers, by name (whatever its labels list)."""
        found = self.docker.containers(f"{LABEL}.id={sid}")
        return [
            c["Names"][0].lstrip("/")
            for c in found
            if c.get("Labels", {}).get(f"{LABEL}.role") == "mcp"
        ]

    def _remove(self, sid: str) -> None:
        name, proxy = PREFIX + sid, EGRESS_PREFIX + sid
        servers = self._mcp_containers(sid)
        try:
            self.docker.remove_container(name)
            for server in servers:
                self.docker.remove_container(server)
            self.docker.remove_container(proxy)
            network = self.docker.inspect_network(name)
            if network is not None:
                # The gateway, and anything else left on it (a gateway from a launcher
                # that has since been replaced, say): the network is the sandbox's alone.
                for member in (network.get("Containers") or {}).values():
                    self.docker.disconnect(name, member.get("Name"))
                self.docker.remove_network(name)
        except DockerError as exc:
            raise CleanupFailed(f"sandbox {sid}: {exc}") from None
        # Verified: nothing of it is left.
        if (
            self.docker.inspect_container(name) is not None
            or self.docker.inspect_container(proxy) is not None
            or self._mcp_containers(sid)
            or self.docker.inspect_network(name)
        ):
            raise CleanupFailed(f"sandbox {sid} is still there after removal")
        self._last_used.pop(sid, None)
        log.info("removed sandbox %s", sid)
