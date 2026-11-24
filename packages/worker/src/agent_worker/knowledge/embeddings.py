"""Embeddings through the OpenAI-compatible `/v1/embeddings` API (ADR 0008 §4, #79).

The same client works with Ollama (the local stack), Hugging Face TEI, vLLM and
Infinity, all open source and self-hosted. Each model has a **profile**: its
vector size, and the prefixes it expects on documents and queries.

`GenerationIndexer` is the ingestion pipeline's embedding step: it embeds a
version's chunks into every generation that needs them (the active one, and
any being built), so a model change never misses new uploads.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from platform_db.index import Generation, IndexStore
from platform_db.knowledge import Chunk


@dataclass(frozen=True)
class ModelProfile:
    name: str  # as the embedding server knows it
    dimensions: int
    document_prefix: str = ""
    query_prefix: str = ""
    batch_size: int = 32


NOMIC_EMBED_TEXT = ModelProfile(
    "nomic-embed-text:v1.5", 768, document_prefix="search_document: ", query_prefix="search_query: "
)
BGE_M3 = ModelProfile("bge-m3", 1024)  # multilingual; no prefixes
PROFILES = {p.name: p for p in (NOMIC_EMBED_TEXT, BGE_M3)}
DEFAULT_PROFILE = NOMIC_EMBED_TEXT


class EmbeddingsUnavailable(Exception):
    """The embedding server couldn't be reached or failed. Worth retrying."""


class Embeddings(Protocol):
    profile: ModelProfile

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class OpenAIEmbeddings:
    def __init__(
        self,
        base_url: str,
        profile: ModelProfile = DEFAULT_PROFILE,
        *,
        api_key: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        # The server's root; `.../v1` is accepted too, as OpenAI-style settings often give
        # it (the stack did: every embedding went to /v1/v1/embeddings, a 404, #219).
        base = base_url.rstrip("/")
        self.base_url = base[: -len("/v1")] if base.endswith("/v1") else base
        self.profile = profile
        self.api_key = api_key
        self.timeout = timeout

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        size = self.profile.batch_size
        for start in range(0, len(texts), size):
            batch = [self.profile.document_prefix + t for t in texts[start : start + size]]
            out.extend(await asyncio.to_thread(self._request, batch))
        return out

    async def embed_query(self, text: str) -> list[float]:
        (vector,) = await asyncio.to_thread(self._request, [self.profile.query_prefix + text])
        return vector

    def _request(self, inputs: list[str]) -> list[list[float]]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(  # noqa: S310 - the address is operator configuration
            f"{self.base_url}/v1/embeddings",
            data=json.dumps({"model": self.profile.name, "input": inputs}).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                body = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:200]
            raise EmbeddingsUnavailable(f"embeddings failed ({exc.code}): {detail}") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise EmbeddingsUnavailable(f"embedding server at {self.base_url}: {exc}") from None
        try:
            data = sorted(body["data"], key=lambda d: d["index"])
            vectors = [list(map(float, d["embedding"])) for d in data]
        except (KeyError, TypeError, ValueError):
            raise EmbeddingsUnavailable(
                "the embedding server returned an unexpected response"
            ) from None
        if len(vectors) != len(inputs) or any(len(v) != self.profile.dimensions for v in vectors):
            raise EmbeddingsUnavailable(
                f"expected {len(inputs)} vectors of {self.profile.dimensions} dimensions"
                f" from {self.profile.name}"
            )
        return vectors


class FakeEmbeddings:
    """For tests: deterministic bag-of-words vectors, so similar texts really are close."""

    def __init__(self, profile: ModelProfile = DEFAULT_PROFILE, *, unavailable: int = 0) -> None:
        self.profile = profile
        self.unavailable = unavailable
        self.embedded = 0

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.profile.dimensions
        for word in re.findall(r"\w+", text.lower()):
            slot = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big")
            vector[slot % self.profile.dimensions] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector] if any(vector) else [1.0] + [0.0] * (len(vector) - 1)

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if self.unavailable > 0:
            self.unavailable -= 1
            raise EmbeddingsUnavailable("embedding server is down (fake)")
        self.embedded += len(texts)
        return [self._vector(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


def document_text(text: str, heading_path: Sequence[str]) -> str:
    """What's embedded for a chunk: its headings give the text its context."""
    return " > ".join(heading_path) + "\n" + text if heading_path else text


class GenerationIndexer:
    """The ingestion pipeline's embedding step (`KnowledgeActivities(indexer=...)`)."""

    def __init__(
        self,
        index: IndexStore,
        models: Mapping[str, Embeddings],
        *,
        chunker_version: str,
        default_model: str = DEFAULT_PROFILE.name,
    ) -> None:
        if default_model not in models:
            raise ValueError(f"no embeddings configured for the default model {default_model}")
        self.index, self.models = index, dict(models)
        self.chunker_version, self.default_model = chunker_version, default_model

    async def generations(self, tenant_id: str) -> list[Generation]:
        targets = await self.index.targets(tenant_id)
        if not targets:  # the tenant's first document
            default = self.models[self.default_model].profile
            targets = [
                await self.index.ensure_active(
                    tenant_id,
                    model=default.name,
                    dimensions=default.dimensions,
                    chunker_version=self.chunker_version,
                )
            ]
        return targets

    def embeddings_for(self, generation: Generation) -> Embeddings:
        embeddings = self.models.get(generation.model)
        if embeddings is None:  # misconfigured worker: wait for one that has it
            raise EmbeddingsUnavailable(f"this worker has no embeddings for {generation.model}")
        return embeddings

    async def index_version(
        self, tenant_id: str, source_id: str, version: int, chunks: Sequence[Chunk]
    ) -> None:
        for generation in await self.generations(tenant_id):
            if generation.chunker_version != self.chunker_version:
                continue  # built for another chunker: re-ingestion fills it, not us
            embeddings = self.embeddings_for(generation)
            vectors = await embeddings.embed_documents(
                [document_text(c.text, c.heading_path) for c in chunks]
            )
            await self.index.store_embeddings(
                tenant_id,
                generation,
                source_id,
                version,
                [(c.index, v) for c, v in zip(chunks, vectors, strict=True)],
            )

    async def fill(self, tenant_id: str, generation_id: str, *, batch: int = 64) -> int:
        """Embed one batch of served chunks the generation lacks. Returns how many (0: done)."""
        generation = await self.index.get(tenant_id, generation_id)
        pending = await self.index.missing_chunks(tenant_id, generation, limit=batch)
        if not pending:
            return 0
        embeddings = self.embeddings_for(generation)
        vectors = await embeddings.embed_documents(
            [document_text(p.text, p.heading_path) for p in pending]
        )
        by_version: dict[tuple[str, int], list[tuple[int, list[float]]]] = {}
        for p, v in zip(pending, vectors, strict=True):
            by_version.setdefault((p.source_id, p.version), []).append((p.chunk_index, v))
        for (source_id, version), items in by_version.items():
            await self.index.store_embeddings(tenant_id, generation, source_id, version, items)
        return len(pending)
