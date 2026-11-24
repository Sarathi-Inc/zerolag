"""Signing and verifying packages with cosign (ADR 0010 §2, acceptance #36).

cosign is a pinned binary (`tools.py`), run with:
* **No public services.** An offline signing config (no transparency log, no
  timestamp authority, no Fulcio) and an empty TUF root, so nothing is fetched from
  public Sigstore; verification skips the log, since there is none.
* **The key in OpenBao.** Signing uses `openbao://<key>` (transit). The private key
  never leaves OpenBao; the token is passed to cosign for that call only.
* **Digests only.** Every reference is `host/repo@sha256:...`. cosign checks that the
  signed payload names exactly that digest.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .registry import ImageRef, _local

OFFLINE_SIGNING_CONFIG = {
    "mediaType": "application/vnd.dev.sigstore.signingconfig.v0.2+json",
    "rekorTlogConfig": {},
    "tsaConfig": {},
}


class SignatureError(Exception):
    pass


@dataclass(frozen=True)
class OpenBaoKey:
    """A transit key in OpenBao, for signing. `token` may sign with it, nothing else."""

    name: str
    address: str
    token: Any  # a string, or an agent_openbao token source (a Kubernetes login, #231)

    @property
    def uri(self) -> str:
        return f"openbao://{self.name}"


def load_public_key(value: str, *, address: str | None = None, token: Any = None) -> str:
    """The key packages are verified with, as PEM, from a setting that is the PEM itself,
    a file holding it, or `openbao://<transit key>` (#235): the signing key's public half,
    read from OpenBao with `token` (a string or an agent_openbao source), so a deployment
    that makes its key in OpenBao needn't copy it anywhere. The key's latest version: a
    rotated key verifies only what it signed after it rotated."""
    if value.startswith("-----BEGIN"):
        return value
    if not value.startswith("openbao://"):
        return Path(value).read_text()
    import urllib.parse
    import urllib.request

    from agent_openbao import current

    name = value.removeprefix("openbao://")
    if not name or "/" in name or not address or token is None:
        raise SignatureError(f"can't read {value}: it needs a key name, OPENBAO_ADDR and a token")
    request = urllib.request.Request(  # noqa: S310 - the deployment's OpenBao
        f"{address.rstrip('/')}/v1/transit/keys/{urllib.parse.quote(name)}",
        headers={"X-Vault-Token": current(token)},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310
            data = json.loads(answer.read())["data"]
        latest = data["keys"][str(data["latest_version"])]
    except (OSError, ValueError, KeyError) as exc:
        raise SignatureError(f"can't read the public key of {value}: {exc}") from None
    # A symmetric key's versions are only timestamps: it has no public half.
    pem = latest.get("public_key", "") if isinstance(latest, dict) else ""
    if not pem.startswith("-----BEGIN PUBLIC KEY-----"):
        raise SignatureError(f"{value} has no public key (is it an asymmetric key?)")
    return pem


class Cosign:
    def __init__(
        self,
        binary: str | Path,
        *,
        timeout: float = 120.0,
        insecure_registries: tuple[str, ...] = (),
    ) -> None:
        self.binary = str(binary)
        self.timeout = timeout
        # Registries reached over plain HTTP besides loopback ones: an operator's in-cluster
        # registry without TLS (SANDBOX_INSECURE_REGISTRIES, #232). Never the default.
        self.insecure_registries = frozenset(insecure_registries)

    def sign(self, ref: ImageRef, key: OpenBaoKey) -> None:
        self._run(["sign", "--yes", "--key", key.uri, *self._signing(), str(_pinned(ref))], key)

    def attest_sbom(self, ref: ImageRef, key: OpenBaoKey, sbom: Mapping) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            predicate = Path(tmp) / "sbom.cdx.json"
            predicate.write_text(json.dumps(sbom))
            self._run(
                [
                    "attest",
                    "--yes",
                    "--key",
                    key.uri,
                    "--type",
                    "cyclonedx",
                    "--predicate",
                    str(predicate),
                    *self._signing(),
                    str(_pinned(ref)),
                ],
                key,
            )

    def public_key(self, key: OpenBaoKey) -> str:
        return self._run(["public-key", "--key", key.uri], key)

    def verify(self, ref: ImageRef, public_key_pem: str) -> None:
        """Raises SignatureError unless `ref`'s exact digest is signed by this key."""
        self._verify(["verify"], ref, public_key_pem)

    def verify_sbom(self, ref: ImageRef, public_key_pem: str) -> None:
        self._verify(["verify-attestation", "--type", "cyclonedx"], ref, public_key_pem)

    # --- internals -----------------------------------------------------------------------

    def _signing(self) -> list[str]:
        return ["--signing-config", "{config}"]

    def _verify(self, command: list[str], ref: ImageRef, public_key_pem: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pub = Path(tmp) / "package.pub"
            pub.write_text(public_key_pem)
            self._run(
                [*command, "--key", str(pub), "--insecure-ignore-tlog=true", str(_pinned(ref))],
                None,
                ref=ref,
            )

    def _run(self, args: list[str], key: OpenBaoKey | None, ref: ImageRef | None = None) -> str:
        target = ref or next((ImageRef.parse(a) for a in args if "@sha256:" in a), None)
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "signing-config.json"
            config.write_text(json.dumps(OFFLINE_SIGNING_CONFIG))
            args = [str(config) if a == "{config}" else a for a in args]
            if target is not None and (
                _local(target.host) or target.host in self.insecure_registries
            ):
                args.insert(1, "--allow-http-registry")
            env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": tmp,  # no cached Sigstore trust, no stray credentials
                "TUF_ROOT": str(Path(tmp) / "tuf"),
                "DOCKER_CONFIG": os.environ.get("AGENT_BUILDER_REGISTRY_AUTH", str(Path(tmp))),
            }
            if key is not None:
                from agent_openbao import current

                env |= {"BAO_ADDR": key.address, "BAO_TOKEN": current(key.token)}
            result = subprocess.run(  # noqa: S603 - a pinned binary, our arguments
                [self.binary, *args],
                env=env,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        if result.returncode != 0:
            # cosign's own message; it never includes the token.
            raise SignatureError(f"cosign {args[0]} failed: {_last_line(result.stderr)}")
        return result.stdout


def _pinned(ref: ImageRef) -> ImageRef:
    if ref.digest is None:
        raise SignatureError(f"sign and verify by digest, not {ref}")
    return ref.at(ref.digest)


def _last_line(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return lines[-1][:300] if lines else "no output"
