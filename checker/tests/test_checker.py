"""Tests use fake DNS answers and local servers, so they need no internet."""

import asyncio
import errno
import ssl
from datetime import datetime, timedelta, timezone

import dns.asyncresolver
import dns.exception
import dns.message
import dns.resolver
import dns.rrset
import httpx
import pytest
import trustme
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app import checks, main

DOMAIN = "shop.example.com"


@pytest.fixture
def fake_dns(monkeypatch):
    """Set the DNS answers for a test: fake_dns(A=["1.2.3.4"])."""

    def use(**records):
        async def lookup(domain, record_type):
            answer = records.get(record_type, [])
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(checks, "lookup", lookup)

    return use


@pytest.fixture
def local_target(fake_dns, monkeypatch):
    """Point the domain at this machine and allow that for the test."""
    fake_dns(A=["127.0.0.1"])
    monkeypatch.setattr(checks, "is_public", lambda address: True)


@pytest.fixture
async def serve():
    """Start a tiny HTTP server that sends a fixed answer. Returns its port."""
    servers = []

    async def start(answer=b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n", tls=None):
        async def handle(reader, writer):
            try:
                request = await reader.readuntil(b"\r\n\r\n")
                start.requests.append(request.decode())
                writer.write(answer)
                await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=tls)
        servers.append(server)
        return server.sockets[0].getsockname()[1]

    start.requests = []
    yield start
    for server in servers:
        server.close()


@pytest.fixture
def ca(monkeypatch):
    authority = trustme.CA()

    def context():
        trusted = ssl.create_default_context()
        authority.configure_trust(trusted)
        return trusted

    monkeypatch.setattr(checks, "trusted_context", context)
    return authority


def server_tls(ca, name=DOMAIN, **options):
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert(name, **options).configure_cert(context)
    return context


def closed_port():
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# --- input ---


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("example.com", "example.com"),
        ("  HTTPS://Example.com/path?q=1 ", "example.com"),
        ("example.com.", "example.com"),
        ("münchen.de", "xn--mnchen-3ya.de"),
    ],
)
def test_accepts_domains(raw, expected):
    assert checks.normalise_domain(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "localhost", "127.0.0.1", "[::1]", "a..com", "user@example.com", "example.com:22",
     "kubernetes.default.svc.cluster.local", "metadata.google.internal", "a" * 64 + ".com"],
)
def test_rejects_other_input(raw):
    with pytest.raises(checks.InvalidDomain):
        checks.normalise_domain(raw)


# --- SSRF protection ---


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
     "::1", "fe80::1", "fd00::1", "::ffff:127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::"],
)
def test_private_addresses_are_not_public(address):
    assert not checks.is_public(address)


@pytest.mark.parametrize("address", ["1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses(address):
    assert checks.is_public(address)


@pytest.mark.parametrize("check", [checks.check_ssl, checks.check_http])
async def test_refuses_domain_with_any_private_address(fake_dns, check):
    fake_dns(A=["1.1.1.1", "127.0.0.1"])
    result = await checks.run_check(check, DOMAIN)
    assert (result.outcome, result.message) == ("problem", "The domain points to a private address.")


# --- DNS ---


async def test_dns_lists_records(fake_dns):
    fake_dns(A=["1.1.1.1"], MX=["10 mail.example.com."])
    result = await checks.run_check(checks.check_dns, DOMAIN)
    assert result.outcome == "ok"
    assert result.details["records"] == {"A": ["1.1.1.1"], "MX": ["10 mail.example.com."]}


async def test_dns_without_address_is_a_problem(fake_dns):
    fake_dns(MX=["10 mail.example.com."])
    assert (await checks.run_check(checks.check_dns, DOMAIN)).outcome == "problem"


async def test_dns_timeout_is_our_error(fake_dns):
    fake_dns(A=dns.exception.Timeout())
    assert (await checks.run_check(checks.check_dns, DOMAIN)).outcome == "error"


@pytest.mark.parametrize("our_dns_works, outcome", [(True, "problem"), (False, "error")])
async def test_dns_server_failure(monkeypatch, our_dns_works, outcome):
    """If a domain we know is fine fails too, the fault is ours."""

    async def resolve(name, record_type):
        if name != "example.com" or not our_dns_works:
            raise dns.resolver.NoNameservers

    monkeypatch.setattr(checks, "resolve", resolve)
    assert (await checks.run_check(checks.check_dns, DOMAIN)).outcome == outcome


async def test_a_lost_dns_packet_is_asked_again_quickly(monkeypatch):
    """The first question gets no answer. The second does."""
    questions = []

    class Server(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, address):
            questions.append(data)
            if len(questions) > 1:
                reply = dns.message.make_response(dns.message.from_wire(data))
                reply.answer.append(dns.rrset.from_text("example.org.", 60, "IN", "A", "1.1.1.1"))
                self.transport.sendto(reply.to_wire(), address)

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(Server, local_addr=("127.0.0.1", 0))
    resolver = dns.asyncresolver.Resolver(configure=False)
    resolver.nameservers = ["127.0.0.1"]
    resolver.port = transport.get_extra_info("sockname")[1]
    monkeypatch.setattr(checks.dns.asyncresolver, "get_default_resolver", lambda: resolver)
    started = loop.time()
    assert await checks.lookup("example.org", "A") == ["1.1.1.1"]
    assert loop.time() - started < 1.5
    transport.close()


# --- SSL ---


async def ssl_result(port):
    return await checks.run_check(lambda domain: checks.check_ssl(domain, port), DOMAIN)


async def test_valid_certificate(local_target, serve, ca):
    result = await ssl_result(await serve(tls=server_tls(ca)))
    assert result.outcome == "ok"
    assert result.details["days_left"] > 14


async def test_certificate_close_to_expiry(local_target, serve, ca):
    soon = datetime.now(timezone.utc) + timedelta(days=5, hours=1)
    result = await ssl_result(await serve(tls=server_tls(ca, not_after=soon)))
    assert (result.outcome, result.message) == ("problem", "Certificate expires in 5 days.")


async def test_expired_certificate_still_shows_its_date(local_target, serve, ca):
    past = datetime.now(timezone.utc) - timedelta(days=3)
    tls = server_tls(ca, not_before=past - timedelta(days=30), not_after=past)
    result = await ssl_result(await serve(tls=tls))
    assert result.outcome == "problem"
    assert "expired" in result.message
    assert result.details["days_left"] < 0


async def test_certificate_for_another_domain(local_target, serve, ca):
    result = await ssl_result(await serve(tls=server_tls(ca, "other.example.com")))
    assert result.outcome == "problem"
    assert "not trusted" in result.message


async def test_nothing_listening_is_a_problem(local_target):
    result = await ssl_result(closed_port())
    assert (result.outcome, result.message) == ("problem", "Could not connect to the server.")


# --- HTTP ---


async def http_result(https_port, http_port):
    return await checks.run_check(
        lambda domain: checks.check_http(domain, https_port, http_port), DOMAIN
    )


async def test_https_sends_the_right_host(local_target, serve, ca):
    port = await serve(tls=server_tls(ca))
    result = await http_result(port, closed_port())
    assert (result.outcome, result.details["scheme"]) == ("ok", "https")
    assert f"Host: {DOMAIN}\r\n" in serve.requests[0]


async def test_falls_back_to_http(local_target, serve):
    result = await http_result(closed_port(), await serve())
    assert (result.outcome, result.details["scheme"]) == ("ok", "http")


async def test_500_is_a_problem(local_target, serve):
    port = await serve(b"HTTP/1.1 503 Down\r\nContent-Length: 0\r\n\r\n")
    assert (await http_result(closed_port(), port)).outcome == "problem"


async def test_redirect_is_reported_and_not_followed(local_target, serve):
    port = await serve(b"HTTP/1.1 301 Moved\r\nLocation: http://169.254.169.254/\r\nContent-Length: 0\r\n\r\n")
    result = await http_result(closed_port(), port)
    assert result.details["redirects_to"] == "http://169.254.169.254/"
    assert len(serve.requests) == 1


async def test_server_that_never_answers(local_target, serve, monkeypatch):
    monkeypatch.setattr(checks, "CONNECT_TIMEOUT", 0.2)
    result = await http_result(closed_port(), await serve(b""))
    assert result.outcome == "problem"


async def test_no_route_from_us_is_our_error():
    async def check(domain):
        raise httpx.ConnectError("failed") from OSError(errno.ENETUNREACH, "unreachable")

    assert (await checks.run_check(check, DOMAIN)).outcome == "error"


# --- web server ---


def count(check, outcome):
    return REGISTRY.get_sample_value(
        "checker_checks_total", {"check": check, "outcome": outcome}
    )


def test_api_counts_outcomes_and_survives_a_crash(monkeypatch):
    async def good(domain):
        return checks.CheckResult("ok", "fine")

    async def crash(domain):
        raise RuntimeError("bug")

    monkeypatch.setattr(main, "ALL_CHECKS", {"dns": good, "ssl": crash})
    before = count("dns", "ok"), count("ssl", "error")
    with TestClient(main.app) as client:
        response = client.get("/api/check", params={"domain": DOMAIN})
        metrics = client.get("/metrics").text
    assert response.status_code == 200
    assert response.json()["checks"]["ssl"]["outcome"] == "error"
    assert (count("dns", "ok"), count("ssl", "error")) == (before[0] + 1, before[1] + 1)
    assert 'checker_check_duration_seconds_bucket{check="dns",le="2.0"}' in metrics
    assert DOMAIN not in metrics


def test_bad_input_is_400():
    with TestClient(main.app) as client:
        assert client.get("/api/check", params={"domain": "127.0.0.1"}).status_code == 400
        assert client.get("/healthz").json() == {"status": "ok"}
        assert "Domain tools" in client.get("/").text
