"""The little of the Kubernetes API the launcher uses (ADR 0017 §3, #232).

Standard library only: get, create, delete and list resources by path, and read a pod's
log. In a pod it uses the ServiceAccount's token (re-read on every request, as the
kubelet rotates it) and the cluster's CA; tests point it at a fake API.
"""

from __future__ import annotations

import contextlib
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")


class KubeError(Exception):
    """The API refused or failed. `status` is the HTTP status (0: unreachable)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class Kube:
    def __init__(
        self,
        base_url: str,
        *,
        token_path: str | None = None,
        ca_path: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.token_path, self.timeout = token_path, timeout
        self.context = ssl.create_default_context(cafile=ca_path) if ca_path else None

    @classmethod
    def in_cluster(cls) -> Kube:
        import os

        host, port = os.environ["KUBERNETES_SERVICE_HOST"], os.environ["KUBERNETES_SERVICE_PORT"]
        if ":" in host:  # IPv6
            host = f"[{host}]"
        return cls(
            f"https://{host}:{port}", token_path=str(SA / "token"), ca_path=str(SA / "ca.crt")
        )

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        query: dict[str, str] | None = None,
        text: bool = False,
    ) -> Any:
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        headers = {"Accept": "*/*" if text else "application/json"}  # logs: any
        if self.token_path:
            headers["Authorization"] = f"Bearer {Path(self.token_path).read_text().strip()}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
        try:
            with urllib.request.urlopen(  # noqa: S310 - the cluster's own API server
                request, timeout=self.timeout, context=self.context
            ) as answer:
                raw = answer.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            with contextlib.suppress(ValueError):
                detail = json.loads(detail).get("message", detail)
            raise KubeError(exc.code, f"{method} {path}: {exc.code} {detail[:300]}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise KubeError(0, f"{method} {path}: {exc}") from None
        if text:
            return raw.decode(errors="replace")
        return json.loads(raw) if raw else {}

    def get(self, path: str) -> dict[str, Any] | None:
        try:
            return self.request("GET", path)
        except KubeError as exc:
            if exc.status == 404:
                return None
            raise

    def create(self, path: str, obj: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", path, obj)

    def delete(self, path: str) -> None:
        """Gone, or already gone. Dependents go too (background propagation)."""
        try:
            self.request("DELETE", path, {"propagationPolicy": "Background"})
        except KubeError as exc:
            if exc.status != 404:
                raise

    def list(self, path: str, selector: str) -> list[dict[str, Any]]:
        return self.request("GET", path, query={"labelSelector": selector}).get("items", [])

    def log(self, namespace: str, pod: str, *, tail: int = 200) -> str:
        return self.request(
            "GET",
            f"/api/v1/namespaces/{namespace}/pods/{pod}/log",
            query={"tailLines": str(tail)},
            text=True,
        )
