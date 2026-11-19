"""agent-package: build, push, sign and verify agent packages (ADR 0010, #112).

    agent-package build examples/issue-escalation.yaml \\
        --base 127.0.0.1:5050/agent-builder/sandbox-runtime@sha256:... \\
        --to 127.0.0.1:5050/agents/issue-escalation --push --sign
    agent-package verify 127.0.0.1:5050/agents/issue-escalation@sha256:... --key package.pub
    agent-package public-key > package.pub
    agent-package tools fetch

Signing uses the transit key named by --key-name (default agent-packages) in the
OpenBao at $BAO_ADDR, with $BAO_TOKEN. Registry credentials: $AGENT_BUILDER_REGISTRY_USER
and $AGENT_BUILDER_REGISTRY_PASSWORD, if the registry needs them.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from agent_spec.catalog import load_catalog
from agent_spec.loader import read_document

from . import tools
from .cosign import Cosign, OpenBaoKey, SignatureError
from .packager import PackagingError, build, open_package, push
from .registry import ImageRef, Registry, RegistryError

ROOT = Path.cwd()


def _registry(host: str) -> Registry:
    return Registry(
        host,
        username=os.environ.get("AGENT_BUILDER_REGISTRY_USER"),
        password=os.environ.get("AGENT_BUILDER_REGISTRY_PASSWORD"),
    )


def _key(args: argparse.Namespace) -> OpenBaoKey:
    address, token = os.environ.get("BAO_ADDR"), os.environ.get("BAO_TOKEN")
    if not address or not token:
        raise SignatureError("set BAO_ADDR and BAO_TOKEN to sign")
    return OpenBaoKey(args.key_name, address, token)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-package", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    b = sub.add_parser("build", help="package a spec (and optionally push and sign it)")
    b.add_argument("spec")
    b.add_argument("--base", required=True, help="the sandbox runtime image, by digest")
    b.add_argument("--to", required=True, help="host/repository for the package")
    b.add_argument("--catalog", action="append", default=None)
    b.add_argument("--platform", default="linux/amd64")
    b.add_argument("--push", action="store_true")
    b.add_argument("--sign", action="store_true", help="sign and attest the SBOM (needs --push)")
    b.add_argument("--key-name", default="agent-packages")

    v = sub.add_parser("verify", help="check a package's signature, SBOM and contents")
    v.add_argument("ref")
    v.add_argument("--key", required=True, help="the signing key's public key (PEM)")

    k = sub.add_parser("public-key", help="print the signing key's public key")
    k.add_argument("--key-name", default="agent-packages")

    t = sub.add_parser("tools", help="pinned tools")
    t.add_argument("action", choices=["fetch"])

    args = parser.parse_args(argv)
    try:
        if args.command == "tools":
            print(tools.cosign(fetch=True))
        elif args.command == "public-key":
            print(Cosign(tools.cosign()).public_key(_key(args)), end="")
        elif args.command == "build":
            target = ImageRef.parse(args.to)
            registry = _registry(target.host)
            catalog = load_catalog(*(args.catalog or [ROOT / "connectors" / "catalog"]))
            package = build(
                read_document(args.spec),
                catalog=catalog,
                pieces_lock=ROOT / "connectors" / "pieces.lock",
                pieces_dir=ROOT / "runtime" / "piece-runtime" / "pieces",
                pieces_meta=ROOT / "connectors" / "pieces",
                base=ImageRef.parse(args.base),
                target=target,
                registry=registry,
                platform=args.platform,
            )
            if args.push:
                ref = push(package, registry)
                if args.sign:
                    cosign, key = Cosign(tools.cosign()), _key(args)
                    cosign.sign(ref, key)
                    cosign.attest_sbom(ref, key, package.sbom)
                print(ref)
            else:
                print(json.dumps({"digest": package.digest, "target": str(package.target)}))
        elif args.command == "verify":
            ref = ImageRef.parse(args.ref)
            public_key = Path(args.key).read_text()
            cosign = Cosign(tools.cosign())
            cosign.verify(ref, public_key)
            cosign.verify_sbom(ref, public_key)
            opened = open_package(_registry(ref.host), ref)
            print(f"✓ {opened.agent_id} {opened.version} {ref.digest} spec {opened.spec_digest}")
    except (PackagingError, RegistryError, SignatureError, tools.ToolError, ValueError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
