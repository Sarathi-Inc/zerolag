"""read_page and fetch_json through the registry, with fake DNS and a mock transport."""

import gzip
import json

import httpx
import pytest

from zerolag.tools import web
from zerolag.tools.registry import REGISTRY, ToolContext, validate_input

PUBLIC = "93.184.215.14"
NOT_PUBLIC = "That address isn't public, so Zerolag won't open it."

ARTICLE = (
    b"<!doctype html><html><head><title>Lighthouse keepers</title>"
    b"<script>var tracking = 'SHOULD NOT APPEAR';</script></head><body>"
    b"<nav>Home | About</nav><article><h1>Lighthouse keepers</h1>"
    + b"<p>The keeper climbed the spiral stairs every evening to light the lamp. </p>" * 12
    + b"</article></body></html>"
)


class _NetworkStream(httpx.AsyncByteStream):
    """A body that hasn't been read yet, as from a real socket."""

    def __init__(self, data: bytes):
        self.data = data

    async def __aiter__(self):
        yield self.data


def as_network(response: httpx.Response) -> httpx.Response:
    """httpx pre-reads `content=bytes` responses; real transports stream. public_get reads
    raw bytes itself, so give it an unread stream like the network would."""
    if isinstance(response.stream, httpx.ByteStream):
        raw = b"".join(response.stream)
        return httpx.Response(
            response.status_code, headers=response.headers, stream=_NetworkStream(raw)
        )
    return response


async def _no_extraction(html, url):
    return None


def ctx_for(handler, table=None):
    seen = []

    def wrapped(request):
        seen.append(request)
        return as_network(handler(request))

    async def resolver(host):
        return (table or {"example.com": [PUBLIC]}).get(host, [])

    ctx = ToolContext(
        public_http=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(wrapped), trust_env=False
        ),
        resolver=resolver,
    )
    ctx.seen = seen
    return ctx


def reply(content_type, body, status=200):
    return lambda request: httpx.Response(
        status, headers={"content-type": content_type}, content=body
    )


async def call(name, data, ctx):
    tool = REGISTRY[name]
    return await tool.run(validate_input(tool, data), ctx)


def test_registry_entries_are_the_real_tools():
    assert REGISTRY["read_page"].run is web.read_page
    assert REGISTRY["fetch_json"].run is web.fetch_json


async def test_read_page_returns_title_and_text():
    ctx = ctx_for(reply("text/html; charset=utf-8", ARTICLE))
    r = await call("read_page", {"url": "https://example.com/keepers"}, ctx)
    assert r.ok, r.error
    assert set(r.result) == {"url", "final_url", "title", "text", "truncated"}
    assert r.result["url"] == "https://example.com/keepers"
    assert r.result["final_url"] == "https://example.com/keepers"
    assert r.result["title"] == "Lighthouse keepers"
    assert "spiral stairs" in r.result["text"]
    assert "SHOULD NOT APPEAR" not in r.result["text"]
    assert r.result["truncated"] is False
    assert r.cost_usd == 0
    assert ctx.seen[0].url.host == PUBLIC


async def test_read_page_falls_back_to_a_tag_strip(monkeypatch):
    monkeypatch.setattr(web, "_trafilatura_extract", _no_extraction)
    ctx = ctx_for(
        reply(
            "text/html",
            b"<html><head><title>T</title><style>.x{}</style></head><body>a <b>b</b></body>",
        )
    )
    r = await call("read_page", {"url": "https://example.com/"}, ctx)
    assert r.ok
    assert r.result["title"] == "T"
    assert r.result["text"] == "a b"


async def test_read_page_plain_text():
    ctx = ctx_for(reply("text/plain; charset=utf-8", "héllo\nworld".encode()))
    r = await call("read_page", {"url": "https://example.com/a.txt"}, ctx)
    assert r.ok
    assert r.result["text"] == "héllo\nworld"
    assert r.result["title"] == ""


async def test_read_page_caps_text_at_100_kb(monkeypatch):
    monkeypatch.setattr(web, "_trafilatura_extract", _no_extraction)
    ctx = ctx_for(reply("text/plain", b"word " * 50_000))
    r = await call("read_page", {"url": "https://example.com/big.txt"}, ctx)
    assert r.ok
    assert len(r.result["text"].encode()) <= 100 * 1024
    assert r.result["truncated"] is True


async def test_read_page_refuses_other_types():
    ctx = ctx_for(reply("application/pdf", b"%PDF"))
    r = await call("read_page", {"url": "https://example.com/a.pdf"}, ctx)
    assert not r.ok
    assert r.error.endswith(".")


async def test_read_page_refuses_private_addresses():
    ctx = ctx_for(reply("text/html", ARTICLE), table={"example.com": ["10.0.0.1"]})
    r = await call("read_page", {"url": "https://example.com/"}, ctx)
    assert (r.ok, r.error) == (False, NOT_PUBLIC)
    assert ctx.seen == []
    r = await call("read_page", {"url": "http://localhost:8000/"}, ctx)
    assert (r.ok, r.error) == (False, NOT_PUBLIC)


async def test_read_page_reports_http_errors():
    ctx = ctx_for(reply("text/html", b"<p>nope</p>", status=404))
    r = await call("read_page", {"url": "https://example.com/missing"}, ctx)
    assert not r.ok
    assert "404" in r.error


async def test_read_page_uses_a_5_mb_fetch(monkeypatch):
    captured = {}
    real = web.public_get

    async def spy(url, **kw):
        captured.update(kw)
        return await real(url, **kw)

    monkeypatch.setattr(web, "public_get", spy)
    await call("read_page", {"url": "https://example.com/"}, ctx_for(reply("text/html", ARTICLE)))
    assert captured["max_bytes"] == 5 * 1024 * 1024
    assert captured["max_redirects"] == 3


async def test_fetch_json_ok():
    ctx = ctx_for(reply("application/json", json.dumps({"temp": 21.5, "ok": True}).encode()))
    r = await call("fetch_json", {"url": "https://example.com/api"}, ctx)
    assert r.ok, r.error
    assert r.result == {"status": 200, "json": {"temp": 21.5, "ok": True}}
    assert r.cost_usd == 0


async def test_fetch_json_accepts_plus_json_and_keeps_error_status():
    ctx = ctx_for(
        reply("application/problem+json; charset=utf-8", b'{"title":"Not found"}', status=404)
    )
    r = await call("fetch_json", {"url": "https://example.com/api"}, ctx)
    assert r.ok
    assert r.result == {"status": 404, "json": {"title": "Not found"}}


async def test_fetch_json_encodes_query_params_safely():
    ctx = ctx_for(reply("application/json", b"[]"))
    query = {"q": "a&b=c d", "n": 3, "x": 1.5, "flag": True, "évé": "ü/?#"}
    r = await call("fetch_json", {"url": "https://example.com/api?keep=1", "query": query}, ctx)
    assert r.ok
    params = ctx.seen[0].url.params
    assert params["keep"] == "1"
    assert params["q"] == "a&b=c d"
    assert params["n"] == "3"
    assert params["x"] == "1.5"
    assert params["flag"] == "true"
    assert params["évé"] == "ü/?#"
    assert ctx.seen[0].url.path == "/api"
    assert ctx.seen[0].headers["host"] == "example.com"


async def test_fetch_json_refuses_html():
    ctx = ctx_for(reply("text/html", b"<html></html>"))
    r = await call("fetch_json", {"url": "https://example.com/api"}, ctx)
    assert (r.ok, r.error) == (False, "That address didn't return JSON.")


async def test_fetch_json_invalid_json():
    ctx = ctx_for(reply("application/json", b"{not json"))
    r = await call("fetch_json", {"url": "https://example.com/api"}, ctx)
    assert (r.ok, r.error) == (False, "The reply wasn't valid JSON.")


async def test_fetch_json_over_256_kb():
    big = json.dumps({"x": "a" * (300 * 1024)}).encode()
    ctx = ctx_for(reply("application/json", big))
    r = await call("fetch_json", {"url": "https://example.com/api"}, ctx)
    assert not r.ok
    assert "256 KB" in r.error


async def test_fetch_json_refuses_private_addresses():
    ctx = ctx_for(reply("application/json", b"{}"), table={"example.com": ["::ffff:127.0.0.1"]})
    r = await call("fetch_json", {"url": "https://example.com/api"}, ctx)
    assert (r.ok, r.error) == (False, NOT_PUBLIC)
    r = await call("fetch_json", {"url": "http://169.254.169.254/latest/meta-data/"}, ctx)
    assert (r.ok, r.error) == (False, NOT_PUBLIC)
    assert ctx.seen == []


@pytest.mark.parametrize("name", ["read_page", "fetch_json"])
async def test_bad_urls_are_plain_errors(name):
    ctx = ctx_for(reply("text/html", b""))
    r = await call(name, {"url": "not a url at all"}, ctx)
    assert not r.ok
    assert r.error.endswith(".")


async def test_read_page_checks_the_status_before_reading_the_body():
    pulled = []

    async def endless():
        while True:
            pulled.append(1)
            yield b"<p>" + b"x" * 1024

    ctx = ctx_for(
        lambda request: httpx.Response(
            500, headers={"content-type": "text/html"}, content=endless()
        )
    )
    r = await call("read_page", {"url": "https://example.com/"}, ctx)
    assert (r.ok, r.error) == (False, "The page answered with HTTP 500.")
    assert pulled == []


def test_public_fetches_have_their_own_client_factory():
    from zerolag.tools.public_fetch import default_client_factory

    assert ToolContext().public_http is default_client_factory


async def test_web_tools_never_use_the_internal_client():
    def internal(**kw):
        raise AssertionError("ctx.http is for internal services only")

    ctx = ctx_for(reply("application/json", b"{}"))
    ctx.http = internal
    r = await call("fetch_json", {"url": "https://example.com/api"}, ctx)
    assert r.ok


@pytest.mark.parametrize(
    "prefix",
    [b"\x1f\x8b\x08", b"\x28\xb5\x2f\xfd", b"\x78\x9c", b"\x78\x01", b"\x78\xda", b"\x78\x5e"],
)
async def test_read_page_refuses_bodies_that_are_still_compressed(prefix):
    ctx = ctx_for(reply("text/html", prefix + b"\0" * 100))
    r = await call("read_page", {"url": "https://example.com/"}, ctx)
    assert (r.ok, r.error) == (False, "That page used an encoding Zerolag can't read.")


async def test_the_extractor_only_ever_gets_text_capped_at_1_mb(monkeypatch):
    seen = []

    async def spy(html, url):
        seen.append(html)
        return ("T", "body text")

    monkeypatch.setattr(web, "_trafilatura_extract", spy)
    ctx = ctx_for(reply("text/html; charset=utf-8", b"<p>" + b"a" * (3 * 1024 * 1024)))
    r = await call("read_page", {"url": "https://example.com/"}, ctx)
    assert r.ok
    assert isinstance(seen[0], str)
    assert len(seen[0]) == web.EXTRACT_HTML_BYTES == 1024 * 1024
    assert r.result["truncated"] is True and r.result["text"] == "body text"


# --- fix round 3 --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("html", "title", "text"),
    [
        (
            (
                "<html><head><title>A &amp; B</title><style>x{}</style></head>"
                "<body><p class='x'>one</p><script>var s = '<p>no</p>';</script>"
                "<p>two &lt;3</p>"
            ),
            "A & B",
            "one two <3",
        ),
        ("<p a a a a>x</p>", "", "x"),
        ("<p " + "a=b " * 1000 + ">x</p>", "", "x"),
        ("before <!-- <p>hidden</p> --> after", "", "before after"),
        ("text <p unterminated", "", "text"),
        ("<script>never closed", "", ""),
        ("<header>kept</header><svg><text>gone</text></svg>", "", "kept"),
        ("<TITLE>Up</TITLE><BODY>Case</BODY>", "Up", "Case"),
    ],
)
def test_the_fallback_stripper(html, title, text):
    assert web._strip_tags(html) == (title, text)


def test_the_fallback_stripper_caps_its_input():
    _, text = web._strip_tags("a" * (web.EXTRACT_HTML_BYTES + 5000))
    assert len(text) == web.EXTRACT_HTML_BYTES


@pytest.mark.parametrize("charset", ["idna", "punycode", "no-such-charset"])
def test_odd_charsets_fall_back_to_utf8(charset):
    assert web._decode("h\u00e9".encode(), charset) == "h\u00e9"


async def test_deeply_nested_json_is_invalid_json():
    ctx = ctx_for(reply("application/json", b"[" * (200 * 1024)))
    r = await call("fetch_json", {"url": "https://example.com/api"}, ctx)
    assert (r.ok, r.error) == (False, "The reply wasn't valid JSON.")


def test_odd_bodies_are_recognised_as_compressed_behind_whitespace_bom_or_xml_decl():
    gz = gzip.compress(b"<p>x</p>")
    for body in [
        gz,
        b"  \r\n\t" + gz,
        b"\xef\xbb\xbf" + gz,
        b"\xff\xfe" + gz,
        b'<?xml version="1.0"?>\n' + gz,
        b'\xef\xbb\xbf <?xml version="1.0" encoding="utf-8"?> ' + gz,
    ]:
        assert web._looks_compressed(body), body[:30]
    assert not web._looks_compressed(b'<?xml version="1.0"?><html>x</html>')
    assert not web._looks_compressed(b"  <!doctype html>")


async def test_wrapped_compressed_body_is_refused_by_read_page():
    ctx = ctx_for(reply("text/html", b'\xef\xbb\xbf<?xml version="1.0"?>' + gzip.compress(b"x")))
    r = await call("read_page", {"url": "https://example.com/"}, ctx)
    assert (r.ok, r.error) == (False, "That page used an encoding Zerolag can't read.")


@pytest.mark.parametrize(
    "html",
    [
        "&#" + "9" * 100_000 + ";",
        "&#x" + "f" * 100_000 + ";",
        "<title>&#" + "1" * 5000 + "</title><p>a &#" + "9" * 5000 + " b &amp; c</p>",
    ],
)
def test_huge_numeric_entities_do_not_crash_the_stripper(html):
    title, text = web._strip_tags(html)
    assert "\ufffd" in title + text
