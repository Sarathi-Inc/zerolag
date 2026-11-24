"""The launcher's HTTP API, for the worker (ADR 0010 §4, #113).

    POST   /v1/sandboxes        {tenant_id, execution_id, package}  -> the sandbox
    GET    /v1/sandboxes/<id>   the sandbox, if it's running (and marks it in use)
    DELETE /v1/sandboxes/<id>   destroy it
    GET    /healthz

Every call needs `Authorization: Bearer $LAUNCHER_TOKEN`. A background thread collects
idle, expired and orphaned sandboxes every SANDBOX_COLLECT_SECONDS.

Settings (environment):
    LAUNCHER_TOKEN                 required
    LAUNCHER_HOST / LAUNCHER_PORT  default 0.0.0.0:8485
    SANDBOX_PUBLIC_KEY             the package signing key's public key: PEM, a file, or
                                   openbao://<transit key> (with OPENBAO_ADDR and a login)
    SANDBOX_RUNTIME                runsc (default) | runc
    SANDBOX_MULTI_TENANT           1 (default) | 0
    SANDBOX_ACCEPT_SHARED_KERNEL   1 to allow runc in multi-tenant mode (a risk acceptance)
    SANDBOX_GATEWAY_CONTAINER      the gateway's container name
    SANDBOX_GATEWAY_URL            how callers reach the gateway
    SANDBOX_IDLE_SECONDS           600;  SANDBOX_MAX_LIFETIME_SECONDS 21600
    SANDBOX_EGRESS_IMAGE           the egress proxy's image (deploy/egress)
    SANDBOX_EGRESS_NETWORK         the network proxies reach out on (agent-builder-egress)
    SANDBOX_EGRESS_DENY_RANGES     CIDRs to refuse beyond the private ranges, comma-separated

On Kubernetes (SANDBOX_BACKEND=kubernetes, ADR 0017 §3, #232), instead of the Docker
settings above:
    SANDBOX_NAMESPACE              where sandboxes run (agent-sandboxes)
    SANDBOX_RUNTIME_CLASS          the RuntimeClass (gvisor); empty: runc
    SANDBOX_GATEWAY_NAMESPACE      the platform's namespace; SANDBOX_GATEWAY_SELECTOR its
                                   pods' labels (k=v,k=v): the only callers of a sandbox
    SANDBOX_IMAGE_PULL_SECRET      for the packages' registry, in SANDBOX_NAMESPACE
    SANDBOX_INSECURE_REGISTRIES    registries reached over plain HTTP (an in-cluster one
                                   without TLS), comma-separated; never by default
    SANDBOX_PROBE_IMAGE            the self-test's image (this one); SANDBOX_SELF_TEST 1
                                   (default in multi-tenant mode) | 0
    SANDBOX_SELF_TEST_TARGETS      name=host:port,... a sandbox must not reach, besides the
                                   API server and this launcher (POD_IP), which are added
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .docker import DockerError
from .kube import KubeError
from .launcher import (
    CleanupFailed,
    Launcher,
    LauncherConfig,
    LaunchRefused,
    SandboxConflict,
    TierRefused,
)

log = logging.getLogger("agent_sandbox.service")
_ONE = re.compile(r"^/v1/sandboxes/(?P<sid>[0-9a-f]{24})$")


def make_handler(launcher: Launcher, token: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "agent-builder-sandbox-launcher"
        sys_version = ""

        def log_message(self, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/healthz":
                return self._json(200, {"ok": True})
            if not self._authorised():
                return
            match = _ONE.match(self.path)
            sandbox = launcher.get(match["sid"]) if match else None
            if sandbox is None:
                return self._json(404, {"error": "no such sandbox"})
            self._json(200, sandbox.public())

        def do_POST(self) -> None:
            if not self._authorised():
                return
            if self.path != "/v1/sandboxes":
                return self._json(404, {"error": "not found"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                sandbox = launcher.create(
                    str(body["tenant_id"]), str(body["execution_id"]), str(body["package"])
                )
            except (ValueError, KeyError, TypeError):
                return self._json(400, {"error": "expected {tenant_id, execution_id, package}"})
            except LaunchRefused as exc:
                return self._json(422, {"error": str(exc), "retryable": False})
            except SandboxConflict as exc:
                return self._json(409, {"error": str(exc), "retryable": False})
            except (DockerError, KubeError, CleanupFailed) as exc:
                log.error("create failed: %s", exc)
                return self._json(
                    503, {"error": "the sandbox couldn't be started", "retryable": True}
                )
            self._json(200, sandbox.public())

        def do_DELETE(self) -> None:
            if not self._authorised():
                return
            match = _ONE.match(self.path)
            if not match:
                return self._json(404, {"error": "not found"})
            try:
                launcher.destroy(match["sid"])
            except (DockerError, KubeError, CleanupFailed) as exc:
                log.error("destroy failed: %s", exc)
                return self._json(503, {"error": "cleanup failed", "retryable": True})
            self._json(200, {"ok": True})

        def _authorised(self) -> bool:
            given = self.headers.get("Authorization", "")
            if hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
                return True
            self._json(401, {"error": "unauthorised"})
            return False

        def _json(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def public_key_from_env() -> str:
    """SANDBOX_PUBLIC_KEY: the PEM, a file holding it, or openbao://<transit key>, read
    with this launcher's OpenBao login (OPENBAO_ADDR, and OPENBAO_K8S_ROLE or a token:
    the agent-packages-verify policy, which can't sign) (#235)."""
    from agent_openbao import token_source
    from agent_packaging import load_public_key

    address = os.environ.get("OPENBAO_ADDR")
    return load_public_key(
        os.environ["SANDBOX_PUBLIC_KEY"], address=address, token=token_source(address=address)
    )


def config_from_env() -> LauncherConfig:
    key = public_key_from_env()
    return LauncherConfig(
        public_key=key,
        gateway_container=os.environ["SANDBOX_GATEWAY_CONTAINER"],
        gateway_url=os.environ["SANDBOX_GATEWAY_URL"],
        runtime=os.environ.get("SANDBOX_RUNTIME", "runsc"),
        multi_tenant=os.environ.get("SANDBOX_MULTI_TENANT", "1") == "1",
        accept_shared_kernel=os.environ.get("SANDBOX_ACCEPT_SHARED_KERNEL") == "1",
        idle_timeout=float(os.environ.get("SANDBOX_IDLE_SECONDS", "600")),
        max_lifetime=float(os.environ.get("SANDBOX_MAX_LIFETIME_SECONDS", "21600")),
        registry_user=os.environ.get("AGENT_BUILDER_REGISTRY_USER"),
        registry_password=os.environ.get("AGENT_BUILDER_REGISTRY_PASSWORD"),
        egress_image=os.environ.get("SANDBOX_EGRESS_IMAGE", "agent-builder-egress:dev"),
        egress_network=os.environ.get("SANDBOX_EGRESS_NETWORK", "agent-builder-egress"),
        egress_runtime=os.environ.get("SANDBOX_EGRESS_RUNTIME", "runc"),
        egress_deny_ranges=tuple(
            r.strip()
            for r in os.environ.get("SANDBOX_EGRESS_DENY_RANGES", "").split(",")
            if r.strip()
        ),
    )


def _pairs(text: str) -> dict[str, str]:
    return dict(p.split("=", 1) for p in text.split(",") if "=" in p)


def kube_config_from_env():  # type: ignore[no-untyped-def]
    from .kubernetes import KubeLauncherConfig

    key = public_key_from_env()

    def listed(name: str) -> tuple[str, ...]:
        return tuple(x.strip() for x in os.environ.get(name, "").split(",") if x.strip())

    return KubeLauncherConfig(
        public_key=key,
        namespace=os.environ.get("SANDBOX_NAMESPACE", "agent-sandboxes"),
        gateway_url=os.environ["SANDBOX_GATEWAY_URL"],
        gateway_namespace=os.environ["SANDBOX_GATEWAY_NAMESPACE"],
        gateway_selector=_pairs(os.environ["SANDBOX_GATEWAY_SELECTOR"]),
        runtime_class=os.environ.get("SANDBOX_RUNTIME_CLASS", "gvisor") or None,
        multi_tenant=os.environ.get("SANDBOX_MULTI_TENANT", "1") == "1",
        accept_shared_kernel=os.environ.get("SANDBOX_ACCEPT_SHARED_KERNEL") == "1",
        egress_image=os.environ.get("SANDBOX_EGRESS_IMAGE", "agent-builder-egress:dev"),
        egress_deny_ranges=listed("SANDBOX_EGRESS_DENY_RANGES"),
        image_pull_secret=os.environ.get("SANDBOX_IMAGE_PULL_SECRET") or None,
        idle_timeout=float(os.environ.get("SANDBOX_IDLE_SECONDS", "600")),
        max_lifetime=float(os.environ.get("SANDBOX_MAX_LIFETIME_SECONDS", "21600")),
        registry_user=os.environ.get("AGENT_BUILDER_REGISTRY_USER"),
        registry_password=os.environ.get("AGENT_BUILDER_REGISTRY_PASSWORD"),
        insecure_registries=listed("SANDBOX_INSECURE_REGISTRIES"),
    )


def resolved(targets: dict[str, str]) -> dict[str, str]:
    """Names as addresses: a sandbox has no DNS, so a name it can't resolve would "block"
    by proving nothing. A target that doesn't resolve here is a misconfiguration."""
    import socket

    out = {}
    for name, target in targets.items():
        host, _, port = target.rpartition(":")
        try:
            address = socket.getaddrinfo(host.strip("[]"), int(port), type=socket.SOCK_STREAM)[0][
                4
            ][0]
        except (OSError, ValueError) as exc:
            raise TierRefused(
                f"self-test target {name} ({target}) doesn't resolve: {exc}"
            ) from None
        out[name] = f"[{address}]:{port}" if ":" in address else f"{address}:{port}"
    return out


def kubernetes_launcher():  # type: ignore[no-untyped-def]
    """The Kubernetes launcher, after its isolation self-test (multi-tenant: always). With
    the self-test, every sandbox also starts behind the isolation gate (#235), checking
    the same targets."""
    import dataclasses

    from .kube import Kube
    from .kubernetes import KubernetesLauncher

    config = kube_config_from_env()
    if os.environ.get("SANDBOX_SELF_TEST", "1" if config.multi_tenant else "0") != "1":
        return KubernetesLauncher(config, kube=Kube.in_cluster())
    targets = _pairs(os.environ.get("SANDBOX_SELF_TEST_TARGETS", ""))
    targets["api-server"] = (
        f"{os.environ['KUBERNETES_SERVICE_HOST']}:{os.environ['KUBERNETES_SERVICE_PORT']}"
    )
    if os.environ.get("POD_IP"):
        targets["launcher"] = f"{os.environ['POD_IP']}:{os.environ.get('LAUNCHER_PORT', '8485')}"
    targets = resolved(targets)
    image = os.environ["SANDBOX_PROBE_IMAGE"]
    config = dataclasses.replace(config, gate_image=image, gate_targets=targets)
    launcher = KubernetesLauncher(config, kube=Kube.in_cluster())
    launcher.self_test(image, targets)
    return launcher


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    token = os.environ["LAUNCHER_TOKEN"]
    if len(token) < 16:
        raise SystemExit("LAUNCHER_TOKEN must be at least 16 characters")
    try:
        if os.environ.get("SANDBOX_BACKEND") == "kubernetes":
            launcher = kubernetes_launcher()
        else:
            launcher = Launcher(config_from_env())
    except TierRefused as exc:
        raise SystemExit(f"refusing to start: {exc}") from None
    interval = float(os.environ.get("SANDBOX_COLLECT_SECONDS", "30"))

    def collect() -> None:
        while True:
            try:
                launcher.collect()
            except Exception:  # keep collecting; the next round retries
                log.exception("collection failed")
            time.sleep(interval)

    threading.Thread(target=collect, daemon=True).start()
    host, port = (
        os.environ.get("LAUNCHER_HOST", "0.0.0.0"),  # noqa: S104 - in its own container
        int(os.environ.get("LAUNCHER_PORT", "8485")),
    )
    server = ThreadingHTTPServer((host, port), make_handler(launcher, token))
    runtime = getattr(launcher.config, "runtime", None) or getattr(
        launcher.config, "runtime_class", None
    )
    log.info("launcher on %s:%s, runtime %s", host, port, runtime or "runc")
    server.serve_forever()


if __name__ == "__main__":
    main()
