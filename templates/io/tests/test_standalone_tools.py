"""Standalone mode (the same file in both templates): with no `ZEROLAG_TOOLS_URL`, a
downloaded agent runs its tools itself, with the vendored copies of Zerolag's tool code
(`app/zltools/`). SearXNG, Tavily, DNS and web pages are all faked; no real network.
"""

import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest

UNAVAILABLE = "Web search isn't available right now."
NOT_PUBLIC = "That address isn't public, so Zerolag won't open it."
PUBLIC_V4 = "93.184.215.14"


def _shared():
    """templates/conftest.py's helpers (conftest isn't importable by name here)."""
    path = Path(__file__).resolve().parents[2] / "conftest.py"
    spec = importlib.util.spec_from_file_location("templates_conftest_standalone", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_c = _shared()
TOOLS, tool_use, wants = _c.TOOLS, _c.tool_use, _c.wants
CALCULATOR = {
    "name": "calculator",
    "description": "Evaluate an arithmetic expression.",
    "input_schema": {
        "type": "object",
        "properties": {"expression": {"type": "string", "minLength": 1, "maxLength": 200}},
        "required": ["expression"],
        "additionalProperties": False,
    },
}
SPECS = [*TOOLS, CALCULATOR]


class FakeSearch:
    """SearXNG (and Tavily) over httpx: records requests and answers with `reply`
    (a JSON body, or an exception to raise)."""

    def __init__(self, reply=None):
        self.reply = reply
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if isinstance(self.reply, Exception):
            raise self.reply
        return httpx.Response(200, json=self.reply)

    def factory(self, **kw):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler), **kw)


def down() -> FakeSearch:
    return FakeSearch(httpx.ConnectError("no searxng here"))


async def go(agent, text="Find the refund policy."):
    r = await agent.client.post("/v1/runs", json={"input": text}, headers=agent.auth)
    assert r.status_code == 200, r.text
    out = r.json()
    run = (await agent.client.get(f"/v1/runs/{out['run_id']}", headers=agent.auth)).json()
    return out, run


def tool_result(agent, turn=1):
    (block,) = [
        b for b in agent.model.requests[turn]["body"]["messages"][-1]["content"]
        if b["type"] == "tool_result"
    ]  # fmt: skip
    return json.loads(block["content"])


def zltools(agent, module):
    pkg = agent.app.state.runner.__module__.rsplit(".", 1)[0]
    return sys.modules[f"{pkg}.zltools.{module}"]


async def test_web_search_without_searxng_or_a_key_is_unavailable(make_agent):
    search = down()
    replies = [wants(tool_use("web_search", {"query": "refunds"})), "I couldn't search."]
    async with make_agent(
        replies=replies, tools=SPECS, standalone=True, local_tools={"http": search.factory}
    ) as agent:
        out, run = await go(agent)
    assert out["status"] == "succeeded" and out["output"] == "I couldn't search."
    assert tool_result(agent) == {"error": UNAVAILABLE}
    (call,) = run["tool_calls"]
    assert call["name"] == "web_search" and call["ok"] is False and call["error"] == UNAVAILABLE
    assert [str(r.url).split("?")[0] for r in search.requests] == ["http://searxng:8080/search"]
    assert agent.gateway.requests == []  # never Zerolag's gateway


async def test_standalone_agent_answers_via_searxng(make_agent):
    found = {
        "results": [{"title": "Refunds", "url": "https://shop.example/r", "content": "30 days"}]
    }
    search = FakeSearch(found)
    replies = [
        wants(tool_use("web_search", {"query": "refund policy", "num_results": 3})),
        "Refunds within 30 days (https://shop.example/r).",
    ]
    async with make_agent(
        replies=replies,
        tools=SPECS,
        standalone=True,
        settings={"searxng_url": "http://search.test/"},
        local_tools={"http": search.factory},
    ) as agent:
        out, run = await go(agent)
    assert out["output"] == "Refunds within 30 days (https://shop.example/r)."
    rows = [{"title": "Refunds", "url": "https://shop.example/r", "snippet": "30 days"}]
    assert tool_result(agent) == {"results": rows, "provider": "searxng"}
    (req,) = search.requests
    assert req.url.host == "search.test" and req.url.path == "/search"
    assert req.url.params["q"] == "refund policy" and req.url.params["format"] == "json"
    (call,) = run["tool_calls"]
    assert call["ok"] is True and call["provider"] == "searxng"
    assert call["urls"] == ["https://shop.example/r"]
    assert agent.gateway.requests == []


async def test_tavily_is_the_fallback_when_searxng_is_down(make_agent):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.host == "api.tavily.com":
            return httpx.Response(
                200, json={"results": [{"title": "T", "url": "https://t.example/"}]}
            )
        raise httpx.ConnectError("down")

    def factory(**kw):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw)

    replies = [wants(tool_use("web_search", {"query": "q"})), "ok"]
    async with make_agent(
        replies=replies,
        tools=SPECS,
        standalone=True,
        settings={"tavily_api_key": "tvly-test"},
        local_tools={"http": factory},
    ) as agent:
        _, run = await go(agent)
    assert [r.url.host for r in calls] == ["searxng", "api.tavily.com"]
    assert "authorization" not in calls[0].headers  # the Tavily key never goes to SearXNG
    assert calls[1].headers["authorization"] == "Bearer tvly-test"
    assert run["tool_calls"][0]["provider"] == "tavily"


async def test_search_provider_tavily_uses_only_tavily(make_agent):
    search = FakeSearch({"results": [{"title": "T", "url": "https://t.example/"}]})
    replies = [wants(tool_use("web_search", {"query": "q"})), "ok"]
    async with make_agent(
        replies=replies,
        tools=SPECS,
        standalone=True,
        settings={"search_provider": "tavily", "tavily_api_key": "tvly-test"},
        local_tools={"http": search.factory},
    ) as agent:
        _, run = await go(agent)
    assert [r.url.host for r in search.requests] == ["api.tavily.com"]
    assert run["tool_calls"][0]["ok"] is True and run["tool_calls"][0]["provider"] == "tavily"
    assert run["tool_calls"][0]["called"] is True
    assert run["tool_calls"][0]["cost_usd"] == 0.008  # Tavily's price, as on Zerolag


async def test_search_provider_tavily_without_a_key_is_unavailable(make_agent):
    search = FakeSearch({"results": []})
    replies = [wants(tool_use("web_search", {"query": "q"})), "ok"]
    async with make_agent(
        replies=replies,
        tools=SPECS,
        standalone=True,
        settings={"search_provider": "tavily"},
        local_tools={"http": search.factory},
    ) as agent:
        _, run = await go(agent)
    assert search.requests == []
    assert run["tool_calls"][0]["error"] == UNAVAILABLE


async def test_search_provider_tavily_down_is_unavailable_but_empty_is_an_answer(make_agent):
    replies = [wants(tool_use("web_search", {"query": "q"})), "ok"]
    tavily = {"search_provider": "tavily", "tavily_api_key": "tvly-test"}
    async with make_agent(
        replies=list(replies),
        tools=SPECS,
        standalone=True,
        settings=tavily,
        local_tools={"http": down().factory},
    ) as agent:
        _, run = await go(agent)
    assert run["tool_calls"][0]["error"] == UNAVAILABLE
    async with make_agent(
        replies=list(replies),
        tools=SPECS,
        standalone=True,
        settings=tavily,
        local_tools={"http": FakeSearch({"results": []}).factory},
    ) as agent:
        _, run = await go(agent)
    assert run["tool_calls"][0]["ok"] is True
    assert tool_result(agent) == {"results": [], "provider": "tavily"}


def test_an_unknown_search_provider_is_refused_at_startup(tmp_path, template_name):
    package = _c.render(
        template_name,
        {**_c.PRD, "template": template_name},
        {"prompt.md": _c.PROMPT, "tests/cases.yaml": _c.CASES},
        tmp_path / "pkg",
        tools=SPECS,
    )
    main = _c.import_main(package)
    with pytest.raises(ValueError, match="SEARCH_PROVIDER"):
        main.Settings(agent_api_key="k", model_api_key="m", search_provider="bing")


async def test_standalone_clients_ignore_proxies_and_redirects(make_agent):
    async with make_agent(tools=SPECS, standalone=True) as agent:
        pkg = agent.app.state.runner.__module__.rsplit(".", 1)[0]
        ctx = sys.modules[f"{pkg}.tools"].standalone_context()
        client = ctx.http(timeout=1)
        try:
            assert client.trust_env is False and client.follow_redirects is False
        finally:
            await client.aclose()
        # Public pages use Zerolag's own IP-pinned client factory.
        assert ctx.public_http is zltools(agent, "public_fetch").default_client_factory


def test_blank_search_settings_fall_back_to_the_defaults(tmp_path, template_name, monkeypatch):
    package = _c.render(
        template_name,
        {**_c.PRD, "template": template_name},
        {"prompt.md": _c.PROMPT, "tests/cases.yaml": _c.CASES},
        tmp_path / "pkg",
        tools=SPECS,
    )
    main = _c.import_main(package)
    for key, value in {
        "AGENT_API_KEY": "k",
        "MODEL_API_KEY": "m",
        "SEARCH_PROVIDER": "   ",
        "SEARXNG_URL": "  ",
        "TAVILY_API_KEY": " ",
    }.items():
        monkeypatch.setenv(key, value)
    settings = main.Settings.from_env()
    assert settings.search_provider == "searxng"
    assert settings.searxng_url == "http://searxng:8080"
    assert settings.tavily_api_key == ""
    monkeypatch.setenv("SEARCH_PROVIDER", " Tavily ")
    assert main.Settings.from_env().search_provider == "tavily"


async def test_calculator_runs_locally(make_agent):
    replies = [wants(tool_use("calculator", {"expression": "2 + 3 * 4"})), "14"]
    async with make_agent(replies=replies, tools=SPECS, standalone=True) as agent:
        _, run = await go(agent)
    assert tool_result(agent) == {"result": 14}
    assert run["tool_calls"][0]["ok"] is True


async def test_input_is_checked_against_the_schema(make_agent):
    replies = [wants(tool_use("web_search", {"query": "", "extra": 1})), "ok"]
    async with make_agent(replies=replies, tools=SPECS, standalone=True) as agent:
        _, run = await go(agent)
    assert run["tool_calls"][0]["ok"] is False
    assert "Additional properties" in run["tool_calls"][0]["error"]


async def test_read_page_refuses_a_private_address_without_connecting(make_agent):
    seen: list[httpx.Request] = []

    def public_http():
        return httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200)),
            trust_env=False,
        )

    async def resolver(host):
        return ["10.0.0.7"]

    replies = [
        wants(
            tool_use("read_page", {"url": "http://169.254.169.254/latest/meta-data/"}),
            tool_use("read_page", {"url": "https://intranet.example/"}),
        ),
        "No.",
    ]
    async with make_agent(
        replies=replies,
        tools=SPECS,
        standalone=True,
        local_tools={"public_http": public_http, "resolver": resolver},
    ) as agent:
        _, run = await go(agent)
    assert [c["error"] for c in run["tool_calls"]] == [NOT_PUBLIC, NOT_PUBLIC]
    assert seen == []


async def test_read_page_extracts_a_public_page_with_workers_started_lazily(make_agent):
    html = b"<html><head><title>Refunds</title></head><body><p>" + b"We refund. " * 50
    html += b"</p></body></html>"

    class Unread(httpx.AsyncByteStream):  # a body not read yet, as from a socket
        async def __aiter__(self):
            yield html

    def public_http():
        return httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200, headers={"content-type": "text/html"}, stream=Unread()
                )
            ),
            trust_env=False,
        )

    async def resolver(host):
        return [PUBLIC_V4]

    replies = [wants(tool_use("read_page", {"url": "https://shop.example/refunds"})), "ok"]
    async with make_agent(
        replies=replies,
        tools=SPECS,
        standalone=True,
        local_tools={"public_http": public_http, "resolver": resolver},
    ) as agent:
        pool_module = zltools(agent, "extract_pool")
        assert pool_module._POOL is None  # nothing started until a page is read
        _, run = await go(agent)
        pool = pool_module._POOL
        assert pool is not None and pool.spawned <= pool_module.POOL_SIZE == 2
    result = tool_result(agent)
    assert "We refund." in result["text"]
    assert result["final_url"] == "https://shop.example/refunds"
    assert run["tool_calls"][0]["urls"] == ["https://shop.example/refunds"]
    assert pool_module._POOL is None and pool.live_workers() == []  # stopped with the app
