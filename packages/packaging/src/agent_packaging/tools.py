"""Pinned external tools, verified by SHA-256 before use.

    uv run agent-package tools fetch     # download cosign into .cache/tools

`AGENT_BUILDER_COSIGN` names a binary to use instead, e.g. one baked into an image.
Either way, a binary whose hash isn't pinned here is refused.
"""

from __future__ import annotations

import hashlib
import os
import platform
import stat
import urllib.request
from pathlib import Path

COSIGN_VERSION = "v3.1.4"
# From the release's cosign_checksums.txt (checked 2026-11-18).
COSIGN_SHA256 = {
    "darwin-amd64": "9d1e4abe2b6be279ed0d2ff706fde1ccd738747c834e3e6d44039c238867334f",
    "darwin-arm64": "9f9b8cd557cf2e5b3df3373a00baa005a86b02391e3e06dd0ce37b3a1533d3a4",
    "linux-amd64": "424e2c97d0b45fd7a6b608a87f090f35633f4c23ece5f092d48bba11aaf4bbfa",
    "linux-arm64": "ade83b7aac62e131cacfe96d958948b2150cc9efec46a570a2649b8e27dedad2",
}
CACHE = Path(__file__).resolve().parents[4] / ".cache" / "tools"


class ToolError(Exception):
    pass


def _platform() -> str:
    machine = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}
    arch = machine.get(platform.machine().lower())
    system = platform.system().lower()
    if arch is None or f"{system}-{arch}" not in COSIGN_SHA256:
        raise ToolError(f"no pinned cosign for {system}/{platform.machine()}")
    return f"{system}-{arch}"


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cosign(*, fetch: bool = False) -> Path:
    """The verified cosign binary. With `fetch`, download it if it isn't cached."""
    target = _platform()
    override = os.environ.get("AGENT_BUILDER_COSIGN")
    path = Path(override) if override else CACHE / f"cosign-{COSIGN_VERSION}-{target}"
    if not path.exists():
        if override or not fetch:
            raise ToolError(f"cosign isn't at {path}; run `agent-package tools fetch`")
        url = (
            f"https://github.com/sigstore/cosign/releases/download/{COSIGN_VERSION}/cosign-{target}"
        )
        CACHE.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".partial")
        with urllib.request.urlopen(url, timeout=120) as response:
            partial.write_bytes(response.read())
        if _digest(partial) != COSIGN_SHA256[target]:
            partial.unlink()
            raise ToolError(f"the downloaded cosign {COSIGN_VERSION} doesn't match its pinned hash")
        partial.chmod(partial.stat().st_mode | stat.S_IXUSR)
        partial.rename(path)
    if _digest(path) != COSIGN_SHA256[target]:
        raise ToolError(f"{path} is not cosign {COSIGN_VERSION} for {target}: its hash differs")
    return path
