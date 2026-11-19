"""A small OCI distribution client: what the packager and the launcher need, no more.

Blobs and manifests by digest, cross-repository mounts, and the two common ways
registries ask for credentials (Basic, and a Bearer token from the registry's token
service). Everything fetched by digest is checked against that digest.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from .oci import INDEXES, MANIFESTS, Blob, sha256

ACCEPT = ", ".join([*MANIFESTS, *INDEXES])
_REF = re.compile(
    r"^(?P<host>[A-Za-z0-9.-]+(?::[0-9]+)?)/(?P<repo>[a-z0-9]+(?:[._/-][a-z0-9]+)*)"
    r"(?::(?P<tag>[A-Za-z0-9_][A-Za-z0-9._-]{0,127}))?(?:@(?P<digest>sha256:[0-9a-f]{64}))?$"
)


class RegistryError(Exception):
    pass


@dataclass(frozen=True)
class ImageRef:
    host: str
    repository: str
    tag: str | None = None
    digest: str | None = None

    @classmethod
    def parse(cls, text: str) -> ImageRef:
        match = _REF.match(text)
        host = match["host"] if match else ""
        # As Docker reads it: the first component is a registry only with a dot, a port,
        # or as localhost. "library/x" is a repository on an implied registry: refused.
        if not match or not ("." in host or ":" in host or host == "localhost"):
            raise ValueError(f"not an image reference with a registry host: {text!r}")
        return cls(match["host"], match["repo"], match["tag"], match["digest"])

    @property
    def reference(self) -> str:
        ref = self.digest or self.tag
        if ref is None:
            raise ValueError(f"{self} has neither a tag nor a digest")
        return ref

    def at(self, digest: str) -> ImageRef:
        return ImageRef(self.host, self.repository, None, digest)

    def __str__(self) -> str:
        text = f"{self.host}/{self.repository}"
        if self.tag:
            text += f":{self.tag}"
        if self.digest:
            text += f"@{self.digest}"
        return text


def _local(host: str) -> bool:
    name = host.rsplit(":", 1)[0]
    return name in ("localhost", "127.0.0.1", "::1") or name.endswith(".localhost")


class Registry:
    """One registry host. HTTPS, except for loopback addresses, or when `insecure`."""

    def __init__(
        self,
        host: str,
        *,
        username: str | None = None,
        password: str | None = None,
        insecure: bool = False,
        timeout: float = 60.0,
    ) -> None:
        scheme = "http" if insecure or _local(host) else "https"
        self.base = f"{scheme}://{host}"
        self.host = host
        self.credentials = (username, password) if username else None
        self.timeout = timeout
        self._auth: str | None = None

    # --- blobs ---------------------------------------------------------------------------

    def has_blob(self, repository: str, digest: str) -> bool:
        status, _, _ = self._call("HEAD", f"/v2/{repository}/blobs/{digest}", ok=(200, 404))
        return status == 200

    def get_blob(self, repository: str, digest: str) -> bytes:
        _, _, data = self._call("GET", f"/v2/{repository}/blobs/{digest}")
        if sha256(data) != digest:
            raise RegistryError(f"blob {digest} from {self.host} doesn't match its digest")
        return data

    def put_blob(self, repository: str, blob: Blob) -> None:
        if self.has_blob(repository, blob.digest):
            return
        _, headers, _ = self._call("POST", f"/v2/{repository}/blobs/uploads/", ok=(202,))
        location = urllib.parse.urljoin(self.base, headers.get("Location", ""))
        separator = "&" if "?" in location else "?"
        url = f"{location}{separator}digest={urllib.parse.quote(blob.digest)}"
        self._call(
            "PUT",
            url,
            data=blob.data,
            headers={"Content-Type": "application/octet-stream"},
            ok=(201,),
        )

    def mount_blob(self, repository: str, digest: str, source: str) -> bool:
        """Link a blob from another repository on this registry. False if it can't."""
        if self.has_blob(repository, digest):
            return True
        query = urllib.parse.urlencode({"mount": digest, "from": source})
        status, _, _ = self._call("POST", f"/v2/{repository}/blobs/uploads/?{query}", ok=(201, 202))
        return status == 201

    # --- manifests ---------------------------------------------------------------------

    def get_manifest(self, ref: ImageRef) -> tuple[bytes, str, str]:
        """(bytes, media type, digest). A digest reference is checked against the bytes."""
        _, headers, data = self._call(
            "GET", f"/v2/{ref.repository}/manifests/{ref.reference}", headers={"Accept": ACCEPT}
        )
        digest = sha256(data)
        if ref.digest and digest != ref.digest:
            raise RegistryError(f"manifest {ref} doesn't match its digest")
        media_type = json.loads(data).get("mediaType") or headers.get("Content-Type", "")
        return data, media_type.split(";")[0].strip(), digest

    def put_manifest(self, repository: str, reference: str, blob: Blob) -> str:
        _, headers, _ = self._call(
            "PUT",
            f"/v2/{repository}/manifests/{reference}",
            data=blob.data,
            headers={"Content-Type": blob.media_type},
            ok=(201,),
        )
        returned = headers.get("Docker-Content-Digest")
        if returned and returned != blob.digest:
            raise RegistryError(f"{self.host} stored the manifest as {returned}, not {blob.digest}")
        return blob.digest

    # --- HTTP ---------------------------------------------------------------------------

    def _call(
        self,
        method: str,
        path_or_url: str,
        *,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        ok: tuple[int, ...] = (200,),
        retried: bool = False,
    ) -> tuple[int, dict[str, str], bytes]:
        url = path_or_url if "://" in path_or_url else self.base + path_or_url
        request = urllib.request.Request(url, data=data, method=method, headers=headers or {})  # noqa: S310
        if self._auth:
            request.add_header("Authorization", self._auth)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                status, got, body = response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            status, got, body = exc.code, dict(exc.headers), exc.read()
        if status == 401 and not retried:
            self._authenticate(got.get("WWW-Authenticate", ""))
            return self._call(method, path_or_url, data=data, headers=headers, ok=ok, retried=True)
        if status not in ok:
            detail = body[:200].decode(errors="replace")
            raise RegistryError(f"{method} {urllib.parse.urlparse(url).path}: {status} {detail}")
        return status, got, body

    def _authenticate(self, challenge: str) -> None:
        scheme, _, params = challenge.partition(" ")
        if scheme.lower() == "basic":
            if not self.credentials:
                raise RegistryError(f"{self.host} needs credentials")
            pair = ":".join(self.credentials).encode()  # type: ignore[arg-type]
            self._auth = "Basic " + base64.b64encode(pair).decode()
            return
        if scheme.lower() != "bearer":
            raise RegistryError(f"{self.host} asked for unsupported authentication: {scheme!r}")
        fields = dict(re.findall(r'(\w+)="([^"]*)"', params))
        query = urllib.parse.urlencode({k: v for k, v in fields.items() if k != "realm"})
        request = urllib.request.Request(f"{fields['realm']}?{query}")  # noqa: S310
        if self.credentials:
            pair = ":".join(self.credentials).encode()  # type: ignore[arg-type]
            request.add_header("Authorization", "Basic " + base64.b64encode(pair).decode())
        with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
            token: dict[str, Any] = json.loads(response.read())
        self._auth = f"Bearer {token.get('token') or token['access_token']}"
