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

Decoding is **strict**: a payload that isn't encrypted is refused, so someone
able to write history or the object store can't swap ciphertext for plain text.
`allow_plaintext=True` accepts unencrypted payloads, and is meant only for a
migration window while runs that started before encryption finish.

Unwrapped data keys are cached for a bounded time (`key_cache_ttl_seconds`), so
retiring a transit key version takes effect within that window, not at restart.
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
from google.protobuf.message import DecodeError
from temporalio.api.common.v1 import Payload
from temporalio.converter import PayloadCodec, SerializationContext, WithSerializationContext

from agent_openbao import TokenSource, current, renew

ENCRYPTED = b"binary/encrypted"
CIPHER = b"AES-256-GCM"
AAD = b"agent-builder/payload/v1"  # binds ciphertext to this format


class KeyServiceError(Exception):
    """The key service refused a request (bad token, unknown key, invalid ciphertext)."""


class KeyServiceUnavailable(KeyServiceError):
    """The key service couldn't be reached, timed out, or failed on its side."""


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
        self,
        addr: str,
        token: str | TokenSource,
        key: str = "payload-codec",
        mount: str = "transit",
        timeout: float = 10.0,
    ) -> None:
        self.addr = addr.rstrip("/")
        self.token = token
        self.key = key
        self.mount = mount.strip("/")
        self.timeout = timeout

    def _post(self, path: str, body: dict, *, again: bool = True) -> dict:
        request = urllib.request.Request(  # noqa: S310 - the address is operator configuration
            f"{self.addr}/v1/{self.mount}/{path}",
            data=json.dumps(body).encode(),
            headers={"X-Vault-Token": current(self.token), "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                body = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 403 and again and renew(self.token):  # expired early: log in again
                return self._post(path, body, again=False)
            detail = exc.read().decode(errors="replace")[:200]
            error = KeyServiceUnavailable if exc.code >= 500 else KeyServiceError
            raise error(f"OpenBao {path} failed ({exc.code}): {detail}") from None
        except urllib.error.URLError as exc:
            raise KeyServiceUnavailable(
                f"OpenBao unreachable at {self.addr}: {exc.reason}"
            ) from None
        except (TimeoutError, OSError) as exc:  # a stalled read, a reset connection
            raise KeyServiceUnavailable(f"OpenBao at {self.addr}: {exc}") from None
        try:
            return json.loads(body)["data"]
        except (ValueError, KeyError, TypeError):
            raise KeyServiceUnavailable(f"OpenBao {path} returned an unexpected response") from None

    def generate_data_key(self) -> tuple[bytes, str]:
        data = self._post(f"datakey/plaintext/{self.key}", {"bits": 256})
        try:
            return base64.b64decode(data["plaintext"]), data["ciphertext"]
        except (KeyError, ValueError, TypeError):
            raise KeyServiceUnavailable("OpenBao returned a malformed data key") from None

    def unwrap(self, wrapped: str) -> bytes:
        data = self._post(f"decrypt/{self.key}", {"ciphertext": wrapped})
        try:
            return base64.b64decode(data["plaintext"])
        except (KeyError, ValueError, TypeError):
            raise KeyServiceUnavailable("OpenBao returned a malformed key") from None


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

    def retire(self, version: int) -> None:
        """Like transit's `min_decryption_version`: this version can no longer unwrap."""
        self.versions.pop(version)

    def generate_data_key(self) -> tuple[bytes, str]:
        self.generated += 1
        key = AESGCM.generate_key(bit_length=256)
        nonce = os.urandom(12)
        wrapped = AESGCM(self.versions[self.latest]).encrypt(nonce, key, None)
        return key, f"test:v{self.latest}:" + base64.b64encode(nonce + wrapped).decode()

    def unwrap(self, wrapped: str) -> bytes:
        self.unwrapped += 1
        try:
            _, version, blob = wrapped.split(":", 2)
            raw = base64.b64decode(blob)
            number = int(version.removeprefix("v"))
        except ValueError:
            raise KeyServiceError("malformed wrapped key") from None
        master = self.versions.get(number)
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
        key_cache_ttl_seconds: float = 300.0,
        allow_plaintext: bool = False,
    ) -> None:
        self.keys = keys
        self.max_uses = max_uses
        self.max_age = max_age_seconds
        self.cache_size = cache_size
        self.key_cache_ttl = key_cache_ttl_seconds
        self.allow_plaintext = allow_plaintext
        self._current: tuple[bytes, str, float] | None = None
        self._uses = 0
        self._unwrapped: OrderedDict[str, tuple[bytes, float]] = OrderedDict()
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
        self._unwrapped[wrapped] = (key, time.monotonic())
        self._unwrapped.move_to_end(wrapped)
        while len(self._unwrapped) > self.cache_size:
            self._unwrapped.popitem(last=False)

    async def _key_for(self, wrapped: str) -> bytes:
        cached = self._unwrapped.get(wrapped)
        if cached is not None and time.monotonic() - cached[1] <= self.key_cache_ttl:
            return cached[0]
        self._unwrapped.pop(wrapped, None)  # expired: ask the key service again
        try:
            key = await asyncio.to_thread(self.keys.unwrap, wrapped)
        except KeyServiceUnavailable:
            raise  # an outage, not a bad payload: the caller should retry later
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
                if not self.allow_plaintext:
                    raise PayloadDecryptionError(
                        "payload is not encrypted; refusing it (allow_plaintext is off)"
                    )
                out.append(payload)  # written before encryption was turned on
                continue
            if payload.metadata.get("encryption-cipher") != CIPHER:
                raise PayloadDecryptionError("unsupported cipher")
            wrapped = payload.metadata.get("encryption-key")
            if not wrapped:
                raise PayloadDecryptionError("encrypted payload has no wrapped key")
            if len(payload.data) < 12 + 16:  # nonce + GCM tag
                raise PayloadDecryptionError("encrypted payload is truncated")
            try:
                wrapped_text = wrapped.decode("ascii")
            except UnicodeDecodeError:
                raise PayloadDecryptionError("malformed wrapped key") from None
            key = await self._key_for(wrapped_text)
            try:
                plain = AESGCM(key).decrypt(payload.data[:12], payload.data[12:], AAD)
            except (InvalidTag, ValueError):
                raise PayloadDecryptionError(
                    "payload failed authentication: tampered, or encrypted with another key"
                ) from None
            original = Payload()
            try:
                original.ParseFromString(plain)
            except DecodeError:
                raise PayloadDecryptionError("decrypted payload is malformed") from None
            out.append(original)
        return out


class CompositeCodec(PayloadCodec, WithSerializationContext):
    """Apply codecs in order on encode, and in reverse order on decode."""

    def __init__(self, codecs: Sequence[PayloadCodec]) -> None:
        self.codecs = list(codecs)

    def with_context(self, context: SerializationContext) -> CompositeCodec:
        """Pass Temporal's serialization context on to codecs that use it (#68)."""
        return CompositeCodec(
            [
                c.with_context(context) if isinstance(c, WithSerializationContext) else c
                for c in self.codecs
            ]
        )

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
