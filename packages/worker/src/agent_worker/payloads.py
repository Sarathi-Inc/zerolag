"""Large payloads go to object storage; workflow history keeps a reference (§9, #55).

This is the claim-check pattern, implemented as a Temporal payload codec. The
codec runs in the client and the worker, outside workflow code, so it applies to
every payload (activity inputs and outputs, workflow input and result, update
arguments) without touching the workflow, and without affecting replay.

A payload larger than the threshold is serialised, stored under its SHA-256 and
replaced in history by a small reference:

    metadata.encoding = "agent-builder/payload-ref"
    data = {"ref": "<key>", "digest": "sha256:<hex>", "size": <bytes>}

On decode the stored bytes are fetched and their digest is checked before use, so
a corrupted or substituted object fails loudly instead of feeding wrong data to a
run.

Keys are content-addressed, so a key can never point at different bytes:

* `tenants/<tenant>/payloads/sha256/<hex>` for a tenant's workflows (#68). The
  tenant comes from the workflow ID that Temporal passes to the codec (its
  serialization context; see `agent_worker.ids`), never from payload content.
  Identical payloads are shared only within a tenant, tenant deletion removes
  them with the rest of `tenants/<tenant>/`, and a reference to another
  tenant's payload is refused on decode.
* `<prefix>/sha256/<hex>` (`payloads/...`) for workflows without a tenant, and
  for runs that started before #68, which stay readable.

Identical payloads are stored once only when encryption is off: encryption uses
a fresh nonce each time, so every copy differs.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import time
from collections.abc import Iterator, Sequence
from typing import Any, Protocol

from google.protobuf.message import Message
from temporalio.api.common.v1 import Payload
from temporalio.converter import (
    DataConverter,
    PayloadCodec,
    SerializationContext,
    WithSerializationContext,
)

from .ids import tenant_of

REF_ENCODING = b"agent-builder/payload-ref"
DEFAULT_THRESHOLD = 64 * 1024  # bytes; Temporal warns about payloads over 256 KiB


class ObjectStore(Protocol):
    def put(self, key: str, data: bytes) -> None: ...

    def get(self, key: str) -> bytes: ...


class PayloadIntegrityError(Exception):
    """A stored payload is missing, or its bytes don't match the recorded digest."""


class InMemoryObjectStore:
    """For tests and local experiments."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.written: dict[str, float] = {}  # key -> when it was last written

    def put(self, key: str, data: bytes) -> None:
        self.objects[key] = data
        self.written[key] = time.time()

    def get(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError:
            raise PayloadIntegrityError(f"payload {key} is missing") from None

    def list_prefix(self, prefix: str) -> list[str]:
        return sorted(k for k in self.objects if k.startswith(prefix))

    def delete_prefix(self, prefix: str) -> int:
        return self._delete(self.list_prefix(_checked_prefix(prefix)))

    def delete_older_than(self, prefix: str, cutoff: float) -> int:
        """Delete objects under `prefix` last written before `cutoff` (epoch seconds)."""
        keys = self.list_prefix(_checked_prefix(prefix))
        return self._delete([k for k in keys if self.written.get(k, 0) < cutoff])

    def _delete(self, keys: list[str]) -> int:
        for key in keys:
            del self.objects[key]
            self.written.pop(key, None)
        return len(keys)


def _checked_prefix(prefix: str) -> str:
    """Deleting by prefix must never be able to mean "everything"."""
    if not prefix or not prefix.endswith("/") or prefix.count("/") < 2:
        raise ValueError(f"refusing to delete under the broad prefix {prefix!r}")
    return prefix


class S3ObjectStore:
    """Any S3-API store: SeaweedFS locally (ADR 0006), Ceph RGW, Garage, ..."""

    def __init__(
        self,
        bucket: str,
        *,
        endpoint_url: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        region: str = "us-east-1",
        client: Any = None,
    ) -> None:
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                region_name=region,
                config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
            )
        self.bucket = bucket
        self.client = client

    def put(self, key: str, data: bytes) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data)

    def get(self, key: str) -> bytes:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except self.client.exceptions.NoSuchKey:
            raise PayloadIntegrityError(f"payload {key} is missing") from None

    def list_prefix(self, prefix: str) -> list[str]:
        keys: list[str] = []
        pages = self.client.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=prefix
        )
        for page in pages:
            keys.extend(obj["Key"] for obj in page.get("Contents", []))
        return keys

    def delete_prefix(self, prefix: str) -> int:
        return self._delete(self.list_prefix(_checked_prefix(prefix)), prefix)

    def delete(self, key: str) -> None:
        """One object, by its exact key."""
        if not key or key.endswith("/"):
            raise ValueError(f"not an object key: {key!r}")
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def delete_older_than(self, prefix: str, cutoff: float) -> int:
        """Delete objects under `prefix` last written before `cutoff` (epoch seconds)."""
        keys: list[str] = []
        pages = self.client.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=_checked_prefix(prefix)
        )
        for page in pages:
            keys.extend(
                o["Key"] for o in page.get("Contents", []) if o["LastModified"].timestamp() < cutoff
            )
        return self._delete(keys, prefix)

    def _delete(self, keys: list[str], prefix: str) -> int:
        for start in range(0, len(keys), 1000):  # the S3 API's limit per request
            batch = keys[start : start + 1000]
            response = self.client.delete_objects(
                Bucket=self.bucket,
                Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True},
            )
            if response.get("Errors"):
                raise OSError(f"could not delete {len(response['Errors'])} objects under {prefix}")
        return len(keys)


_TENANT_KEY = re.compile(r"^tenants/([^/]+)/")


def payload_prefix(tenant_id: str) -> str:
    return f"tenants/{tenant_id}/payloads/"


class OffloadingCodec(PayloadCodec, WithSerializationContext):
    def __init__(
        self,
        store: ObjectStore,
        *,
        threshold: int = DEFAULT_THRESHOLD,
        prefix: str = "payloads",
        any_tenant: bool = False,
    ) -> None:
        """`any_tenant` lets one codec decode every tenant's payloads: the codec server only."""
        if threshold < 1:
            raise ValueError("threshold must be at least 1 byte")
        self.store = store
        self.threshold = threshold
        self.prefix = prefix.strip("/")
        self.any_tenant = any_tenant
        self.tenant: str | None = None  # from the workflow ID, via with_context

    def with_context(self, context: SerializationContext) -> OffloadingCodec:
        scoped = copy.copy(self)
        scoped.tenant = tenant_of(getattr(context, "workflow_id", None))
        return scoped

    async def encode(self, payloads: Sequence[Payload]) -> list[Payload]:
        return [await self._encode_one(p) for p in payloads]

    async def decode(self, payloads: Sequence[Payload]) -> list[Payload]:
        return [await self._decode_one(p) for p in payloads]

    async def _encode_one(self, payload: Payload) -> Payload:
        if payload.ByteSize() <= self.threshold:
            return payload
        data = payload.SerializeToString()
        digest = hashlib.sha256(data).hexdigest()
        base = payload_prefix(self.tenant) if self.tenant else f"{self.prefix}/"
        key = f"{base}sha256/{digest}"
        await asyncio.to_thread(self.store.put, key, data)
        ref = {"ref": key, "digest": f"sha256:{digest}", "size": len(data)}
        return Payload(
            metadata={"encoding": REF_ENCODING},
            data=json.dumps(ref, separators=(",", ":")).encode(),
        )

    async def _decode_one(self, payload: Payload) -> Payload:
        if payload.metadata.get("encoding") != REF_ENCODING:
            return payload
        try:
            ref = json.loads(payload.data)
            key = str(ref["ref"])
        except (ValueError, KeyError, TypeError):
            raise PayloadIntegrityError("malformed payload reference") from None
        self._check_owner(key)
        data = await asyncio.to_thread(self.store.get, key)
        actual = f"sha256:{hashlib.sha256(data).hexdigest()}"
        if actual != ref["digest"] or len(data) != ref["size"]:
            raise PayloadIntegrityError(
                f"payload {ref['ref']} does not match its digest "
                f"(expected {ref['digest']}, {ref['size']} bytes; got {actual}, {len(data)} bytes)"
            )
        original = Payload()
        original.ParseFromString(data)
        return original

    def _check_owner(self, key: str) -> None:
        """A reference may only point at this tenant's payloads, or at unscoped ones."""
        owner = _TENANT_KEY.match(key)
        if owner is None:
            if not key.startswith(f"{self.prefix}/sha256/"):
                raise PayloadIntegrityError(f"payload reference {key!r} is outside payload storage")
            return  # unscoped: no tenant, or written before #68
        if not key.startswith(payload_prefix(owner.group(1))):
            raise PayloadIntegrityError(f"payload reference {key!r} is outside payload storage")
        if not self.any_tenant and owner.group(1) != self.tenant:
            raise PayloadIntegrityError("payload reference belongs to another tenant; refused")


def data_converter(
    store: ObjectStore | None = None,
    *,
    threshold: int = DEFAULT_THRESHOLD,
    keys: Any = None,
    allow_plaintext: bool = False,
    any_tenant: bool = False,
) -> DataConverter:
    """The data converter that clients and workers must share.

    * `keys` (a `KeyService`, e.g. `OpenBaoTransit`): encrypt every payload (#57).
    * `store`: move payloads over `threshold` bytes to object storage (#55).

    With both, payloads are encrypted first and then offloaded, so neither
    Temporal nor the object store ever holds plain text. Decryption refuses
    unencrypted payloads unless `allow_plaintext` (a migration window only).
    `any_tenant` is for the codec server, which decodes for every tenant.
    """
    from .encryption import CompositeCodec, EncryptionCodec

    codecs: list[PayloadCodec] = []
    if keys is not None:
        codecs.append(EncryptionCodec(keys, allow_plaintext=allow_plaintext))
    if store is not None:
        codecs.append(OffloadingCodec(store, threshold=threshold, any_tenant=any_tenant))
    if not codecs:
        return DataConverter.default
    codec = codecs[0] if len(codecs) == 1 else CompositeCodec(codecs)
    return DataConverter(payload_codec=codec)


def iter_payloads(message: Message) -> Iterator[Payload]:
    """Every Payload inside a protobuf message (a history event), at any depth."""
    for _, value in message.ListFields():
        if isinstance(value, Message):
            values = [value]
        elif hasattr(value, "values") and callable(value.values):  # map field
            values = list(value.values())
        elif isinstance(value, str | bytes | int | float | bool):
            values = []
        else:  # repeated field
            values = list(value)
        for v in values:
            if isinstance(v, Payload):
                yield v
            elif isinstance(v, Message):
                yield from iter_payloads(v)


def is_reference(payload: Payload) -> bool:
    return payload.metadata.get("encoding") == REF_ENCODING
