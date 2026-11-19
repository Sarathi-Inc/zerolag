"""OCI image pieces, built deterministically (ADR 0010 §1).

The agent's layer is an **uncompressed** tar: gzip output depends on the zlib build,
so a compressed layer could differ between machines for the same files. Entries are
sorted, owned by root, with fixed modes and the Unix epoch as their time, so the same
files always give the same bytes and the same digest.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_CONFIG = "application/vnd.oci.image.config.v1+json"
OCI_LAYER = "application/vnd.oci.image.layer.v1.tar"
OCI_LAYER_GZIP = "application/vnd.oci.image.layer.v1.tar+gzip"
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
DOCKER_LIST = "application/vnd.docker.distribution.manifest.list.v2+json"
DOCKER_CONFIG = "application/vnd.docker.container.image.v1+json"
DOCKER_LAYER_GZIP = "application/vnd.docker.image.rootfs.diff.tar.gzip"
MANIFESTS = (OCI_MANIFEST, DOCKER_MANIFEST)
INDEXES = (OCI_INDEX, DOCKER_LIST)
# Docker's names for the same formats (the bytes are identical), mapped to OCI's.
_TO_OCI = {DOCKER_CONFIG: OCI_CONFIG, DOCKER_LAYER_GZIP: OCI_LAYER_GZIP}
EPOCH = "1970-01-01T00:00:00Z"


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def canonical(value: Any) -> bytes:
    """JSON with sorted keys and no whitespace: one byte sequence per value."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


@dataclass(frozen=True)
class Blob:
    media_type: str
    data: bytes

    @property
    def digest(self) -> str:
        return sha256(self.data)

    def descriptor(self, **extra: Any) -> dict[str, Any]:
        return {
            "mediaType": self.media_type,
            "digest": self.digest,
            "size": len(self.data),
            **extra,
        }


def layer(files: Mapping[str, bytes]) -> Blob:
    """A tar of `files` ({"agent/spec.json": b"..."}), with their parent directories."""
    for path in files:
        if path.startswith("/") or ".." in path.split("/") or not path:
            raise ValueError(f"unsafe path in a layer: {path!r}")
    directories = sorted(
        {"/".join(p.split("/")[:i]) for p in files for i in range(1, p.count("/") + 1)}
    )
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for directory in directories:
            tar.addfile(_entry(directory + "/", tarfile.DIRTYPE, 0o555, 0))
        for path in sorted(files):
            data = files[path]
            tar.addfile(_entry(path, tarfile.REGTYPE, 0o444, len(data)), io.BytesIO(data))
    return Blob(OCI_LAYER, out.getvalue())


def _entry(name: str, kind: bytes, mode: int, size: int) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type, info.mode, info.size = kind, mode, size
    info.mtime, info.uid, info.gid, info.uname, info.gname = 0, 0, 0, "", ""
    return info


def oci_media_type(media_type: str) -> str:
    return _TO_OCI.get(media_type, media_type)


def extend_config(
    base: Mapping[str, Any],
    added: Blob,
    *,
    env: Mapping[str, str],
    labels: Mapping[str, str],
    comment: str,
) -> Blob:
    """The base image's config, with one more layer, environment and labels."""
    config = json.loads(json.dumps(base))  # a deep copy
    runtime = config.setdefault("config", {})
    kept = [e for e in runtime.get("Env") or [] if e.split("=", 1)[0] not in env]
    runtime["Env"] = kept + [f"{k}={v}" for k, v in sorted(env.items())]
    runtime["Labels"] = {**(runtime.get("Labels") or {}), **labels}
    rootfs = config.setdefault("rootfs", {"type": "layers", "diff_ids": []})
    rootfs["diff_ids"] = [*rootfs.get("diff_ids", []), added.digest]  # uncompressed: same
    config["history"] = [
        *config.get("history", []),
        {"created": EPOCH, "created_by": "agent-builder packager", "comment": comment},
    ]
    return Blob(OCI_CONFIG, canonical(config))


def manifest(
    config: Blob, base_layers: list[dict[str, Any]], added: Blob, annotations: Mapping[str, str]
) -> Blob:
    layers = [
        {k: v for k, v in {**d, "mediaType": oci_media_type(d["mediaType"])}.items()}
        for d in base_layers
    ]
    body = {
        "schemaVersion": 2,
        "mediaType": OCI_MANIFEST,
        "config": config.descriptor(),
        "layers": [*layers, added.descriptor()],
        "annotations": dict(sorted(annotations.items())),
    }
    return Blob(OCI_MANIFEST, canonical(body))
