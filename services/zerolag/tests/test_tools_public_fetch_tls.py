"""Real TLS through public_get, with no network: a local CA and a server on 127.0.0.1.

The production checks stay intact: DNS (faked) answers a *public* IP, and a test-only
httpcore network backend maps that one IP to the local server. So this proves that the
connection is pinned to the checked IP, that SNI and Host carry the name, and that the
certificate is verified against the name — while 127.0.0.1 itself is still refused.
"""

import asyncio
import datetime as dt
import ssl

import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from zerolag.tools.public_fetch import FetchFailed, NotPublic, public_get

PUBLIC = "93.184.215.14"


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _pem_pair(tmp_path):
    now = dt.datetime.now(dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = (
        x509.CertificateBuilder()
        .subject_name(_name("Zerolag test CA"))
        .issuer_name(_name("Zerolag test CA"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(_name("pinned.example"))
        .issuer_name(ca.subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("pinned.example")]), False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    ca_pem = tmp_path / "ca.pem"
    ca_pem.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    leaf_pem = tmp_path / "leaf.pem"
    leaf_pem.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_pem = tmp_path / "leaf.key"
    key_pem.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca_pem, leaf_pem, key_pem


class _MapPublicIpToLocal(httpcore.AsyncNetworkBackend):
    """Test-only: a TCP connect to PUBLIC:443 lands on the local TLS server."""

    def __init__(self, local_port: int):
        self.inner = httpcore.AnyIOBackend()
        self.local_port = local_port
        self.connects: list[tuple[str, int]] = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.connects.append((host, port))
        if (host, port) != (PUBLIC, 443):
            raise httpcore.ConnectError(f"test backend only maps {PUBLIC}:443")
        return await self.inner.connect_tcp("127.0.0.1", self.local_port, timeout=timeout)

    async def sleep(self, seconds):
        await self.inner.sleep(seconds)


@pytest.fixture
async def tls_server(tmp_path):
    ca_pem, leaf_pem, key_pem = _pem_pair(tmp_path)
    sni_seen: list[str | None] = []
    heads: list[bytes] = []
    sctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    sctx.load_cert_chain(leaf_pem, key_pem)
    sctx.sni_callback = lambda sock, name, ctx: sni_seen.append(name)

    async def handle(reader, writer):
        try:
            heads.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n"
                b"Connection: close\r\n\r\nok"
            )
            await writer.drain()
        except (ssl.SSLError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=sctx)
    port = server.sockets[0].getsockname()[1]
    backend = _MapPublicIpToLocal(port)
    cctx = ssl.create_default_context(cafile=str(ca_pem))

    def factory():
        transport = httpx.AsyncHTTPTransport(verify=cctx)
        transport._pool._network_backend = backend  # test-only hook
        return httpx.AsyncClient(transport=transport, trust_env=False, timeout=None)

    try:
        yield {"factory": factory, "backend": backend, "sni": sni_seen, "heads": heads}
    finally:
        server.close()
        await server.wait_closed()


async def _resolver_to(ip):
    async def resolve(host):
        return [ip]

    return resolve


async def test_tls_is_pinned_and_verified_against_the_name(tls_server):
    r = await public_get(
        "https://pinned.example/hello",
        resolver=await _resolver_to(PUBLIC),
        client_factory=tls_server["factory"],
        max_bytes=100,
        timeout_s=5,
        accept=("text/plain",),
    )
    assert (r.status, r.body) == (200, b"ok")
    assert tls_server["backend"].connects == [(PUBLIC, 443)]
    assert tls_server["sni"] == ["pinned.example"]
    assert b"\r\nhost: pinned.example\r\n" in tls_server["heads"][0].lower()


async def test_a_certificate_for_another_name_is_rejected(tls_server):
    with pytest.raises(FetchFailed) as e:
        await public_get(
            "https://other.example/",
            resolver=await _resolver_to(PUBLIC),
            client_factory=tls_server["factory"],
            max_bytes=100,
            timeout_s=5,
            accept=("text/plain",),
        )
    assert str(e.value) == "Zerolag couldn't reach that address."
    assert tls_server["sni"] == ["other.example"]
    assert tls_server["heads"] == []  # no request was sent over the unverified connection


async def test_the_local_server_itself_is_still_refused(tls_server):
    for url, ip in [("https://pinned.example/", "127.0.0.1"), ("https://127.0.0.1/", None)]:
        with pytest.raises(NotPublic):
            await public_get(
                url,
                resolver=await _resolver_to(ip),
                client_factory=tls_server["factory"],
                max_bytes=100,
                timeout_s=5,
                accept=("text/plain",),
            )
    assert tls_server["backend"].connects == []
