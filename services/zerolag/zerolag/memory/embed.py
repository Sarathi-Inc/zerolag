"""Memory vectors from the same local embedder as knowledge (document and query prefixes are the
embedder's own)."""

import asyncio

from fastapi import FastAPI

from zerolag.knowledge import jobs


async def embed_text(app: FastAPI, text: str) -> list[float]:
    """A stored fact's vector (document side)."""
    embedder, _ = await jobs.models(app)
    vectors = await asyncio.to_thread(embedder.embed_docs, [text])
    return list(vectors[0])


async def embed_query(app: FastAPI, text: str) -> list[float]:
    """A search query's vector (query side)."""
    embedder, _ = await jobs.models(app)
    return list(await asyncio.to_thread(embedder.embed_query, text))
