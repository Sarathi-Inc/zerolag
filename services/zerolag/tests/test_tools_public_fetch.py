"""Safe public fetch: only ever public addresses, pinned to the checked IP. No network."""

import asyncio
import gzip
import tracemalloc
import zlib

import httpx
import pytest

from zerolag.tools.public_fetch import (
    BAD_ENCODING,
    BAD_REDIRECT,
    CONNECT_TIMEOUT_S,
    NOT_PUBLIC,
    FetchFailed,
    NotPublic,
    UnsupportedType,
    default_client_factory,
    is_public_ip,
    public_get,
)

PUBLIC_V4 = "93.184.215.14"
PUBLIC_V6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"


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
        out = handler(request)
        return as_network(await out if asyncio.iscoroutine(out) else out)

    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(wrapped), trust_env=False)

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


# --- fix round 1: bounded decompression -------------------------------------------------


def _gzip_zeros(n: int) -> bytes:
    c = zlib.compressobj(9, zlib.DEFLATED, 31)
    block = b"\0" * (1 << 20)
    return b"".join([c.compress(block) for _ in range(n >> 20)] + [c.flush()])


def _encoded_reply(body: bytes, encoding: str, pulled: list[int]):
    async def chunks():
        for i in range(0, len(body), 65536):
            pulled.append(i)
            yield body[i : i + 65536]

    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/plain", "content-encoding": encoding},
            content=chunks(),
        )

    return handler


async def test_we_ask_for_identity_encoding():
    factory = mock_factory(html_ok)
    await get("https://example.com/", fake_resolver({"example.com": [PUBLIC_V4]}), factory)
    assert factory.seen[0].headers["accept-encoding"] == "identity"


async def test_stacked_gzip_bomb_is_refused_before_reading():
    inner = _gzip_zeros(256 << 20)  # 256 MiB of zeros
    body = gzip.compress(inner, 9)  # a second layer: ~1-2 KB on the wire
    pulled: list[int] = []
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    tracemalloc.start()
    try:
        with pytest.raises(FetchFailed) as e:
            await get(
                "https://example.com/",
                resolver,
                mock_factory(_encoded_reply(body, "gzip, gzip", pulled)),
                max_bytes=256 * 1024,
            )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert str(e.value) == BAD_ENCODING == "That page used an encoding Zerolag can't read."
    assert pulled == []
    assert peak < 16 << 20


@pytest.mark.parametrize("encoding", ["br", "zstd", "compress", "gzip, deflate", "foo"])
async def test_other_encodings_are_refused(encoding):
    with pytest.raises(FetchFailed) as e:
        await get(
            "https://example.com/",
            fake_resolver({"example.com": [PUBLIC_V4]}),
            mock_factory(_encoded_reply(b"xxxx", encoding, [])),
        )
    assert str(e.value) == BAD_ENCODING


async def test_single_gzip_bomb_stops_at_the_cap():
    body = _gzip_zeros(256 << 20)  # ~256 KB on the wire, 256 MiB decoded
    pulled: list[int] = []
    tracemalloc.start()
    try:
        r = await get(
            "https://example.com/",
            fake_resolver({"example.com": [PUBLIC_V4]}),
            mock_factory(_encoded_reply(body, "gzip", pulled)),
            max_bytes=256 * 1024,
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert r.truncated is True
    assert r.body == b"\0" * (256 * 1024)
    assert len(pulled) == 1  # the first 64 KB chunk already decodes past the cap
    assert peak < 16 << 20


@pytest.mark.parametrize(
    ("encoding", "encode"),
    [
        ("gzip", lambda b: gzip.compress(b)),
        ("x-gzip", lambda b: gzip.compress(b)),
        ("deflate", lambda b: zlib.compress(b)),
        ("identity", lambda b: b),
        ("", lambda b: b),
    ],
)
async def test_one_layer_is_decoded(encoding, encode):
    text = b"hello world " * 1000
    r = await get(
        "https://example.com/",
        fake_resolver({"example.com": [PUBLIC_V4]}),
        mock_factory(_encoded_reply(encode(text), encoding, [])),
    )
    assert r.body == text and r.truncated is False


async def test_gzip_body_exactly_at_cap_is_not_truncated():
    r = await get(
        "https://example.com/",
        fake_resolver({"example.com": [PUBLIC_V4]}),
        mock_factory(_encoded_reply(gzip.compress(b"y" * 1000), "gzip", [])),
        max_bytes=1000,
    )
    assert r.body == b"y" * 1000 and r.truncated is False


async def test_identity_body_over_the_cap_reads_only_raw_bytes():
    pulled: list[int] = []
    r = await get(
        "https://example.com/",
        fake_resolver({"example.com": [PUBLIC_V4]}),
        mock_factory(_encoded_reply(b"z" * (1 << 20), "identity", pulled)),
        max_bytes=100_000,
    )
    assert r.truncated is True and len(r.body) == 100_000
    assert len(pulled) == 2


async def test_corrupt_gzip_is_a_plain_sentence():
    with pytest.raises(FetchFailed) as e:
        await get(
            "https://example.com/",
            fake_resolver({"example.com": [PUBLIC_V4]}),
            mock_factory(_encoded_reply(b"\x1f\x8bnot really gzip", "gzip", [])),
        )
    assert str(e.value) == BAD_ENCODING


# --- fix round 1: odd redirects ---------------------------------------------------------


@pytest.mark.parametrize(
    "location",
    [
        "data:text/html,hi",
        "https:127.0.0.1",
        "http:\\\\127.0.0.1\\",
        "http:/127.0.0.1/",
        "//127.0.0.1/x",
        "/\\127.0.0.1/",
        "\\\\127.0.0.1/",
        "http://example.com/\r\nX: y",
        "http://[::1",
        "http://exa mple.com/",
        "",
    ],
)
async def test_odd_redirect_locations_never_escape(location):
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})

    def handler(request):
        if len(factory.seen) == 1:
            return httpx.Response(302, headers={"location": location})
        return html_ok(request)

    factory = mock_factory(handler)
    try:
        r = await get("http://example.com/a/b", resolver, factory)
    except NotPublic:
        pass
    except FetchFailed as e:
        assert str(e) in (BAD_REDIRECT, "That address redirected too many times.")
    else:
        assert r.status == 200
    assert all(is_public_ip(req.url.host) for req in factory.seen)


async def test_invalid_url_raised_during_send_is_a_bad_redirect(monkeypatch):
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})

    def handler(request):
        if len(factory.seen) == 1:
            return httpx.Response(302, headers={"location": "/next"})
        raise httpx.InvalidURL("bad")

    factory = mock_factory(handler)
    with pytest.raises(FetchFailed) as e:
        await get("http://example.com/", resolver, factory)
    assert str(e.value) == BAD_REDIRECT


async def test_invalid_start_url_is_a_bad_address():
    with pytest.raises(FetchFailed) as e:
        await get("http://[::1", fake_resolver({}), mock_factory(html_ok))
    assert str(e.value) == "That isn't a valid web address."


# --- fix round 1: client, hostnames, addresses, error bodies ----------------------------


async def test_a_client_that_trusts_the_environment_is_rejected():
    def factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(html_ok), trust_env=True)

    with pytest.raises(RuntimeError):
        await get("https://example.com/", fake_resolver({"example.com": [PUBLIC_V4]}), factory)


def test_default_client_has_no_proxy_env_and_no_short_timeout():
    client = default_client_factory()
    assert client.trust_env is False
    assert client.follow_redirects is False
    assert client.timeout.connect == CONNECT_TIMEOUT_S == 5
    assert client.timeout.read is None and client.timeout.pool is None


@pytest.mark.parametrize("host", ["bad.cafe", "abc.de", "face.de", "0x.example.com", "a1.b2"])
async def test_hex_looking_names_are_allowed(host):
    factory = mock_factory(html_ok)
    await get(f"https://{host}/", fake_resolver({host: [PUBLIC_V4]}), factory)
    assert factory.seen[0].headers["host"] == host


@pytest.mark.parametrize("host", ["1.2.3.0x4", "foo.0x", "foo.0x1f", "example.123", "127.0.1"])
async def test_names_ending_in_a_number_are_refused(host):
    resolver = fake_resolver({host: [PUBLIC_V4]})
    with pytest.raises(NotPublic):
        await get(f"https://{host}/", resolver, mock_factory(html_ok))
    assert resolver.calls == []


async def test_each_checked_address_is_tried_in_turn():
    def handler(request):
        if request.url.host == "1.1.1.1":
            raise httpx.ConnectError("refused")
        return html_ok(request)

    factory = mock_factory(handler)
    r = await get(
        "https://example.com/", fake_resolver({"example.com": ["1.1.1.1", "8.8.8.8"]}), factory
    )
    assert r.status == 200
    assert [req.url.host for req in factory.seen] == ["1.1.1.1", "8.8.8.8"]


async def test_all_addresses_failing_is_a_plain_sentence():
    def handler(request):
        raise httpx.ConnectError("refused")

    factory = mock_factory(handler)
    with pytest.raises(FetchFailed) as e:
        await get(
            "https://example.com/", fake_resolver({"example.com": ["1.1.1.1", "8.8.8.8"]}), factory
        )
    assert str(e.value) == "Zerolag couldn't reach that address."
    assert len(factory.seen) == 2


async def test_error_bodies_can_be_left_unread():
    pulled: list[int] = []

    async def endless():
        while True:
            pulled.append(1)
            yield b"x" * 1024

    def handler(request):
        return httpx.Response(404, headers={"content-type": "image/png"}, content=endless())

    r = await get(
        "https://example.com/",
        fake_resolver({"example.com": [PUBLIC_V4]}),
        mock_factory(handler),
        read_error_body=False,
    )
    assert (r.status, r.body, r.truncated) == (404, b"", False)
    assert pulled == []


# --- fix round 2 --------------------------------------------------------------------------


async def test_gzip_stream_without_an_end_is_truncated():
    whole = gzip.compress(b"q" * 5000)
    r = await get(
        "https://example.com/",
        fake_resolver({"example.com": [PUBLIC_V4]}),
        mock_factory(_encoded_reply(whole[: len(whole) // 2], "gzip", [])),
    )
    assert r.truncated is True
    assert set(r.body) <= {ord("q")}


class _SubclassedTransport(httpx.AsyncHTTPTransport):
    pass


class _SubclassedMock(httpx.MockTransport):
    pass


@pytest.mark.parametrize(
    "make",
    [
        lambda: httpx.AsyncClient(trust_env=False, proxy="http://10.0.0.1:3128"),
        lambda: httpx.AsyncClient(
            trust_env=False,
            mounts={"all://": httpx.AsyncHTTPTransport(proxy="http://10.0.0.1:3128")},
        ),
        lambda: httpx.AsyncClient(
            trust_env=False, transport=httpx.AsyncHTTPTransport(proxy="https://10.0.0.1:3128")
        ),
        lambda: httpx.AsyncClient(trust_env=False, transport=httpx.AsyncBaseTransport()),
        lambda: httpx.AsyncClient(trust_env=False, transport=_SubclassedTransport()),
        lambda: httpx.AsyncClient(trust_env=False, transport=_SubclassedMock(html_ok)),
        lambda: httpx.AsyncClient(
            trust_env=False, transport=httpx.AsyncHTTPTransport(uds="/tmp/docker.sock")
        ),
    ],
)
async def test_clients_that_could_route_around_pinning_are_rejected(make):
    with pytest.raises(RuntimeError):
        await get("https://example.com/", fake_resolver({"example.com": [PUBLIC_V4]}), make)


async def test_a_connect_timeout_falls_through_to_the_next_address():
    def handler(request):
        if request.url.host == "1.1.1.1":
            raise httpx.ConnectTimeout("blackholed")
        return html_ok(request)

    factory = mock_factory(handler)
    resolver = fake_resolver({"example.com": ["1.1.1.1", "8.8.8.8"]})
    r = await get("https://example.com/", resolver, factory)
    assert r.status == 200
    assert [req.url.host for req in factory.seen] == ["1.1.1.1", "8.8.8.8"]


async def test_location_errors_are_recognised_by_type_not_text():
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})

    def handler(request):
        raise httpx.RemoteProtocolError("Invalid URL in location header: spoofed text.")

    with pytest.raises(FetchFailed) as e:
        await get("http://example.com/", resolver, mock_factory(handler))
    assert str(e.value) == "Zerolag couldn't reach that address."


async def test_an_empty_gzip_body_is_not_truncated():
    r = await get(
        "https://example.com/",
        fake_resolver({"example.com": [PUBLIC_V4]}),
        mock_factory(_encoded_reply(b"", "gzip", [])),
    )
    assert (r.body, r.truncated) == (b"", False)
