"""File bytes, encrypted at rest (ADR 0019 §1, #244).

Each file is encrypted on its own, as run payloads are (`encryption`): a data key from
the key service (OpenBao's transit engine), AES-256-GCM, the wrapped key stored with the
ciphertext. The authenticated data names the file's tenant and ID, so ciphertext moved
to another file, or another tenant, fails to decrypt. Object storage, and its backups,
never hold a file in the clear.

    tenants/<tenant>/files/<id>/data    MAGIC | len(wrapped) | wrapped | nonce | ciphertext

Without a key service (a laptop without OpenBao), files are stored as they are, and
marked so; a store with a key service refuses those.

Also here: what a file is, by its bytes, and the media types the platform takes.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import struct
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# The knowledge list, and images (ADR 0019 §3): one list, the spec's.
from agent_spec.files import MEDIA_TYPES

MAGIC = b"ABF1"  # encrypted
PLAIN = b"ABF0"  # stored as it is: no key service configured


MAX_BYTES = 25 * 1024 * 1024  # an upload, by default (a plan may set it)

_ZIP = b"PK\x03\x04"
# Magic bytes for the binary types; text types must decode as UTF-8 and not look binary.
_SIGNATURES = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "application/msword": (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (_ZIP,),
    "application/vnd.oasis.opendocument.text": (_ZIP,),
    "application/rtf": (b"{\\rtf",),
}
_TEXT = {"text/plain", "text/markdown", "text/html", "text/csv"}


class FileRefused(Exception):
    """Not a file the platform takes: its type, its size, or its bytes don't match."""


def check_content(data: bytes, media_type: str, *, max_bytes: int = MAX_BYTES) -> str:
    """The media type, if the bytes are what it says (not just what `Content-Type` says)."""
    media_type = media_type.split(";")[0].strip().lower()
    if media_type not in MEDIA_TYPES:
        raise FileRefused(f"{media_type} isn't a type the platform takes")
    if len(data) > max_bytes:
        raise FileRefused(f"files are at most {max_bytes} bytes")
    if media_type == "image/webp":
        if not (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
            raise FileRefused("its bytes aren't image/webp")
    elif media_type in _SIGNATURES:
        if not data.startswith(_SIGNATURES[media_type]):
            raise FileRefused(f"its bytes aren't {media_type}")
    elif media_type in _TEXT:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise FileRefused(f"its bytes aren't {media_type} (not UTF-8 text)") from None
        if "\x00" in text:
            raise FileRefused(f"its bytes aren't {media_type} (binary)")
    return media_type


def file_folder(tenant_id: str, file_id: str) -> str:
    return f"tenants/{tenant_id}/files/{file_id}/"


def file_key(tenant_id: str, file_id: str) -> str:
    return file_folder(tenant_id, file_id) + "data"


def _aad(tenant_id: str, file_id: str) -> bytes:
    return f"agent-builder/file/v1:{tenant_id}:{file_id}".encode()


class FileVaultError(Exception):
    """A file's stored bytes don't decrypt: tampered, moved, or the wrong key."""


async def seal(data: bytes, keys: Any, aad: bytes) -> bytes:
    """Bytes for object storage: encrypted with a new data key (or, without a key
    service, marked as plain). `aad` binds them to where they belong."""
    if keys is None:
        return PLAIN + data
    key, wrapped = await asyncio.to_thread(keys.generate_data_key)
    nonce = os.urandom(12)
    cipher = AESGCM(key).encrypt(nonce, data, aad)
    raw = wrapped.encode()
    return MAGIC + struct.pack(">H", len(raw)) + raw + nonce + cipher


async def unseal(sealed: bytes, keys: Any, aad: bytes, *, legacy_plain: bool = False) -> bytes:
    """The plain bytes. `legacy_plain`: bytes stored before encryption (neither marker)
    are taken as they are: knowledge originals from before #244, only."""
    if sealed.startswith(PLAIN):
        if keys is not None:  # someone wrote around the encryption
            raise FileVaultError("the file isn't encrypted, and this store requires it")
        return sealed[len(PLAIN) :]
    if not sealed.startswith(MAGIC):
        if legacy_plain:
            return sealed
        raise FileVaultError("the file's stored form isn't one this store reads")
    if keys is None:
        raise FileVaultError("the file is encrypted, and this store has no key service")
    (length,) = struct.unpack(">H", sealed[4:6])
    wrapped = sealed[6 : 6 + length].decode()
    nonce = sealed[6 + length : 18 + length]
    cipher = sealed[18 + length :]
    key = await asyncio.to_thread(keys.unwrap, wrapped)
    try:
        return AESGCM(key).decrypt(nonce, cipher, aad)
    except InvalidTag:
        raise FileVaultError("the file's bytes don't decrypt: tampered, or moved") from None


class FileVault:
    def __init__(self, objects: Any, keys: Any = None) -> None:
        self.objects, self.keys = objects, keys  # keys: an encryption.KeyService

    async def put(self, tenant_id: str, file_id: str, data: bytes) -> str:
        """Store it encrypted; returns its SHA-256 (of the plain bytes)."""
        sealed = await seal(data, self.keys, _aad(tenant_id, file_id))
        await asyncio.to_thread(self.objects.put, file_key(tenant_id, file_id), sealed)
        return hashlib.sha256(data).hexdigest()

    async def get(self, tenant_id: str, file_id: str) -> bytes:
        sealed = await asyncio.to_thread(self.objects.get, file_key(tenant_id, file_id))
        return await unseal(sealed, self.keys, _aad(tenant_id, file_id))

    async def delete(self, tenant_id: str, file_id: str) -> None:
        await asyncio.to_thread(self.objects.delete_prefix, file_folder(tenant_id, file_id))
