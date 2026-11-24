"""Build, push and open agent packages (ADR 0010 §1-2, #112).

A package is one OCI image per published agent version: the sandbox runtime image
(the base, pinned by digest) plus one layer under `/agent/`:

    agent/spec.json                  the published spec, canonical JSON
    agent/catalog/<id>/<ver>.json    the catalog entries it uses, as resolved
    agent/pieces.lock                the lock entries of the pieces it uses
    agent/pieces/<bundle>.cjs        those piece bundles
    agent/sbom.cdx.json              CycloneDX SBOM of all of the above
    agent/package.json               the index: IDs, the spec digest, each file's SHA-256

Nothing a customer owns goes in: no data, credentials, connections, memory or run
state. Only a spec that passes strict validation can be packaged. The same spec,
catalog, bundles and base always give the same image digest.
"""

from __future__ import annotations

import io
import json
import tarfile
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_spec import parse_spec
from agent_spec.catalog import Catalog, ConnectorKind
from agent_spec.validation import validate_data

from . import oci
from .registry import ImageRef, Registry, RegistryError

FORMAT = "1"
ANNOTATION = "dev.agent-builder"
ENV = {
    "AGENT_SPEC": "/agent/spec.json",
    "PIECES_LOCK": "/agent/pieces.lock",
    "PIECES_DIR": "/agent/pieces",
}


class PackagingError(Exception):
    pass


@dataclass
class Package:
    """A built package, before or after it's pushed."""

    target: ImageRef  # host/repository:version
    base: ImageRef  # host/repository@digest of the platform manifest
    base_layers: list[dict[str, Any]]
    layer: oci.Blob
    config: oci.Blob
    manifest: oci.Blob
    files: dict[str, bytes] = field(repr=False)
    # Where the base's layers are read from, when it isn't the package's registry.
    base_registry: Registry | None = field(default=None, repr=False)

    @property
    def digest(self) -> str:
        return self.manifest.digest

    @property
    def ref(self) -> ImageRef:
        return self.target.at(self.digest)

    @property
    def sbom(self) -> dict[str, Any]:
        return json.loads(self.files["agent/sbom.cdx.json"])


def build(
    spec_data: Mapping[str, Any],
    *,
    catalog: Catalog,
    pieces_lock: Path,
    pieces_dir: Path,
    pieces_meta: Path,
    base: ImageRef,
    target: ImageRef,
    registry: Registry,
    platform: str = "linux/amd64",
    mcp_images: Mapping[str, ImageRef] | None = None,
    base_registry: Registry | None = None,
) -> Package:
    """Package one agent version. `target` is host/repository; the tag is the version.

    `mcp_images` maps an MCP connector's `source` to its stdio server's image, by
    digest (#115). Those servers run in the run's sandbox; the package pins them, so
    its signature covers which server code runs. MCP connectors not listed are HTTP
    servers the deployment reaches directly.

    The base may be in another registry (a published one, say: #235); `base_registry`
    reaches it, with whatever credentials it needs. By default it's reached anonymously."""
    report = validate_data(spec_data, catalog)
    if not report.ok or report.warnings:
        problems = [f"{i.code} at {i.path}" for i in [*report.errors, *report.warnings]]
        raise PackagingError(f"the spec doesn't pass strict validation: {problems}")
    if base.digest is None:
        raise PackagingError(f"the base image must be pinned by digest, not {base}")
    spec = parse_spec(spec_data)
    files: dict[str, bytes] = {"agent/spec.json": oci.canonical(dict(spec_data))}
    spec_digest = oci.sha256(files["agent/spec.json"])

    lock = json.loads(pieces_lock.read_text())["pieces"]
    used_lock: dict[str, Any] = {}
    components: dict[str, dict[str, Any]] = {}
    images = dict(mcp_images or {})
    mcp_servers: dict[str, str] = {}
    for name, connector in sorted(spec.connectors.items()):
        entry = catalog.get(connector.connector_id, connector.version)
        if entry is None:  # validation already refused this; keep the invariant explicit
            raise PackagingError(f"{name}: no catalog entry")
        if entry.kind is ConnectorKind.PLATFORM:
            continue
        path = f"agent/catalog/{entry.connector_id}/{entry.version}.json"
        files[path] = oci.canonical(entry.model_dump(mode="json", exclude_none=True))
        if entry.kind is ConnectorKind.MCP and entry.source in images:
            image = images[entry.source]
            if image.digest is None:
                raise PackagingError(f"{name}: pin {entry.source}'s server image by digest")
            mcp_servers[entry.source] = str(image)
        if entry.kind is not ConnectorKind.PIECE:
            continue
        piece = next((n for n, item in lock.items() if item["package"] == entry.source), None)
        if piece is None:
            raise PackagingError(f"{name}: {entry.source} is not in {pieces_lock.name}")
        item = lock[piece]
        bundle = (pieces_dir / item["bundle"]).read_bytes()
        if oci.sha256(bundle) != f"sha256:{item['sha256']}":
            raise PackagingError(f"{piece}: the bundle doesn't match its lock entry")
        used_lock[piece] = item
        files[f"agent/pieces/{item['bundle']}"] = bundle
        components.update(_piece_components(pieces_meta / piece, item))
    unused = sorted(set(images) - set(mcp_servers))
    if unused:
        raise PackagingError(f"server images for MCP connectors the spec doesn't use: {unused}")
    files["agent/pieces.lock"] = oci.canonical({"pieces": used_lock})
    files["agent/sbom.cdx.json"] = oci.canonical(
        _sbom(spec.id, spec.version, spec_digest, components)
    )
    index: dict[str, Any] = {
        "format": FORMAT,
        "agent_id": spec.id,
        "version": spec.version,
        "spec_digest": spec_digest,
        "base": str(base),
        "files": {p: oci.sha256(d) for p, d in sorted(files.items())},
    }
    if mcp_servers:
        index["mcp_servers"] = dict(sorted(mcp_servers.items()))
    files["agent/package.json"] = oci.canonical(index)

    if base.host == registry.host:
        source = registry
    else:
        source = base_registry if base_registry is not None else Registry(base.host)
        if source.host != base.host:
            raise PackagingError(f"base_registry is {source.host}, but the base is on {base.host}")
    base_manifest, base_config, platform_ref = _base(source, base, platform)
    labels = {
        f"{ANNOTATION}.agent.id": spec.id,
        f"{ANNOTATION}.agent.version": spec.version,
        f"{ANNOTATION}.spec.digest": spec_digest,
        f"{ANNOTATION}.package.format": FORMAT,
    }
    added = oci.layer(files)
    config = oci.extend_config(
        base_config, added, env=ENV, labels=labels, comment=f"{spec.id} {spec.version}"
    )
    annotations = {
        **labels,
        "org.opencontainers.image.title": spec.id,
        "org.opencontainers.image.version": spec.version,
        "org.opencontainers.image.base.name": f"{base.host}/{base.repository}",
        "org.opencontainers.image.base.digest": platform_ref.digest or "",
    }
    manifest = oci.manifest(config, base_manifest["layers"], added, annotations)
    return Package(
        target=ImageRef(target.host, target.repository, spec.version),
        base=platform_ref,
        base_layers=base_manifest["layers"],
        layer=added,
        config=config,
        manifest=manifest,
        files=files,
        base_registry=None if source is registry else source,
    )


def push(package: Package, registry: Registry) -> ImageRef:
    """Upload the package. A version is immutable: its tag never moves to new content."""
    repo = package.target.repository
    try:
        _, _, existing = registry.get_manifest(package.target)
    except RegistryError as exc:
        if " 404 " not in str(exc):
            raise
        existing = None
    if existing not in (None, package.digest):
        raise PackagingError(
            f"{package.target} is already published as {existing}; a new package needs a new "
            "version"
        )
    for descriptor in package.base_layers:
        digest = descriptor["digest"]
        if package.base.host == registry.host and registry.mount_blob(
            repo, digest, package.base.repository
        ):
            continue
        if not registry.has_blob(repo, digest):
            source = registry if package.base.host == registry.host else package.base_registry
            if source is None:
                source = Registry(package.base.host)
            data = source.get_blob(package.base.repository, digest)
            registry.put_blob(repo, oci.Blob(descriptor["mediaType"], data))
    registry.put_blob(repo, package.layer)
    registry.put_blob(repo, package.config)
    registry.put_manifest(repo, package.digest, package.manifest)
    registry.put_manifest(repo, package.target.reference, package.manifest)
    return package.ref


@dataclass(frozen=True)
class Opened:
    ref: ImageRef
    agent_id: str
    version: str
    spec_digest: str
    spec: dict[str, Any]
    files: dict[str, bytes]
    # stdio MCP servers the run's sandbox starts, by catalog `source` (#115).
    mcp_servers: dict[str, str] = field(default_factory=dict)


def open_package(registry: Registry, ref: ImageRef) -> Opened:
    """Read a package by digest, and check it's whole: every file matches its index, and
    the spec matches the digest the manifest names. Signatures are checked separately
    (cosign.verify), before this."""
    if ref.digest is None:
        raise PackagingError(f"open packages by digest, not {ref}")
    data, media_type, _ = registry.get_manifest(ref)
    if media_type != oci.OCI_MANIFEST:
        raise PackagingError(f"{ref} is not a package ({media_type})")
    manifest = json.loads(data)
    annotations = manifest.get("annotations", {})
    if annotations.get(f"{ANNOTATION}.package.format") != FORMAT:
        raise PackagingError(f"{ref} is not an agent package")
    top = manifest["layers"][-1]
    if top["mediaType"] != oci.OCI_LAYER:
        raise PackagingError(f"{ref}: the agent layer has an unexpected type")
    files = _untar(registry.get_blob(ref.repository, top["digest"]))
    index = json.loads(files.pop("agent/package.json", b"null") or b"null")
    if not isinstance(index, dict) or set(index.get("files", {})) != set(files):
        raise PackagingError(f"{ref}: the agent layer doesn't match its index")
    for path, digest in index["files"].items():
        if oci.sha256(files[path]) != digest:
            raise PackagingError(f"{ref}: {path} doesn't match its index")
    for source, image in (index.get("mcp_servers") or {}).items():
        try:
            pinned = ImageRef.parse(image).digest is not None
        except ValueError:
            pinned = False
        if not pinned:
            raise PackagingError(f"{ref}: {source}'s server image isn't pinned by digest")
    spec_digest = annotations[f"{ANNOTATION}.spec.digest"]
    if index["spec_digest"] != spec_digest or index["files"]["agent/spec.json"] != spec_digest:
        raise PackagingError(f"{ref}: the spec doesn't match the manifest's spec digest")
    return Opened(
        ref=ref,
        agent_id=index["agent_id"],
        version=index["version"],
        spec_digest=spec_digest,
        spec=json.loads(files["agent/spec.json"]),
        files=files,
        mcp_servers=dict(index.get("mcp_servers") or {}),
    )


def verified_package(registry: Registry, ref: ImageRef, cosign: Any, public_key: str) -> Opened:
    """The one way to trust a package: its signature by `public_key` (cosign), then its
    contents. The launcher and the run's admission both use it (ADR 0010 §2, #115).
    Raises SignatureError, PackagingError or RegistryError."""
    if ref.digest is None:
        raise PackagingError(f"a package is trusted by digest only, not {ref}")
    cosign.verify(ref, public_key)
    return open_package(registry, ref)


# --- helpers ------------------------------------------------------------------------------


def _base(
    source: Registry, base: ImageRef, platform: str
) -> tuple[dict[str, Any], dict[str, Any], ImageRef]:
    data, media_type, digest = source.get_manifest(base)
    if media_type in oci.INDEXES:
        os_name, _, arch = platform.partition("/")
        matches = [
            m
            for m in json.loads(data).get("manifests", [])
            if m.get("platform", {}).get("os") == os_name
            and m.get("platform", {}).get("architecture") == arch
        ]
        if not matches:
            raise PackagingError(f"{base} has no {platform} image")
        base = base.at(matches[0]["digest"])
        data, media_type, digest = source.get_manifest(base)
    if media_type not in oci.MANIFESTS:
        raise PackagingError(f"{base} is not an image manifest ({media_type})")
    manifest = json.loads(data)
    config = json.loads(source.get_blob(base.repository, manifest["config"]["digest"]))
    if config.get("os") and f"{config['os']}/{config.get('architecture')}" != platform:
        raise PackagingError(
            f"{base} is {config['os']}/{config.get('architecture')}, not {platform}"
        )
    return manifest, config, base.at(digest)


def _untar(data: bytes) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        for member in tar.getmembers():
            if member.isdir():
                continue
            if not member.isfile() or not member.name.startswith("agent/"):
                raise PackagingError(f"unexpected entry in the agent layer: {member.name!r}")
            files[member.name] = tar.extractfile(member).read()  # type: ignore[union-attr]
    return files


def _piece_components(folder: Path, item: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The bundle itself, and what its build SBOM says is inside it."""
    sbom = json.loads((folder / "sbom.cdx.json").read_text())
    found = {c["bom-ref"]: c for c in sbom.get("components", [])}
    ref = f"bundle:{item['bundle']}"
    found[ref] = {
        "type": "library",
        "bom-ref": ref,
        "name": item["package"],
        "version": item["version"],
        "hashes": [{"alg": "SHA-256", "content": item["sha256"]}],
        "licenses": [{"license": {"id": "MIT"}}],
    }
    return found


def _sbom(
    agent_id: str,
    version: str,
    spec_digest: str,
    components: Mapping[str, dict[str, Any]],
) -> dict[str, Any]:
    seed = spec_digest + "".join(sorted(components))
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, seed)}",
        "version": 1,
        "metadata": {
            "tools": {"components": [{"type": "application", "name": "agent-builder packager"}]},
            "component": {
                "type": "application",
                "bom-ref": "agent",
                "name": agent_id,
                "version": version,
                "hashes": [{"alg": "SHA-256", "content": spec_digest.removeprefix("sha256:")}],
            },
        },
        "components": [components[k] for k in sorted(components)],
        "dependencies": [{"ref": "agent", "dependsOn": sorted(components)}],
    }
