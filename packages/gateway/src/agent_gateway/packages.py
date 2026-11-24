"""Building and signing a published version's package (ADR 0010, ADR 0012 §3, #138).

`PackageBuilder` is the registry's `builder` where the deployment runs agents from
packages: it builds the version's OCI package on the slim runtime base, pushes it, signs
it and attests its SBOM with the package key (cosign, an OpenBao transit key). The
registry records the signed reference, by digest. Runs then start from it
(`TemporalEngine.from_package`).

The base may live in another registry (a published one: #235), read anonymously. A
registry is reached over plain HTTP only when it's loopback or named in
`insecure_registries` (an in-cluster evaluation one).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any


class PackageBuilder:
    def __init__(
        self,
        *,
        catalog: Any,
        registry_host: str,
        base: str,  # the runtime base, pinned by digest
        pieces_lock: Path,
        pieces_dir: Path,
        pieces_meta: Path,
        signing_key: Any,  # agent_packaging.OpenBaoKey
        platform: str = "linux/amd64",
        mcp_images: dict[str, str] | None = None,
        registry_user: str | None = None,
        registry_password: str | None = None,
        insecure_registries: tuple[str, ...] = (),
        cosign: Any = None,  # agent_packaging.Cosign; by default the pinned binary
    ) -> None:
        self.catalog = catalog
        self.registry_host = registry_host
        self.base = base
        self.pieces_lock, self.pieces_dir, self.pieces_meta = pieces_lock, pieces_dir, pieces_meta
        self.signing_key = signing_key
        self.platform = platform
        self.mcp_images = mcp_images or {}
        self.registry_user, self.registry_password = registry_user, registry_password
        self.insecure_registries = tuple(insecure_registries)
        self.cosign = cosign

    async def __call__(self, tenant_id: str, spec: dict[str, Any]) -> str:
        return await asyncio.to_thread(self._build, tenant_id, spec)

    def _build(self, tenant_id: str, spec: dict[str, Any]) -> str:
        """Each tenant's packages live in a repository of its own: a version's tag is
        immutable, so a shared one would let one tenant's publish block another's."""
        from agent_packaging import Cosign, ImageRef, Registry, build, push, tools

        insecure = set(self.insecure_registries)
        registry = Registry(
            self.registry_host,
            username=self.registry_user,
            password=self.registry_password,
            insecure=self.registry_host in insecure,
        )
        base = ImageRef.parse(self.base)
        base_registry = (
            None
            if base.host == self.registry_host
            else Registry(base.host, insecure=base.host in insecure)
        )
        used = {use.get("connector_id") for use in (spec.get("connectors") or {}).values()}
        images = {
            source: ImageRef.parse(ref)
            for source, ref in self.mcp_images.items()
            if any(e.source == source and e.connector_id in used for e in self.catalog)
        }
        package = build(
            spec,
            catalog=self.catalog,
            pieces_lock=self.pieces_lock,
            pieces_dir=self.pieces_dir,
            pieces_meta=self.pieces_meta,
            base=base,
            base_registry=base_registry,
            target=ImageRef(self.registry_host, f"agents/{tenant_id}/{spec['id']}"),
            registry=registry,
            platform=self.platform,
            mcp_images=images or None,
        )
        ref = push(package, registry)
        cosign = self.cosign or Cosign(tools.cosign(), insecure_registries=self.insecure_registries)
        cosign.sign(ref, self.signing_key)
        cosign.attest_sbom(ref, self.signing_key, package.sbom)
        return str(ref)
