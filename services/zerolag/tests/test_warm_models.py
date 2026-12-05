"""The knowledge search models load in the background at start when asked to."""

from types import SimpleNamespace

from zerolag import app as app_module
from zerolag.config import Settings


def test_warming_is_off_unless_the_stack_asks_for_it():
    assert Settings().knowledge_warm_models is False


async def test_warming_loads_both_models(monkeypatch):
    calls: list[str] = []

    class Embedder:
        def embed_query(self, text: str) -> list[float]:
            calls.append("embed")
            return [0.0]

    class Reranker:
        def _load(self):
            calls.append("rerank")

    async def fake_models(app):
        return Embedder(), Reranker()

    monkeypatch.setattr(app_module, "knowledge_models", fake_models)
    await app_module._warm_knowledge_models(SimpleNamespace())
    assert calls == ["embed", "rerank"]


async def test_a_failed_warm_up_is_logged_not_raised(monkeypatch):
    async def broken(app):
        raise RuntimeError("no network")

    monkeypatch.setattr(app_module, "knowledge_models", broken)
    await app_module._warm_knowledge_models(SimpleNamespace())  # doesn't raise
