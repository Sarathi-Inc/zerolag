import hashlib
import math
import os
import re
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Protocol

from zerolag_knowledge.config import KnowledgeSettings
from zerolag_knowledge.models import EMBEDDING_DIM

DOC_PREFIX = "search_document: "
QUERY_PREFIX = "search_query: "


class Embedder(Protocol):
    def embed_docs(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


QUERY_CACHE_SIZE = 1024
_LOAD_LOCK = threading.Lock()
_MODELS: dict[tuple[str, str], object] = {}  # one loaded model per process and cache folder


class FastEmbedder:
    """nomic-embed-text-v1.5 (768-d, Apache-2.0) through fastembed (Apache-2.0), on CPU."""

    def __init__(self, model: str | None = None, cache_dir: str | None = None):
        settings = KnowledgeSettings()
        self.model_name = model or settings.embed_model_name
        self.cache_dir = str(Path(cache_dir or settings.model_cache_dir).expanduser() / "fastembed")
        self._model = None
        self._cache: OrderedDict[str, list[float]] = OrderedDict()  # LRU of query vectors
        self._cache_lock = threading.Lock()

    def _load(self):
        if self._model is None:
            with _LOAD_LOCK:  # a single load, however many threads ask at once
                key = (self.model_name, self.cache_dir)
                if key not in _MODELS:
                    from fastembed import TextEmbedding

                    os.makedirs(self.cache_dir, exist_ok=True)
                    _MODELS[key] = TextEmbedding(self.model_name, cache_dir=self.cache_dir)
                self._model = _MODELS[key]
        return self._model

    def _run(self, texts: list[str]) -> list[list[float]]:
        return [[float(x) for x in v] for v in self._load().embed(texts, batch_size=16)]

    def embed_docs(self, texts: list[str]) -> list[list[float]]:
        return self._run([DOC_PREFIX + t for t in texts])

    def embed_query(self, text: str) -> list[float]:
        with self._cache_lock:
            hit = self._cache.get(text)
            if hit is not None:
                self._cache.move_to_end(text)
                return list(hit)
        vec = self._run([QUERY_PREFIX + text])[0]
        with self._cache_lock:
            self._cache[text] = vec
            while len(self._cache) > QUERY_CACHE_SIZE:
                self._cache.popitem(last=False)
        return list(vec)


class FakeEmbedder:
    """Deterministic hashed bag-of-words vector (768-d, unit length) for tests.

    Texts that share words get similar vectors, so retrieval tests behave sensibly.
    """

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * EMBEDDING_DIM
        for tok in re.findall(r"\w+", text.lower()):
            h = hashlib.sha256(tok.encode()).digest()
            idx = int.from_bytes(h[:4], "big") % EMBEDDING_DIM
            v[idx] += 1.0 if h[4] % 2 else -1.0
        norm = math.sqrt(sum(x * x for x in v))
        if norm == 0:
            v[0] = 1.0
            return v
        return [x / norm for x in v]

    def embed_docs(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)
