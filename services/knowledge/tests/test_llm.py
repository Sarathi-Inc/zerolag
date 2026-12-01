import httpx
import pytest

from zerolag_knowledge.llm import LLM, LLMError


async def test_errors_are_fixed_sentences_not_gateway_text(monkeypatch):
    def handler(request):
        return httpx.Response(429, json={"error": {"message": "secret key sk-abc at http://x"}})

    llm = LLM(base_url="http://gw", token="t")
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError) as e:
        await llm.complete("m", "s", [], max_tokens=5)
    assert "sk-abc" not in str(e.value) and "http" not in str(e.value)
    assert "usage limit" in str(e.value)
