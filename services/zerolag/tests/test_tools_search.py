import logging
from decimal import Decimal

import httpx

from zerolag.config import Settings
from zerolag.tools.registry import REGISTRY, ToolContext
from zerolag.tools.search import search_with_fallback

KEY = "tvly-SECRET-KEY-123"
UNAVAILABLE = "Web search isn't available right now."


def make_ctx(searx, tavily=None, key=KEY):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.host == "searxng":
            return searx(request)
        return tavily(request)

    def http(**kw):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw)

    settings = Settings(
        _env_file=None,
        searxng_url="http://searxng:8080",
        tavily_api_key=key,
        tavily_cost_usd=Decimal("0.008"),
    )
    return ToolContext(http=http, settings=settings), calls


def searx_ok(request):
    n = 8
    return httpx.Response(
        200,
        json={
            "results": [
                {"title": f"T{i}", "url": f"https://e.com/{i}", "content": f"S{i}"}
                for i in range(n)
            ]
        },
    )


def tavily_ok(request):
    assert request.headers["authorization"] == f"Bearer {KEY}"
    import json

    body = json.loads(request.content)
    assert KEY not in json.dumps(body)
    return httpx.Response(
        200,
        json={
            "results": [{"title": "TT", "url": "https://t.com", "content": "TS"}][
                : body["max_results"]
            ]
        },
    )


async def test_searxng_ok():
    ctx, calls = make_ctx(searx_ok)
    r = await search_with_fallback("zerolag", 3, ctx)
    assert r.ok and r.provider == "searxng" and r.cost_usd == 0
    assert r.result["results"][0] == {"title": "T0", "url": "https://e.com/0", "snippet": "S0"}
    assert r.result["provider"] == "searxng"
    assert calls[0].url.params["format"] == "json" and calls[0].url.params["safesearch"] == "1"


async def test_num_results_honoured():
    ctx, _ = make_ctx(searx_ok)
    r = await search_with_fallback("q", 2, ctx)
    assert len(r.result["results"]) == 2


async def test_searxng_500_falls_back_to_tavily():
    ctx, _ = make_ctx(lambda r: httpx.Response(500), tavily_ok)
    r = await search_with_fallback("q", 5, ctx)
    assert r.ok and r.provider == "tavily" and r.cost_usd == Decimal("0.008")
    assert r.result["provider"] == "tavily"
    assert r.result["results"] == [{"title": "TT", "url": "https://t.com", "snippet": "TS"}]


async def test_searxng_zero_results_falls_back():
    ctx, _ = make_ctx(lambda r: httpx.Response(200, json={"results": []}), tavily_ok)
    r = await search_with_fallback("q", 5, ctx)
    assert r.provider == "tavily"


async def test_empty_results_with_no_fallback_is_ok_not_unavailable():
    ctx, _ = make_ctx(lambda r: httpx.Response(200, json={"results": []}), key="")
    r = await search_with_fallback("q", 5, ctx)
    assert r.ok and r.error is None and r.cost_usd == 0
    assert r.result == {"results": [], "provider": "searxng"}


async def test_both_providers_answering_empty_is_ok_and_empty():
    empty = lambda r: httpx.Response(200, json={"results": []})
    ctx, _ = make_ctx(empty, empty)
    r = await search_with_fallback("q", 5, ctx)
    assert r.ok and r.result == {"results": [], "provider": "tavily"}


async def test_searxng_empty_then_tavily_error_is_still_ok_empty():
    ctx, _ = make_ctx(
        lambda r: httpx.Response(200, json={"results": []}), lambda r: httpx.Response(500)
    )
    r = await search_with_fallback("q", 5, ctx)
    assert r.ok and r.result == {"results": [], "provider": "searxng"}


async def test_searxng_timeout_falls_back():
    def boom(request):
        raise httpx.ReadTimeout("slow")

    ctx, _ = make_ctx(boom, tavily_ok)
    r = await search_with_fallback("q", 5, ctx)
    assert r.provider == "tavily"


async def test_down_and_no_key():
    ctx, calls = make_ctx(lambda r: httpx.Response(500), key="")
    r = await search_with_fallback("q", 5, ctx)
    assert not r.ok and r.error == UNAVAILABLE and r.cost_usd == 0
    assert all(c.url.host == "searxng" for c in calls)


async def test_both_fail_is_unavailable():
    ctx, _ = make_ctx(lambda r: httpx.Response(500), lambda r: httpx.Response(401))
    r = await search_with_fallback("q", 5, ctx)
    assert not r.ok and r.error == UNAVAILABLE and r.cost_usd == 0


async def test_key_never_leaks(caplog):
    caplog.set_level(logging.DEBUG)
    ctx, _ = make_ctx(lambda r: httpx.Response(500), lambda r: httpx.Response(401, text=KEY))
    r = await search_with_fallback("q", 5, ctx)
    ctx2, _ = make_ctx(lambda r: httpx.Response(500), tavily_ok)
    r2 = await search_with_fallback("q", 5, ctx2)
    for res in (r, r2):
        assert KEY not in repr(res)
    assert KEY not in caplog.text


def test_registered_and_runs():
    assert REGISTRY["web_search"].run.__module__ == "zerolag.tools.search"


async def test_tool_run_uses_defaults():
    ctx, _ = make_ctx(searx_ok)
    r = await REGISTRY["web_search"].run({"query": "q", "num_results": 5}, ctx)
    assert len(r.result["results"]) == 5


async def test_rows_are_cleaned():
    rows = [
        {"title": "x", "url": "javascript:alert(1)", "content": "a"},
        {"title": "x", "url": "file:///etc/passwd", "content": "a"},
        {"title": "x", "url": "data:text/html,hi", "content": "a"},
        {"title": "x", "url": "https:///nohost", "content": "a"},
        {"title": "x", "url": "https://e.com/" + "a" * 2000, "content": "a"},
        {"title": {"a": 1}, "url": "https://ok.com/1", "content": {"x": 1}},
        {"title": "t\x00\x1b[31mred", "url": "https://ok.com/2", "content": "s" * 5000},
        "junk",
    ]
    ctx, _ = make_ctx(lambda r: httpx.Response(200, json={"results": rows}))
    r = await search_with_fallback("q", 10, ctx)
    out = r.result["results"]
    assert [x["url"] for x in out] == ["https://ok.com/1", "https://ok.com/2"]
    assert out[0] == {"title": "", "url": "https://ok.com/1", "snippet": ""}
    assert len(out[1]["snippet"]) == 1000
    assert "\x00" not in out[1]["title"] and "\x1b" not in out[1]["title"]


async def test_oversized_body_is_a_failure():
    big = b'{"results": [], "pad": "' + b"x" * 1_100_000 + b'"}'
    ctx, _ = make_ctx(lambda r: httpx.Response(200, content=big), tavily_ok)
    r = await search_with_fallback("q", 5, ctx)
    assert r.provider == "tavily"
    ctx, _ = make_ctx(lambda r: httpx.Response(500), lambda r: httpx.Response(200, content=big))
    r = await search_with_fallback("q", 5, ctx)
    assert not r.ok and r.error == UNAVAILABLE


async def test_whitespace_key_counts_as_unset():
    ctx, calls = make_ctx(lambda r: httpx.Response(500), key="  \n")
    r = await search_with_fallback("q", 5, ctx)
    assert not r.ok and all(c.url.host == "searxng" for c in calls)


async def test_one_deadline_across_providers(monkeypatch):
    import asyncio

    from zerolag.tools import search as mod

    monkeypatch.setattr(mod, "TOTAL_S", 0.4)
    monkeypatch.setattr(mod, "SEARXNG_S", 0.2)

    class SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            await asyncio.sleep(5)

    ctx, _ = make_ctx(searx_ok)
    ctx.http = lambda **kw: httpx.AsyncClient(transport=SlowTransport(), **kw)
    t = asyncio.get_event_loop().time()
    r = await search_with_fallback("q", 5, ctx)
    assert not r.ok and r.error == UNAVAILABLE
    assert asyncio.get_event_loop().time() - t < 1.0


async def test_text_fields_lose_surrogates_separators_and_bidi_controls():
    def searx(request):
        raw = (
            '{"results": [{"title": "a\\ud800b\\u202ec", "url": "https://e.com/", '
            '"content": "x\\u2028y\\u2029z\\u2066w"}]}'
        )
        return httpx.Response(200, content=raw.encode())

    ctx, _ = make_ctx(searx)
    r = await search_with_fallback("q", 5, ctx)
    assert r.result["results"][0] == {"title": "abc", "url": "https://e.com/", "snippet": "xyzw"}


async def test_web_search_casts_num_results_to_int():
    from zerolag.tools.search import _web_search

    ctx, _ = make_ctx(searx_ok)
    r = await _web_search({"query": "q", "num_results": 2.0}, ctx)
    assert len(r.result["results"]) == 2
