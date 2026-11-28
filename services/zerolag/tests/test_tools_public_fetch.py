"""Safe public fetch: only ever public addresses, pinned to the checked IP. No network."""

import asyncio

import httpx
import pytest

from zerolag.tools.public_fetch import (
    NOT_PUBLIC,
    FetchFailed,
    NotPublic,
    UnsupportedType,
    is_public_ip,
    public_get,
)

PUBLIC_V4 = "93.184.215.14"
PUBLIC_V6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"


def fake_resolver(table: dict[str, list[str]]):
    calls: list[str] = []

    async def resolve(host: str) -> list[str]:
        calls.append(host)
        return list(table.get(host, []))

    resolve.calls = calls
    return resolve


def mock_factory(handler):
    seen: list[httpx.Request] = []

    async def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return await handler(request) if asyncio.iscoroutinefunction(handler) else handler(request)

    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(wrapped))

    factory.seen = seen
    return factory


def html_ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200, headers={"content-type": "text/html; charset=utf-8"}, content=b"<p>hi</p>"
    )


async def get(url, resolver, factory, **kw):
    kw.setdefault("max_bytes", 1_000_000)
    kw.setdefault("timeout_s", 5)
    kw.setdefault("accept", ("text/html", "text/plain"))
    return await public_get(url, resolver=resolver, client_factory=factory, **kw)


async def test_public_page_is_fetched_and_pinned_to_the_checked_ip():
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    factory = mock_factory(html_ok)
    r = await get("https://example.com/a?b=1", resolver, factory)
    assert r.status == 200
    assert r.body == b"<p>hi</p>"
    assert r.truncated is False
    assert r.content_type == "text/html"
    assert r.final_url == "https://example.com/a?b=1"
    (req,) = factory.seen
    assert req.url.host == PUBLIC_V4
    assert req.url.path == "/a" and req.url.query == b"b=1"
    assert req.headers["host"] == "example.com"
    assert req.extensions["sni_hostname"] == "example.com"


async def test_ipv6_answer_is_pinned_with_brackets():
    resolver = fake_resolver({"example.com": [PUBLIC_V6]})
    factory = mock_factory(html_ok)
    await get("http://example.com/", resolver, factory)
    (req,) = factory.seen
    assert req.url.host == PUBLIC_V6
    assert req.headers["host"] == "example.com"
    assert "sni_hostname" not in req.extensions  # plain http: no TLS


PRIVATE = [
    "10.0.0.1",
    "10.255.255.255",
    "172.16.0.1",
    "172.31.255.254",
    "192.168.1.1",
    "127.0.0.1",
    "127.8.9.10",
    "169.254.169.254",
    "169.254.1.1",
    "100.64.0.1",
    "100.127.255.254",
    "0.0.0.0",
    "224.0.0.1",
    "240.0.0.1",
    "255.255.255.255",
    "::1",
    "::",
    "fc00::1",
    "fd00:ec2::254",
    "fe80::1",
    "ff02::1",
    "::ffff:127.0.0.1",
    "::ffff:10.0.0.1",
    "::ffff:169.254.169.254",
    "2002:7f00:0001::1",  # 6to4 wrapping 127.0.0.1
    "2002:c0a8:0101::1",  # 6to4 wrapping 192.168.1.1
    "2001:0:4136:e378:8000:63bf:80ff:fffe",  # teredo, client 127.0.0.1
    "64:ff9b::a00:1",  # NAT64 wrapping 10.0.0.1
]


@pytest.mark.parametrize("ip", PRIVATE)
def test_is_public_ip_rejects_every_private_range(ip):
    assert is_public_ip(ip) is False


@pytest.mark.parametrize("ip", [PUBLIC_V4, "8.8.8.8", "1.1.1.1", PUBLIC_V6])
def test_is_public_ip_accepts_public(ip):
    assert is_public_ip(ip) is True


@pytest.mark.parametrize("ip", PRIVATE)
async def test_private_dns_answers_are_refused_without_connecting(ip):
    resolver = fake_resolver({"evil.example": [ip]})
    factory = mock_factory(html_ok)
    with pytest.raises(NotPublic) as e:
        await get("https://evil.example/", resolver, factory)
    assert str(e.value) == NOT_PUBLIC == "That address isn't public, so Zerolag won't open it."
    assert factory.seen == []


async def test_any_private_answer_among_many_is_refused():
    resolver = fake_resolver({"mixed.example": [PUBLIC_V4, "10.0.0.5"]})
    factory = mock_factory(html_ok)
    with pytest.raises(NotPublic):
        await get("https://mixed.example/", resolver, factory)
    assert factory.seen == []


@pytest.mark.parametrize(
    "ip", ["127.0.0.1", "10.1.2.3", "[::1]", "[::ffff:127.0.0.1]", "169.254.169.254"]
)
async def test_private_ip_literals_are_refused(ip):
    resolver = fake_resolver({})
    factory = mock_factory(html_ok)
    with pytest.raises(NotPublic):
        await get(f"http://{ip}/", resolver, factory)
    assert factory.seen == []


async def test_public_ip_literal_is_allowed_without_dns():
    resolver = fake_resolver({})
    factory = mock_factory(html_ok)
    await get(f"http://{PUBLIC_V4}/", resolver, factory)
    assert resolver.calls == []
    assert factory.seen[0].url.host == PUBLIC_V4


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/",
        "http://LOCALHOST./",
        "http://api/",
        "http://api:8000/",
        "http://x.internal/",
        "http://printer.local/",
        "http://app.localhost/",
        "http://example.com:8080/",
        "https://example.com:8443/",
        "http://example.com:22/",
        "ftp://example.com/",
        "file:///etc/passwd",
        "gopher://example.com/",
        "http://2130706433/",  # decimal 127.0.0.1
        "http://0x7f.1/",
        "http://127.1/",
    ],
)
async def test_hostname_scheme_and_port_rules(url):
    # Even if DNS would answer with a public address, these are refused up front.
    resolver = fake_resolver(
        {"localhost": [PUBLIC_V4], "api": [PUBLIC_V4], "x.internal": [PUBLIC_V4]}
    )
    factory = mock_factory(html_ok)
    with pytest.raises(NotPublic):
        await get(url, resolver, factory)
    assert factory.seen == []
    assert resolver.calls == []


async def test_explicit_default_ports_are_allowed():
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    factory = mock_factory(html_ok)
    await get("https://example.com:443/", resolver, factory)
    await get("http://example.com:80/", resolver, factory)
    assert len(factory.seen) == 2


async def test_redirect_to_a_private_address_is_refused():
    resolver = fake_resolver({"example.com": [PUBLIC_V4], "inside.example": ["192.168.0.10"]})

    def handler(request):
        if request.headers["host"] == "example.com":
            return httpx.Response(302, headers={"location": "http://inside.example/admin"})
        return html_ok(request)

    factory = mock_factory(handler)
    with pytest.raises(NotPublic):
        await get("https://example.com/", resolver, factory)
    assert [r.headers["host"] for r in factory.seen] == ["example.com"]


async def test_redirect_to_a_metadata_ip_literal_is_refused():
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})

    def handler(request):
        return httpx.Response(301, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    factory = mock_factory(handler)
    with pytest.raises(NotPublic):
        await get("https://example.com/", resolver, factory)
    assert len(factory.seen) == 1


async def test_public_redirect_is_followed_and_rechecked():
    resolver = fake_resolver({"example.com": [PUBLIC_V4], "www.example.org": ["1.1.1.1"]})

    def handler(request):
        if request.headers["host"] == "example.com":
            return httpx.Response(307, headers={"location": "https://www.example.org/final"})
        return html_ok(request)

    factory = mock_factory(handler)
    r = await get("http://example.com/start", resolver, factory)
    assert r.final_url == "https://www.example.org/final"
    assert resolver.calls == ["example.com", "www.example.org"]
    assert factory.seen[1].url.host == "1.1.1.1"
    assert factory.seen[1].extensions["sni_hostname"] == "www.example.org"


async def test_relative_redirect_keeps_the_host():
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})

    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(308, headers={"location": "/new"})
        return html_ok(request)

    factory = mock_factory(handler)
    r = await get("https://example.com/old", resolver, factory)
    assert r.final_url == "https://example.com/new"
    assert factory.seen[1].headers["host"] == "example.com"


async def test_dns_rebinding_connects_to_the_checked_ip():
    answers = [[PUBLIC_V4], ["127.0.0.1"]]
    calls = []

    async def rebinding(host):
        calls.append(host)
        return answers[min(len(calls) - 1, 1)]

    factory = mock_factory(html_ok)
    r = await get("https://rebind.example/", rebinding, factory)
    assert r.status == 200
    assert calls == ["rebind.example"]  # resolved once; never re-resolved at connect time
    (req,) = factory.seen
    assert req.url.host == PUBLIC_V4  # the connection goes to the IP that was checked
    assert req.headers["host"] == "rebind.example"


async def test_endless_body_is_stopped_at_the_cap():
    produced = 0

    async def endless():
        nonlocal produced
        while True:
            produced += 1024
            yield b"a" * 1024

    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=endless())

    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    r = await get("https://example.com/", resolver, mock_factory(handler), max_bytes=10_000)
    assert r.truncated is True
    assert len(r.body) == 10_000
    assert produced < 100_000


async def test_body_exactly_at_cap_is_not_truncated():
    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"x" * 100)

    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    r = await get("https://example.com/", resolver, mock_factory(handler), max_bytes=100)
    assert r.truncated is False and len(r.body) == 100


async def test_slow_trickle_times_out():
    async def trickle():
        while True:
            await asyncio.sleep(0.05)
            yield b"."

    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=trickle())

    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    loop = asyncio.get_running_loop()
    start = loop.time()
    with pytest.raises(FetchFailed) as e:
        await get("https://example.com/", resolver, mock_factory(handler), timeout_s=0.3)
    assert loop.time() - start < 2
    assert "too long" in str(e.value)


async def test_four_redirects_is_too_many():
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})

    def handler(request):
        n = int(request.url.path.strip("/") or 0)
        return httpx.Response(302, headers={"location": f"/{n + 1}"})

    factory = mock_factory(handler)
    with pytest.raises(FetchFailed) as e:
        await get("https://example.com/0", resolver, factory)
    assert "redirect" in str(e.value)
    assert len(factory.seen) == 4  # the original request plus 3 followed hops


async def test_three_redirects_is_fine():
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})

    def handler(request):
        n = int(request.url.path.strip("/"))
        if n < 3:
            return httpx.Response(302, headers={"location": f"/{n + 1}"})
        return html_ok(request)

    r = await get("https://example.com/0", resolver, mock_factory(handler))
    assert r.final_url == "https://example.com/3"


async def test_unsupported_content_type_is_refused_before_reading():
    def handler(request):
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNG")

    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    with pytest.raises(UnsupportedType) as e:
        await get("https://example.com/", resolver, mock_factory(handler))
    assert e.value.content_type == "image/png"


async def test_json_suffix_types_match_plus_json():
    def handler(request):
        return httpx.Response(
            200, headers={"content-type": "application/problem+json"}, content=b"{}"
        )

    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    r = await get(
        "https://example.com/",
        resolver,
        mock_factory(handler),
        accept=("application/json", "+json"),
    )
    assert r.content_type == "application/problem+json"


async def test_dns_failure_and_connect_failure_are_plain_sentences():
    factory = mock_factory(html_ok)
    with pytest.raises(FetchFailed) as e:
        await get("https://nowhere.example/", fake_resolver({}), factory)
    assert str(e.value).endswith(".")

    def boom(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(FetchFailed) as e:
        await get(
            "https://example.com/", fake_resolver({"example.com": [PUBLIC_V4]}), mock_factory(boom)
        )
    assert str(e.value).endswith(".")


async def test_credentials_in_the_url_are_not_forwarded():
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    factory = mock_factory(html_ok)
    await get("https://user:secret@example.com/", resolver, factory)
    (req,) = factory.seen
    assert "authorization" not in req.headers
    assert "secret" not in str(req.url)
