"""A minimal Docker Engine API client over its Unix socket (ADR 0010 §4).

Only the calls the launcher makes. No SDK: fewer dependencies in the one component
that holds the container runtime's socket.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import urllib.parse
from typing import Any

API = "/v1.47"  # Docker Engine 27 and later


class DockerError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"Docker {status}: {message}")
        self.status = status


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("docker", timeout=timeout)
        self.path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.path)
        self.sock = sock


def socket_path() -> str:
    host = os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")
    if not host.startswith("unix://"):
        raise DockerError(0, f"only a local Unix socket is supported, not {host!r}")
    return host.removeprefix("unix://")


class Docker:
    def __init__(self, path: str | None = None, *, timeout: float = 120.0) -> None:
        self.path = path or socket_path()
        self.timeout = timeout

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        query: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        ok: tuple[int, ...] = (200, 201, 204),
    ) -> Any:
        url = API + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        connection = _UnixConnection(self.path, self.timeout)
        try:
            data = json.dumps(body).encode() if body is not None else None
            sent = {"Content-Type": "application/json", **(headers or {})}
            connection.request(method, url, body=data, headers=sent)
            response = connection.getresponse()
            raw = response.read()
        finally:
            connection.close()
        if response.status not in ok:
            try:
                message = json.loads(raw).get("message", "")
            except ValueError:
                message = raw[:200].decode(errors="replace")
            raise DockerError(response.status, message)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            # Streamed progress (image pulls): one JSON object per line. Errors are in it.
            lines = [json.loads(line) for line in raw.splitlines() if line.strip()]
            failed = [line["error"] for line in lines if "error" in line]
            if failed:
                raise DockerError(response.status, failed[-1]) from None
            return lines

    def logs(self, container: str, tail: int = 5) -> str:
        """A container's last log lines (only ever for our own egress proxies)."""
        query = urllib.parse.urlencode({"stdout": 1, "stderr": 1, "tail": tail})
        connection = _UnixConnection(self.path, self.timeout)
        try:
            connection.request("GET", f"{API}/containers/{container}/logs?{query}")
            response = connection.getresponse()
            raw = response.read()
        finally:
            connection.close()
        if response.status != 200:
            return ""
        out, i = [], 0
        while i + 8 <= len(raw):  # the multiplexed stream: an 8-byte header per frame
            size = int.from_bytes(raw[i + 4 : i + 8], "big")
            out.append(raw[i + 8 : i + 8 + size])
            i += 8 + size
        return b"".join(out).decode(errors="replace")

    # --- the calls ----------------------------------------------------------------------

    def info(self) -> dict[str, Any]:
        return self.call("GET", "/info")

    def pull(self, image: str, auth: dict[str, str] | None = None) -> None:
        headers = {}
        if auth:
            headers["X-Registry-Auth"] = base64.urlsafe_b64encode(
                json.dumps(auth).encode()
            ).decode()
        self.call("POST", "/images/create", query={"fromImage": image}, headers=headers)

    def inspect_container(self, name: str) -> dict[str, Any] | None:
        try:
            return self.call("GET", f"/containers/{name}/json")
        except DockerError as exc:
            if exc.status == 404:
                return None
            raise

    def containers(self, label: str) -> list[dict[str, Any]]:
        filters = json.dumps({"label": [label]})
        return self.call("GET", "/containers/json", query={"all": "1", "filters": filters})

    def create_container(self, name: str, spec: dict[str, Any]) -> str:
        return self.call("POST", "/containers/create", spec, query={"name": name})["Id"]

    def start(self, container: str) -> None:
        self.call("POST", f"/containers/{container}/start", ok=(204, 304))

    def remove_container(self, container: str) -> None:
        self.call(
            "DELETE", f"/containers/{container}", query={"force": "1", "v": "1"}, ok=(204, 404)
        )

    def networks(self, label: str) -> list[dict[str, Any]]:
        return self.call("GET", "/networks", query={"filters": json.dumps({"label": [label]})})

    def inspect_network(self, name: str) -> dict[str, Any] | None:
        try:
            return self.call("GET", f"/networks/{name}")
        except DockerError as exc:
            if exc.status == 404:
                return None
            raise

    def create_network(self, name: str, labels: dict[str, str]) -> str:
        body = {
            "Name": name,
            "Driver": "bridge",
            "Internal": True,  # no route out: no egress, no published ports
            "Attachable": False,
            "Labels": labels,
        }
        return self.call("POST", "/networks/create", body)["Id"]

    def create_egress_network(self, name: str, labels: dict[str, str]) -> str:
        """The one network with a route out, for the egress proxies alone (#114)."""
        body = {
            "Name": name,
            "Driver": "bridge",
            "Internal": False,
            "Attachable": False,
            "Labels": labels,
            # Proxies on it can't reach each other, only the outside.
            "Options": {"com.docker.network.bridge.enable_icc": "false"},
        }
        return self.call("POST", "/networks/create", body)["Id"]

    def image_exists(self, image: str) -> bool:
        try:
            self.call("GET", f"/images/{image}/json")
        except DockerError as exc:
            if exc.status == 404:
                return False
            raise
        return True

    def connect(self, network: str, container: str) -> None:
        try:
            self.call("POST", f"/networks/{network}/connect", {"Container": container})
        except DockerError as exc:
            if exc.status != 403 or "already exists" not in str(exc):  # already connected
                raise

    def disconnect(self, network: str, container: str) -> None:
        self.call(
            "POST",
            f"/networks/{network}/disconnect",
            {"Container": container, "Force": True},
            ok=(200, 404),
        )

    def remove_network(self, network: str) -> None:
        self.call("DELETE", f"/networks/{network}", ok=(204, 404))
