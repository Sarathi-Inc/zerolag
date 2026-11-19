"""The whole package path on the real sandbox runtime image (ADR 0010, #112).

    uv run python scripts/package_smoke.py agent-builder-piece-runtime:ci

Pushes the image to the registry as the base, packages examples/issue-escalation.yaml
on it, signs it with a transit key in OpenBao (through a token that may only sign),
verifies the signature, the SBOM attestation and the contents, then runs the package
by digest and checks it loads exactly the agent's pieces.

Needs Docker, an OCI registry at $AGENT_BUILDER_REGISTRY, OpenBao at
$AGENT_BUILDER_OPENBAO_ADDR with a root token in $AGENT_BUILDER_OPENBAO_TOKEN, cosign
(`agent-package tools fetch`) and the built pieces.
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

from agent_packaging import ImageRef, Registry, open_package

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = os.environ["AGENT_BUILDER_REGISTRY"]
BAO = os.environ["AGENT_BUILDER_OPENBAO_ADDR"]
ROOT_TOKEN = os.environ["AGENT_BUILDER_OPENBAO_TOKEN"]


def run(*args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(  # noqa: S603 - fixed tools
        list(args), capture_output=True, text=True, env={**os.environ, **(env or {})}
    )
    if result.returncode != 0:
        sys.exit(f"✗ {' '.join(args[:3])}: {result.stderr.strip()[-800:]}")
    return result.stdout.strip()


def bao(method: str, path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(  # noqa: S310 - the configured OpenBao
        f"{BAO}/v1/{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"X-Vault-Token": ROOT_TOKEN, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        raw = response.read()
    return json.loads(raw) if raw else {}


def main(image: str) -> int:
    base_tag = f"{REGISTRY}/agent-builder/sandbox-runtime:smoke"
    run("docker", "tag", image, base_tag)
    run("docker", "push", "-q", base_tag)
    registry = Registry(REGISTRY)
    _, _, digest = registry.get_manifest(ImageRef.parse(base_tag))
    base = ImageRef.parse(base_tag).at(digest)
    arch = {"x86_64": "amd64", "aarch64": "arm64", "arm64": "arm64"}[platform.machine().lower()]

    # The signing key and the publisher's policy, as deploy/compose sets them up.
    mounts = bao("GET", "sys/mounts")
    if "transit/" not in mounts.get("data", mounts):
        bao("POST", "sys/mounts/transit", {"type": "transit"})
    bao("POST", "transit/keys/agent-packages", {"type": "ecdsa-p256", "exportable": False})
    policy = (ROOT / "deploy" / "openbao" / "agent-packages-signer.hcl").read_text()
    bao("PUT", "sys/policies/acl/agent-packages-signer", {"policy": policy})
    signer = bao(
        "POST",
        "auth/token/create",
        {"policies": ["agent-packages-signer"], "no_default_policy": True, "ttl": "10m"},
    )["auth"]["client_token"]
    signing = {"BAO_ADDR": BAO, "BAO_TOKEN": signer}

    cli = ["uv", "run", "agent-package"]
    with tempfile.TemporaryDirectory() as tmp:
        public = Path(tmp) / "package.pub"
        public.write_text(run(*cli, "public-key", env=signing) + "\n")
        ref = run(
            *cli,
            "build",
            "examples/issue-escalation.yaml",
            "--base",
            str(base),
            "--to",
            f"{REGISTRY}/smoke-{uuid.uuid4().hex[:8]}/issue-escalation",  # versions never move
            "--platform",
            f"linux/{arch}",
            "--push",
            "--sign",
            env=signing,
        ).splitlines()[-1]
        print(f"packaged and signed {ref}")
        print(run(*cli, "verify", ref, "--key", str(public)))

    opened = open_package(registry, ImageRef.parse(ref))
    wanted = sorted(json.loads(opened.files["agent/pieces.lock"])["pieces"])
    name = "package-smoke"
    run(
        "docker",
        "run",
        "-d",
        "--rm",
        "--name",
        name,
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "-e",
        "PIECE_RUNTIME_TOKEN=smoke-token-0123456789",
        "-p",
        "127.0.0.1:18490:8484",
        ref,
    )
    try:
        for _ in range(30):
            try:
                with urllib.request.urlopen("http://127.0.0.1:18490/healthz", timeout=2) as r:
                    health = json.loads(r.read())
                break
            except OSError:
                time.sleep(1)
        else:
            sys.exit("✗ the package didn't start")
    finally:
        subprocess.run(["docker", "stop", name], capture_output=True)  # noqa: S603, S607
    if health != {"ok": True, "pieces": wanted, "refused": []}:
        sys.exit(f"✗ the package loaded {health}, expected exactly {wanted}")
    print(f"✓ the package runs, with exactly its pieces: {wanted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
