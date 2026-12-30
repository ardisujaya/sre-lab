"""Shared by all tests: a web client, local servers and fake DNS answers."""

import asyncio
import socket
import ssl

import pytest
import trustme
from fastapi.testclient import TestClient

from app import checks, main

DOMAIN = "shop.example.com"


@pytest.fixture
def client():
    with TestClient(main.app) as test_client:
        yield test_client


@pytest.fixture
def records(monkeypatch):
    """Fake DNS: records["example.com", "A"] = ["1.2.3.4"]. Everything else has no records."""
    known = {}

    async def lookup(name, record_type, must_exist=True):
        answer = known.get((name, record_type), [])
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(checks, "lookup", lookup)
    return known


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
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
