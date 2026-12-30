"""Tests for the single tools. Network answers are faked."""

import httpx
import pytest
from fastapi.testclient import TestClient

from app import checks, icmp, main, tools

DOMAIN = "www.example.co.uk"


@pytest.fixture
def client():
    with TestClient(main.app) as test_client:
        yield test_client


@pytest.fixture
def public_ip(monkeypatch):
    async def resolve(domain):
        return "203.0.113.9"

    monkeypatch.setattr(checks, "resolve_public_ip", resolve)


def fake_probe(monkeypatch, answers):
    """answers maps a TTL to who answers. For ping, the TTL is always 64."""
    monkeypatch.setattr(
        icmp, "probe", lambda ip, sequence=1, ttl=64, timeout=1.0: answers.get(ttl)
    )


@pytest.mark.parametrize("tool", ["ping", "traceroute", "port", "headers"])
def test_no_tool_reaches_a_private_address(client, monkeypatch, tool):
    async def lookup(domain, record_type):
        return ["10.0.0.5"] if record_type == "A" else []

    def forbidden(*args, **options):
        raise AssertionError("tried to connect")

    monkeypatch.setattr(checks, "lookup", lookup)
    monkeypatch.setattr(icmp, "probe", forbidden)
    monkeypatch.setattr(tools.asyncio, "open_connection", forbidden)
    monkeypatch.setattr(checks, "request_home_page", forbidden)
    response = client.get(f"/api/tools/{tool}", params={"domain": DOMAIN, "option": "443"})
    assert response.json()["result"]["message"] == "The domain points to a private address."


@pytest.mark.parametrize(
    "tool, option",
    [
        ("port", ""),
        ("port", "0"),
        ("port", "65536"),
        ("port", "20-30"),
        ("port", "22,80"),
        ("port", "-1"),
        ("port", "²"),
        ("dns", "ANY"),
    ],
)
def test_only_listed_options(client, tool, option):
    response = client.get(f"/api/tools/{tool}", params={"domain": DOMAIN, "option": option})
    assert response.status_code == 400


def test_unknown_tool_and_bad_domain(client):
    assert client.get("/api/tools/nmap", params={"domain": DOMAIN}).status_code == 404
    assert client.get("/api/tools/ping", params={"domain": "localhost"}).status_code == 400


async def test_ping(public_ip, monkeypatch):
    fake_probe(monkeypatch, {64: icmp.Answer("203.0.113.9", 12.34, True)})
    result = await tools.ping(DOMAIN, "")
    assert (result.outcome, result.details["received"], result.details["average_ms"]) == ("ok", 4, 12.3)


async def test_ping_without_answer(public_ip, monkeypatch):
    fake_probe(monkeypatch, {})
    result = await tools.ping(DOMAIN, "")
    assert result.outcome == "problem"
    assert "may still be up" in result.message


async def test_traceroute_hides_our_network(public_ip, monkeypatch):
    fake_probe(
        monkeypatch,
        {
            1: icmp.Answer("10.42.0.1", 0.1, False),
            3: icmp.Answer("8.8.4.4", 9, False),
            4: icmp.Answer("8.8.8.8", 10, True),
            5: icmp.Answer("8.8.8.8", 10, True),
        },
    )
    result = await tools.traceroute(DOMAIN, "")
    assert result.outcome == "ok"
    assert result.details["hops"] == [
        "1. private network, 0.1 ms", "2. no answer", "3. 8.8.4.4, 9.0 ms", "4. 8.8.8.8, 10.0 ms",
    ]


async def test_traceroute_that_goes_quiet(public_ip, monkeypatch):
    fake_probe(monkeypatch, {2: icmp.Answer("8.8.4.4", 9, False)})
    result = await tools.traceroute(DOMAIN, "")
    assert (result.outcome, len(result.details["hops"])) == ("problem", 2)


@pytest.mark.parametrize("fault, word", [(ConnectionRefusedError(), "closed"), (TimeoutError(), "firewall")])
async def test_port_that_is_not_open(public_ip, monkeypatch, fault, word):
    async def connect(ip, port):
        raise fault

    monkeypatch.setattr(tools.asyncio, "open_connection", connect)
    result = await tools.port_check(DOMAIN, "22")
    assert result.outcome == "ok"
    assert word in result.message


# --- WHOIS ---

RDAP = {
    "ldhName": "example.co.uk",
    "status": ["active"],
    "events": [
        {"eventAction": "registration", "eventDate": "2001-02-03T00:00:00Z"},
        {"eventAction": "expiration", "eventDate": "2030-02-03T00:00:00Z"},
    ],
    "nameservers": [{"ldhName": "NS1.EXAMPLE.CO.UK"}],
    "entities": [
        {"roles": ["registrant"], "vcardArray": ["vcard", [["fn", {}, "text", "A Private Person"]]]},
        {"roles": ["registrar"], "vcardArray": ["vcard", [["fn", {}, "text", "Good Names Ltd"]]]},
    ],
}


@pytest.fixture
def registry(monkeypatch):
    """Fake IANA's directory and the .uk registry. Returns the requested URLs."""
    asked = []
    real = httpx.AsyncClient

    def use(status=200):
        def handler(request):
            asked.append(str(request.url))
            if request.url.host == "data.iana.org":
                return httpx.Response(200, json={"services": [[["uk"], ["https://rdap.example/uk/"]]]})
            return httpx.Response(status, json=RDAP)

        monkeypatch.setattr(tools, "directory", tools.Directory())
        monkeypatch.setattr(
            tools.httpx,
            "AsyncClient",
            lambda **options: real(transport=httpx.MockTransport(handler), **options),
        )
        return asked

    return use


async def test_whois_with_rdap(registry):
    asked = registry()
    result = await tools.whois(DOMAIN, "")
    assert asked[-1] == "https://rdap.example/uk/domain/example.co.uk"
    assert result.details["registrar"] == "Good Names Ltd"
    assert result.details["expires"] == "2030-02-03"
    assert result.details["name_servers"] == ["ns1.example.co.uk"]
    assert "Private Person" not in str(result)


async def test_whois_faults(registry):
    registry(status=404)
    assert (await tools.whois(DOMAIN, "")).message == "example.co.uk is not registered."
    registry(status=500)
    assert (await tools.whois(DOMAIN, "")).outcome == "error"


async def test_whois_without_rdap(registry, monkeypatch):
    registry()

    async def whois_text(server, question):
        if server == "whois.iana.org":
            return "domain: ID\nwhois:        whois.id\n"
        assert (server, question) == ("whois.id", "example.id")
        return (
            "Domain Name: example.id\nCreated On: 2020-01-01 10:00:00\nExpiration Date: 2030-01-01 23:59:59\n"
            "Sponsoring Registrar Organization: Some Registrar\nName Server: NS1.EXAMPLE.ID\n"
            "Registrant Name: A Private Person\n"
        )

    monkeypatch.setattr(tools, "whois_text", whois_text)
    details = (await tools.whois("www.example.id", "")).details
    assert details == {
        "domain": "example.id",
        "registrar": "Some Registrar",
        "registered": "2020-01-01 10:00:00",
        "expires": "2030-01-01 23:59:59",
        "name_servers": ["ns1.example.id"],
    }


async def test_any_single_port(public_ip, monkeypatch):
    asked = []

    async def connect(ip, port):
        asked.append(port)
        raise ConnectionRefusedError

    monkeypatch.setattr(tools.asyncio, "open_connection", connect)
    response = TestClient(main.app).get(f"/api/tools/port?domain={DOMAIN}&option=8443")
    assert response.json()["result"]["message"] == "Port 8443 is closed."
    assert asked == [8443]
