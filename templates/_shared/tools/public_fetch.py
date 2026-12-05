"""Vendored from Zerolag's services/zerolag/zerolag/tools/public_fetch.py: keep identical (templates/test_vendored_tools.py checks).

Safe outbound HTTP GET to public internet addresses only.

Agents are steered by untrusted text, so any URL they hand us may point at something
private (the metadata service, a database, another container). `public_get`:

1. parses the URL and checks scheme (http/https), port (80/443) and hostname rules;
2. resolves every A/AAAA answer and refuses if any one is not public;
3. connects to the checked IP itself (the URL host is replaced by the IP; the Host
   header and TLS SNI carry the name, and the certificate is verified against the name),
   so a second DNS lookup can't swap in a private address (DNS rebinding);
4. streams the body up to `max_bytes`;
5. follows redirects by hand, re-running all of the above for every hop.

Depends on the standard library and httpx only (no zerolag imports) so it can be copied
into generated agent packages.
"""

import asyncio
import inspect
import ipaddress
import re
import socket
import zlib
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

import httpcore
import httpx

NOT_PUBLIC = "That address isn't public, so Zerolag won't open it."

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_PORTS = {80, 443}
REFUSED_SUFFIXES = (".local", ".internal", ".localhost")
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
USER_AGENT = "Zerolag/0.1 (+public fetch)"
CONNECT_TIMEOUT_S = 5.0  # per address, so a blackholed first answer falls through

_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_METADATA = {
    ipaddress.ip_address("169.254.169.254"),  # AWS, GCP, Azure, ...
    ipaddress.ip_address("169.254.170.2"),  # ECS task metadata
    ipaddress.ip_address("100.100.100.200"),  # Alibaba Cloud
    ipaddress.ip_address("fd00:ec2::254"),  # AWS IPv6
}
_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
# WHATWG URL "ends in a number": a host whose last label is all digits or 0x-hex is
# parsed as IPv4 (127.1, 0x7f.1, 1.2.3.0x4); we refuse those forms outright.
_ENDS_IN_NUMBER = re.compile(r"^(?:[0-9]+|0x[0-9a-f]*)$")


class NotPublic(Exception):
    """The destination is not a public internet address."""

    def __init__(self, sentence: str = NOT_PUBLIC):
        super().__init__(sentence)


class FetchFailed(Exception):
    """The fetch could not complete; the message is a plain sentence."""


BAD_ENCODING = "That page used an encoding Zerolag can't read."
BAD_REDIRECT = "That address redirected somewhere invalid."
BAD_URL = "That isn't a valid web address."


class UnsupportedType(FetchFailed):
    """The reply's content type is not one the caller accepts."""

    def __init__(self, content_type: str):
        self.content_type = content_type
        super().__init__(
            f"That address returned {content_type or 'an unknown type'}, which isn't supported."
        )


@dataclass
class FetchResult:
    final_url: str
    status: int
    content_type: str
    body: bytes
    truncated: bool
    charset: str | None = None  # from the Content-Type header, if given


def _charset(header: str) -> str | None:
    for part in header.split(";")[1:]:
        key, _, value = part.strip().partition("=")
        if key.strip().lower() == "charset" and value.strip():
            return value.strip().strip("\"'")
    return None


Resolver = Callable[[str], Awaitable[Iterable[str]] | Iterable[str]]


def _embedded_v4(ip: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    out = []
    if ip.ipv4_mapped is not None:
        out.append(ip.ipv4_mapped)
    if ip.sixtofour is not None:
        out.append(ip.sixtofour)
    if ip.teredo is not None:
        out.extend(ip.teredo)
    if ip in _NAT64 or ip in _NAT64_LOCAL:
        out.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    # IPv4-compatible (deprecated ::a.b.c.d)
    if int(ip) >> 32 == 0 and int(ip) > 1:
        out.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return out


def _addr_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or ip in _METADATA
        or not ip.is_global
    ):
        return False
    if ip.version == 4 and ip in _CGNAT:
        return False
    return not (ip.version == 6 and ip.is_site_local)


def is_public_ip(value: str) -> bool:
    """True only if `value` is an IP address that is public, including any IPv4 it wraps."""
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])  # drop an IPv6 zone id
    except ValueError:
        return False
    candidates = [ip]
    if ip.version == 6:
        candidates += _embedded_v4(ip)
    return all(_addr_is_public(c) for c in candidates)


async def system_resolver(host: str) -> list[str]:
    """Every A/AAAA answer for host, via the OS resolver."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for *_, sockaddr in infos:
        if sockaddr[0] not in seen:
            seen.append(sockaddr[0])
    return seen


def default_client_factory() -> httpx.AsyncClient:
    """The client for public fetches. trust_env=False: an HTTP(S)_PROXY from the
    environment would bypass IP pinning. No httpx timeout: `public_get` enforces one
    overall deadline with asyncio.timeout, so httpx's 5 s default can't undercut it."""
    return httpx.AsyncClient(
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(None, connect=CONNECT_TIMEOUT_S),
    )


def _check_client(client: httpx.AsyncClient) -> None:
    """Refuse a client that could route around the IP pinning: environment proxies,
    a configured proxy or mounts, a Unix socket, or any transport other than exactly
    httpx's own (or httpx.MockTransport, so tests can fake the network)."""
    transport = getattr(client, "_transport", None)
    pool = getattr(transport, "_pool", None)
    plain = (
        type(transport) is httpx.AsyncHTTPTransport
        and type(pool) is httpcore.AsyncConnectionPool
        and getattr(pool, "_uds", None) is None
    )
    if (
        client.trust_env
        or getattr(client, "_mounts", None)
        or not (plain or type(transport) is httpx.MockTransport)
    ):
        raise RuntimeError("public_get needs a plain client: trust_env=False, no proxy, no mounts")


def _ip_literal(host: str) -> str | None:
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        return None


def _check_url(raw: str | httpx.URL) -> tuple[httpx.URL, str, str | None]:
    """Return (url, hostname, ip_literal_or_None) or raise NotPublic / FetchFailed."""
    try:
        url = httpx.URL(raw) if isinstance(raw, str) else raw
        url = url.copy_with(username=None, password=None)  # never forward credentials
        raw_host = url.raw_host.decode("ascii")
    except (httpx.InvalidURL, UnicodeError, TypeError, ValueError):
        raise FetchFailed(BAD_URL) from None
    if not url.scheme:
        raise FetchFailed(BAD_URL)
    if url.scheme not in ALLOWED_SCHEMES:
        raise NotPublic()
    host = raw_host.lower().rstrip(".")
    if not host:
        raise FetchFailed(BAD_URL)
    port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise NotPublic()
    literal = _ip_literal(host)
    if literal is not None:
        if not is_public_ip(literal):
            raise NotPublic()
        return url, literal, literal
    labels = host.split(".")
    if (
        len(labels) < 2
        or host == "localhost"
        or host.endswith(REFUSED_SUFFIXES)
        or _ENDS_IN_NUMBER.match(labels[-1])
        or not all(_HOST_LABEL.match(label) for label in labels)
    ):
        raise NotPublic()
    return url, host, None


async def _resolve(resolver: Resolver, host: str) -> list[str]:
    try:
        answers = resolver(host)
        if inspect.isawaitable(answers):
            answers = await answers
        answers = [str(a) for a in answers]
    except (OSError, UnicodeError):
        answers = []
    if not answers:
        raise FetchFailed("That address couldn't be found.")
    if not all(is_public_ip(a) for a in answers):
        raise NotPublic()
    return answers


def _type_matches(content_type: str, accept: tuple[str, ...]) -> bool:
    for pattern in accept:
        if pattern == "*/*":
            return True
        if pattern.startswith("+") and content_type.endswith(pattern):
            return True
        if content_type == pattern:
            return True
    return False


def _decoder(content_encoding: str):
    """A zlib decompressor for one gzip/deflate layer, None for identity; else refuse.
    Stacked encodings (`gzip, gzip`) are refused: each layer multiplies a bomb."""
    layers = [e.strip().lower() for e in content_encoding.split(",") if e.strip()]
    layers = [e for e in layers if e != "identity"]
    if not layers:
        return None
    if len(layers) == 1 and layers[0] in ("gzip", "x-gzip"):
        return zlib.decompressobj(16 + zlib.MAX_WBITS)
    if len(layers) == 1 and layers[0] == "deflate":
        return zlib.decompressobj(32 + zlib.MAX_WBITS)  # zlib-wrapped (auto header)
    raise FetchFailed(BAD_ENCODING)


async def _read_capped(response: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    """Read RAW bytes (no httpx decoding) up to max_bytes; decode at most one
    gzip/deflate layer ourselves, never producing more than max_bytes."""
    decoder = _decoder(response.headers.get("content-encoding", ""))
    out: list[bytes] = []
    size = 0  # decoded bytes kept
    raw_size = 0
    try:
        async for chunk in response.aiter_raw():
            raw_size += len(chunk)
            if raw_size > max_bytes:
                chunk = chunk[: len(chunk) - (raw_size - max_bytes)]
            if decoder is None:
                data = chunk
            else:
                data = b""
                pending = chunk
                while pending and size + len(data) <= max_bytes and not decoder.eof:
                    piece = decoder.decompress(pending, max_bytes - size - len(data) + 1)
                    if not piece and len(decoder.unconsumed_tail) == len(pending):
                        break  # no progress
                    data += piece
                    pending = decoder.unconsumed_tail
            if size + len(data) > max_bytes:
                out.append(data[: max_bytes - size])
                return b"".join(out), True
            out.append(data)
            size += len(data)
            if raw_size > max_bytes:
                return b"".join(out), True
            if decoder is not None and decoder.eof:
                return b"".join(out), False
        if decoder is not None and not decoder.eof and raw_size:
            # The stream ended before the compressed data did: keep what decoded, but
            # say it was cut short.
            rest = decoder.flush(max_bytes - size + 1)
            out.append(rest[: max_bytes - size])
            return b"".join(out), True
    except zlib.error:
        raise FetchFailed(BAD_ENCODING) from None
    return b"".join(out), False


async def _one_hop(
    url: httpx.URL,
    host: str,
    ip: str,
    client: httpx.AsyncClient,
    *,
    max_bytes: int,
    accept: tuple[str, ...],
    read_error_body: bool = True,
) -> tuple[FetchResult | None, str | None]:
    """Fetch one hop pinned to `ip`. Returns (result, None) or (None, redirect_location)."""
    pinned = url.copy_with(host=ip)
    host_header = f"[{host}]" if ":" in host else host  # IPv6 literal
    if url.port is not None:
        host_header = f"{host_header}:{url.port}"
    extensions = {"sni_hostname": host} if url.scheme == "https" else {}
    accept_header = ", ".join(a for a in accept if not a.startswith("+")) or "*/*"
    request = client.build_request(
        "GET",
        pinned,
        headers={
            "Host": host_header,
            "User-Agent": USER_AGENT,
            "Accept": accept_header,
            "Accept-Encoding": "identity",
        },
        extensions=extensions,
    )
    response = await client.send(request, stream=True, follow_redirects=False)
    try:
        if response.status_code in REDIRECT_STATUSES and "location" in response.headers:
            return None, response.headers["location"]
        header = response.headers.get("content-type", "")
        content_type = header.split(";", 1)[0].strip().lower()
        status = response.status_code
        if status >= 400 and not read_error_body:
            return FetchResult(str(url), status, content_type, b"", False, _charset(header)), None
        if not _type_matches(content_type, accept):
            raise UnsupportedType(content_type)
        body, truncated = await _read_capped(response, max_bytes)
        return FetchResult(str(url), status, content_type, body, truncated, _charset(header)), None
    finally:
        await response.aclose()


async def public_get(
    url: str,
    *,
    resolver: Resolver,
    client_factory: Callable[[], httpx.AsyncClient],
    max_bytes: int,
    timeout_s: float,
    max_redirects: int = 3,
    accept: tuple[str, ...],
    read_error_body: bool = True,
    schemes: tuple[str, ...] | None = None,
) -> FetchResult:
    """GET a public URL. Raises NotPublic on refusal and FetchFailed on failure.

    With read_error_body=False, a 4xx/5xx reply comes back with an empty body unread.
    `schemes` narrows the allowed schemes (e.g. https only) for the URL and every redirect.
    `accept` may hold "*/*" for any type."""
    try:
        async with asyncio.timeout(timeout_s):
            current: str | httpx.URL = url
            for hop in range(max_redirects + 1):
                invalid = BAD_REDIRECT if hop else BAD_URL
                try:
                    parsed, host, literal = _check_url(current)
                except FetchFailed:
                    raise FetchFailed(invalid) from None
                if schemes is not None and parsed.scheme not in schemes:
                    raise NotPublic()
                ips = [literal] if literal else await _resolve(resolver, host)
                result, location = await _try_addresses(
                    parsed,
                    host,
                    ips,
                    client_factory,
                    invalid=invalid,
                    max_bytes=max_bytes,
                    accept=accept,
                    read_error_body=read_error_body,
                )
                if result is not None:
                    return result
                try:
                    current = parsed.join(location)
                except (httpx.InvalidURL, UnicodeError, TypeError, ValueError):
                    raise FetchFailed(BAD_REDIRECT) from None
            raise FetchFailed("That address redirected too many times.")
    except TimeoutError:
        raise FetchFailed("That address took too long to answer.") from None
    except httpx.TimeoutException:
        raise FetchFailed("That address took too long to answer.") from None
    except httpx.HTTPError:
        raise FetchFailed("Zerolag couldn't reach that address.") from None


async def _try_addresses(parsed, host, ips, client_factory, *, invalid, **hop_kw):
    """Connect to each checked (public) address in turn until one accepts the connection.
    A fresh client per attempt: pooled connections are keyed by IP, so reusing one would
    carry another name's TLS session (SNI and certificate) over."""
    for i, ip in enumerate(ips):
        client = client_factory()
        try:
            _check_client(client)
        except RuntimeError:
            await client.aclose()
            raise
        try:
            async with client:
                return await _one_hop(parsed, host, ip, client, **hop_kw)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if i == len(ips) - 1:
                raise
        except httpx.InvalidURL:
            # Our pinned URL is already validated; httpx raises this from send() when it
            # pre-builds `next_request` from an unparseable Location (even with
            # follow_redirects=False).
            raise FetchFailed(BAD_REDIRECT) from None
        except httpx.RemoteProtocolError as e:
            # httpx re-raises an unparseable Location as RemoteProtocolError while handling InvalidURL.
            if isinstance(e.__cause__ or e.__context__, httpx.InvalidURL):
                raise FetchFailed(BAD_REDIRECT) from None
            raise
        except (httpx.UnsupportedProtocol, UnicodeError, ValueError):
            raise FetchFailed(invalid) from None
        except httpx.StreamError:  # e.g. a transport that pre-read the body
            raise FetchFailed("Zerolag couldn't reach that address.") from None
    raise FetchFailed("That address couldn't be found.")
