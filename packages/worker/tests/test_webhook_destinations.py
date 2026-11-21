"""Where a webhook may go, and how it's signed (ADR 0012 §7, #142, acceptance #27)."""

import datetime
import ipaddress
import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agent_worker.webhooks import DestinationPolicy, DestinationRefused, send, signature, verify


def resolving(*addresses):
    calls = []

    async def resolver(host, port):
        calls.append(host)
        return list(addresses)

    resolver.calls = calls
    return resolver


PUBLIC = "93.184.216.34"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",  # loopback
        "10.1.2.3",  # private
        "172.16.0.9",
        "192.168.1.1",
        "169.254.169.254",  # cloud metadata
        "169.254.10.10",  # link-local
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",  # unspecified  # noqa: S104 - an address to refuse, not to bind
        "224.0.0.251",  # multicast
        "240.0.0.1",  # reserved
        "::1",
        "fc00::1",  # unique local
        "fe80::1",  # link-local
        "::ffff:10.0.0.1",  # an IPv4-mapped private address
        "fd00:ec2::254",  # AWS metadata over IPv6
    ],
)
async def test_internal_addresses_are_refused(address):
    policy = DestinationPolicy(resolver=resolving(address))
    with pytest.raises(DestinationRefused, match="may not reach"):
        await policy.check("https://hooks.example.com/in")


async def test_a_name_with_any_internal_address_is_refused():
    policy = DestinationPolicy(resolver=resolving(PUBLIC, "10.0.0.7"))
    with pytest.raises(DestinationRefused, match=r"10\.0\.0\.7"):
        await policy.check("https://hooks.example.com/in")


async def test_a_public_https_destination_is_accepted():
    destination = await DestinationPolicy(resolver=resolving(PUBLIC)).check(
        "https://Hooks.Example.com:8443/in?x=1"
    )
    assert (destination.host, destination.port, destination.path) == (
        "hooks.example.com",
        8443,
        "/in?x=1",
    )
    assert destination.addresses == (PUBLIC,)


@pytest.mark.parametrize(
    "url, message",
    [
        ("http://hooks.example.com/in", "https"),
        ("ftp://hooks.example.com/in", "https"),
        ("https://user:pass@hooks.example.com/in", "credentials"),
        ("https:///in", "needs a host"),
    ],
)
async def test_the_url_itself_is_checked(url, message):
    with pytest.raises(DestinationRefused, match=message):
        await DestinationPolicy(resolver=resolving(PUBLIC)).check(url)


async def test_an_operator_can_allow_an_internal_network_but_never_metadata():
    policy = DestinationPolicy(
        allowed_networks=["10.20.0.0/16", "169.254.0.0/16"], resolver=resolving("10.20.1.5")
    )
    assert (await policy.check("https://receiver.internal/in")).addresses == ("10.20.1.5",)
    policy.resolver = resolving("169.254.169.254")
    with pytest.raises(DestinationRefused):
        await policy.check("https://receiver.internal/in")


async def test_names_that_really_resolve_inside_are_refused():
    with pytest.raises(DestinationRefused):
        await DestinationPolicy().check("https://localhost/in")


def test_a_signature_covers_the_timestamp_and_the_body():
    body, now = b'{"id":"e1"}', int(time.time())
    header = signature("s3cret", now, body)
    assert verify("s3cret", header, body)
    assert not verify("s3cret", header, body + b" ")
    assert not verify("other", header, body)
    assert not verify("s3cret", signature("s3cret", now - 3600, body), body)  # too old
    assert not verify("s3cret", "nonsense", body)


# --- delivering to a real receiver ---------------------------------------------------------


@pytest.fixture
def receiver(tmp_path):
    """An HTTPS receiver on 127.0.0.1 with a certificate for receiver.test only."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "receiver.test")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("receiver.test")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    received, answers = [], {"status": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append({"headers": dict(self.headers), "body": body, "path": self.path})
            self.send_response(answers["status"])
            if 300 <= answers["status"] < 400:
                self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client_ca = ssl.create_default_context(cafile=str(cert_path))
    yield {
        "port": server.server_address[1],
        "received": received,
        "answers": answers,
        "ca": client_ca,
    }
    server.shutdown()


def policy_for(resolver):
    return DestinationPolicy(allowed_networks=["127.0.0.0/8"], resolver=resolver)


async def deliver(receiver, resolver, **kw):
    return await send(
        policy_for(resolver),
        f"https://receiver.test:{receiver['port']}/hooks?v=1",
        secret="s3cret",
        event_type="run.finished",
        event_id="exec_1:run.finished",
        attempt=kw.pop("attempt", 1),
        body=b'{"id":"exec_1:run.finished"}',
        ca=receiver["ca"],
        **kw,
    )


async def test_a_delivery_goes_to_the_checked_address_signed(receiver):
    resolver = resolving("127.0.0.1")
    outcome = await deliver(receiver, resolver, attempt=2)
    assert (outcome.delivered, outcome.status) == (True, 200)
    [request] = receiver["received"]
    headers = request["headers"]
    assert request["path"] == "/hooks?v=1"
    assert headers["Host"] == f"receiver.test:{receiver['port']}"  # TLS and Host keep the name
    assert headers["Agent-Builder-Event"] == "run.finished"
    assert headers["Agent-Builder-Event-Id"] == "exec_1:run.finished"
    assert headers["Agent-Builder-Delivery-Attempt"] == "2"
    assert verify("s3cret", headers["Agent-Builder-Signature"], request["body"])
    assert resolver.calls == ["receiver.test"]  # one lookup: the checked address is used


async def test_a_name_that_now_resolves_inside_is_refused_at_delivery():
    """Accepted at registration, it's checked again at every delivery (DNS rebinding):
    resolving inside now, nothing is sent. (A delivery that is sent uses the address it
    checked, from one lookup: test_a_delivery_goes_to_the_checked_address_signed.)"""
    answers = iter([["10.0.0.5"]])

    async def rebinding(host, port):
        return next(answers)

    outcome = await send(
        DestinationPolicy(resolver=rebinding),
        "https://hooks.example.com/in",
        secret="s",
        event_type="run.finished",
        event_id="e",
        attempt=1,
        body=b"{}",
    )
    assert not outcome.delivered and "may not reach" in outcome.error


async def test_tls_is_verified_against_the_name(receiver):
    outcome = await send(
        policy_for(resolving("127.0.0.1")),
        f"https://other.test:{receiver['port']}/hooks",  # the certificate is for receiver.test
        secret="s",
        event_type="run.finished",
        event_id="e",
        attempt=1,
        body=b"{}",
        ca=receiver["ca"],
    )
    assert not outcome.delivered and receiver["received"] == []


async def test_redirects_arent_followed(receiver):
    receiver["answers"]["status"] = 302  # to the metadata address
    outcome = await deliver(receiver, resolving("127.0.0.1"))
    assert (outcome.delivered, outcome.status) == (False, 302)
    assert "redirects" in outcome.error and len(receiver["received"]) == 1


async def test_a_receiver_error_is_a_failed_attempt(receiver):
    receiver["answers"]["status"] = 503
    outcome = await deliver(receiver, resolving("127.0.0.1"))
    assert (outcome.delivered, outcome.status) == (False, 503)


def test_every_metadata_address_is_a_known_internal_one():
    from agent_worker.webhooks import METADATA

    for net in METADATA:
        assert not ipaddress.ip_address(net.network_address).is_global
    json.dumps([str(n) for n in METADATA])
