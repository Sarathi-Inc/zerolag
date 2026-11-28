"""Safe outbound HTTP GET to public internet addresses only.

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
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

import httpx

NOT_PUBLIC = "That address isn't public, so Zerolag won't open it."

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_PORTS = {80, 443}
REFUSED_SUFFIXES = (".local", ".internal", ".localhost")
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
USER_AGENT = "Zerolag/0.1 (+public fetch)"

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
_NUMERICISH = re.compile(r"^[0-9a-fx.]+$")  # 127.1, 0x7f.1, 2130706433 ...


class NotPublic(Exception):
    """The destination is not a public internet address."""

    def __init__(self, sentence: str = NOT_PUBLIC):
        super().__init__(sentence)


class FetchFailed(Exception):
    """The fetch could not complete; the message is a plain sentence."""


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
    # trust_env=False: an HTTP(S)_PROXY from the environment would bypass IP pinning.
    return httpx.AsyncClient(trust_env=False, follow_redirects=False)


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
        raise FetchFailed("That isn't a valid web address.") from None
    if not url.scheme:
        raise FetchFailed("That isn't a valid web address.")
    if url.scheme not in ALLOWED_SCHEMES:
        raise NotPublic()
    host = raw_host.lower().rstrip(".")
    if not host:
        raise FetchFailed("That isn't a valid web address.")
    port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise NotPublic()
    literal = _ip_literal(host)
    if literal is not None:
        if not is_public_ip(literal):
            raise NotPublic()
        return url, literal, literal
    if (
        "." not in host
        or host == "localhost"
        or host.endswith(REFUSED_SUFFIXES)
        or _NUMERICISH.match(host)
        or not all(_HOST_LABEL.match(label) for label in host.split("."))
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
        if pattern.startswith("+") and content_type.endswith(pattern):
            return True
        if content_type == pattern:
            return True
    return False


async def _one_hop(
    url: httpx.URL,
    host: str,
    ip: str,
    client: httpx.AsyncClient,
    *,
    max_bytes: int,
    accept: tuple[str, ...],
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
            "Accept-Encoding": "gzip, deflate",
        },
        extensions=extensions,
    )
    response = await client.send(request, stream=True, follow_redirects=False)
    try:
        if response.status_code in REDIRECT_STATUSES and "location" in response.headers:
            return None, response.headers["location"]
        header = response.headers.get("content-type", "")
        content_type = header.split(";", 1)[0].strip().lower()
        if not _type_matches(content_type, accept):
            raise UnsupportedType(content_type)
        chunks: list[bytes] = []
        size = 0
        truncated = False
        async for chunk in response.aiter_bytes():
            if size + len(chunk) > max_bytes:
                chunks.append(chunk[: max_bytes - size])
                size = max_bytes
                truncated = True
                break
            chunks.append(chunk)
            size += len(chunk)
        return FetchResult(
            str(url),
            response.status_code,
            content_type,
            b"".join(chunks),
            truncated,
            _charset(header),
        ), None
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
) -> FetchResult:
    """GET a public URL. Raises NotPublic on refusal and FetchFailed on failure."""
    try:
        async with asyncio.timeout(timeout_s):
            current: str | httpx.URL = url
            for _hop in range(max_redirects + 1):
                parsed, host, literal = _check_url(current)
                ip = literal or (await _resolve(resolver, host))[0]
                # A fresh client per hop: pooled connections are keyed by IP, so reusing
                # one would carry another name's TLS session (SNI and certificate) over.
                async with client_factory() as client:
                    result, location = await _one_hop(
                        parsed, host, ip, client, max_bytes=max_bytes, accept=accept
                    )
                if result is not None:
                    return result
                try:
                    current = parsed.join(location)
                except (httpx.InvalidURL, UnicodeError, ValueError):
                    raise FetchFailed("That address redirected somewhere invalid.") from None
            raise FetchFailed("That address redirected too many times.")
    except TimeoutError:
        raise FetchFailed("That address took too long to answer.") from None
    except httpx.TimeoutException:
        raise FetchFailed("That address took too long to answer.") from None
    except httpx.HTTPError:
        raise FetchFailed("Zerolag couldn't reach that address.") from None
