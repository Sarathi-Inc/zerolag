"""Encrypt every workflow payload before it reaches Temporal (#57, ADR 0005 rule 5).

Envelope encryption:

* OpenBao's transit engine issues a 256-bit **data key**, in plain and wrapped
  form (`transit/datakey/plaintext/<key>`). The plain key stays in memory.
* Each payload is encrypted locally with AES-256-GCM. The payload keeps the
  wrapped key and the cipher name in its metadata, and the nonce and ciphertext
  in its data. OpenBao never sees payload contents.
* Decoding unwraps the data key (`transit/decrypt/<key>`), cached in memory,
  and checks GCM's authentication tag, so tampered ciphertext fails loudly.
* A data key is reused for a bounded number of payloads and time, then replaced.
* Rotating the transit key keeps old runs readable: wrapped keys carry their
  key version (`vault:v1:...`), and OpenBao unwraps any version not yet retired.

Payloads that aren't encrypted (from before this codec, or from replay fixtures)
pass through unchanged, so turning encryption on doesn't strand in-flight runs.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from collections.abc import Sequence
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from temporalio.api.common.v1 import Payload
from temporalio.converter import PayloadCodec

ENCRYPTED = b"binary/encrypted"
CIPHER = b"AES-256-GCM"
AAD = b"agent-builder/payload/v1"  # binds ciphertext to this format


class KeyServiceError(Exception):
    pass


class PayloadDecryptionError(Exception):
    """A payload can't be decrypted: wrong key, tampered data, or an unknown key."""


class KeyService(Protocol):
    def generate_data_key(self) -> tuple[bytes, str]:
        """A new 32-byte data key, and the same key wrapped by the key service."""
        ...

    def unwrap(self, wrapped: str) -> bytes: ...


class OpenBaoTransit:
    """OpenBao's transit engine over its HTTP API (stdlib only; no extra dependency)."""

    def __init__(
        self, addr: str, token: str, key: str = "payload-codec", mount: str = "transit"
    ) -> None:
        self.addr = addr.rstrip("/")
        self.token = token
        self.key = key
        self.mount = mount.strip("/")

    def _post(self, path: str, body: dict) -> dict:
        request = urllib.request.Request(  # noqa: S310 - the address is operator configuration
            f"{self.addr}/v1/{self.mount}/{path}",
            data=json.dumps(body).encode(),
            headers={"X-Vault-Token": self.token, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
                return json.loads(response.read())["data"]
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:200]
            raise KeyServiceError(f"OpenBao {path} failed ({exc.code}): {detail}") from None
        except urllib.error.URLError as exc:
            raise KeyServiceError(f"OpenBao unreachable at {self.addr}: {exc.reason}") from None

    def generate_data_key(self) -> tuple[bytes, str]:
        data = self._post(f"datakey/plaintext/{self.key}", {"bits": 256})
        return base64.b64decode(data["plaintext"]), data["ciphertext"]

    def unwrap(self, wrapped: str) -> bytes:
        data = self._post(f"decrypt/{self.key}", {"ciphertext": wrapped})
        return base64.b64decode(data["plaintext"])


class InMemoryKeyService:
    """For tests: wraps data keys with versioned master keys, like transit does."""

    def __init__(self) -> None:
        self.versions: dict[int, bytes] = {1: AESGCM.generate_key(bit_length=256)}
        self.generated = 0
        self.unwrapped = 0

    @property
    def latest(self) -> int:
        return max(self.versions)

    def rotate(self) -> None:
        self.versions[self.latest + 1] = AESGCM.generate_key(bit_length=256)

    def generate_data_key(self) -> tuple[bytes, str]:
        self.generated += 1
        key = AESGCM.generate_key(bit_length=256)
        nonce = os.urandom(12)
        wrapped = AESGCM(self.versions[self.latest]).encrypt(nonce, key, None)
        return key, f"test:v{self.latest}:" + base64.b64encode(nonce + wrapped).decode()

    def unwrap(self, wrapped: str) -> bytes:
        self.unwrapped += 1
        _, version, blob = wrapped.split(":", 2)
        raw = base64.b64decode(blob)
        master = self.versions.get(int(version.removeprefix("v")))
        if master is None:
            raise KeyServiceError(f"key version {version} is unknown or retired")
        try:
            return AESGCM(master).decrypt(raw[:12], raw[12:], None)
        except InvalidTag:
            raise KeyServiceError("this key service did not wrap that data key") from None


class EncryptionCodec(PayloadCodec):
    def __init__(
        self,
        keys: KeyService,
        *,
        max_uses: int = 10_000,
        max_age_seconds: float = 600.0,
        cache_size: int = 1024,
    ) -> None:
        self.keys = keys
        self.max_uses = max_uses
        self.max_age = max_age_seconds
        self.cache_size = cache_size
        self._current: tuple[bytes, str, float] | None = None
        self._uses = 0
        self._unwrapped: OrderedDict[str, bytes] = OrderedDict()
        self._lock = asyncio.Lock()

    async def _data_key(self) -> tuple[bytes, str]:
        async with self._lock:
            now = time.monotonic()
            if (
                self._current is None
                or self._uses >= self.max_uses
                or now - self._current[2] > self.max_age
            ):
                key, wrapped = await asyncio.to_thread(self.keys.generate_data_key)
                self._current = (key, wrapped, now)
                self._uses = 0
                self._remember(wrapped, key)
            self._uses += 1
            return self._current[0], self._current[1]

    def _remember(self, wrapped: str, key: bytes) -> None:
        self._unwrapped[wrapped] = key
        self._unwrapped.move_to_end(wrapped)
        while len(self._unwrapped) > self.cache_size:
            self._unwrapped.popitem(last=False)

    async def _key_for(self, wrapped: str) -> bytes:
        key = self._unwrapped.get(wrapped)
        if key is None:
            try:
                key = await asyncio.to_thread(self.keys.unwrap, wrapped)
            except KeyServiceError as exc:
                raise PayloadDecryptionError(str(exc)) from None
            self._remember(wrapped, key)
        return key

    async def encode(self, payloads: Sequence[Payload]) -> list[Payload]:
        out = []
        for payload in payloads:
            key, wrapped = await self._data_key()
            nonce = os.urandom(12)
            ciphertext = AESGCM(key).encrypt(nonce, payload.SerializeToString(), AAD)
            out.append(
                Payload(
                    metadata={
                        "encoding": ENCRYPTED,
                        "encryption-cipher": CIPHER,
                        "encryption-key": wrapped.encode(),
                    },
                    data=nonce + ciphertext,
                )
            )
        return out

    async def decode(self, payloads: Sequence[Payload]) -> list[Payload]:
        out = []
        for payload in payloads:
            if payload.metadata.get("encoding") != ENCRYPTED:
                out.append(payload)  # written before encryption was turned on
                continue
            if payload.metadata.get("encryption-cipher") != CIPHER:
                raise PayloadDecryptionError("unsupported cipher")
            key = await self._key_for(payload.metadata["encryption-key"].decode())
            try:
                plain = AESGCM(key).decrypt(payload.data[:12], payload.data[12:], AAD)
            except InvalidTag:
                raise PayloadDecryptionError(
                    "payload failed authentication: tampered, or encrypted with another key"
                ) from None
            original = Payload()
            original.ParseFromString(plain)
            out.append(original)
        return out


class CompositeCodec(PayloadCodec):
    """Apply codecs in order on encode, and in reverse order on decode."""

    def __init__(self, codecs: Sequence[PayloadCodec]) -> None:
        self.codecs = list(codecs)

    async def encode(self, payloads: Sequence[Payload]) -> list[Payload]:
        result = list(payloads)
        for codec in self.codecs:
            result = await codec.encode(result)
        return result

    async def decode(self, payloads: Sequence[Payload]) -> list[Payload]:
        result = list(payloads)
        for codec in reversed(self.codecs):
            result = await codec.decode(result)
        return result
