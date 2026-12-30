"""Tests for the single tools. Network answers are faked."""

import dns.flags
import dns.resolver
import httpx
import pytest
from fastapi.testclient import TestClient

from app import checks, icmp, main, tools

DOMAIN = "www.example.co.uk"
BAD_SIGNATURE = "Signed, but the signature is wrong. Many visitors can't open this domain."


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

    async def not_signed(domain, record_type):
        raise dns.resolver.NoAnswer

    monkeypatch.setattr(checks, "resolve", not_signed)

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
        "dnssec": "Not signed",
    }


@pytest.mark.parametrize(
    "ds, normal, unchecked, says",
    [
        (dns.resolver.NoAnswer, 0, 0, "Not signed"),
        (dns.resolver.LifetimeTimeout, 0, 0, None),
        (None, dns.flags.AD, 0, "Signed and valid"),
        (None, 0, 0, "Signed"),  # our resolver doesn't check signatures
        (None, dns.resolver.NoNameservers, 0, BAD_SIGNATURE),
        (None, dns.resolver.NoNameservers, dns.resolver.NoNameservers, "Signed"),  # just broken
    ],
)
async def test_dnssec(monkeypatch, ds, normal, unchecked, says):
    def answer(value):
        if isinstance(value, type):
            raise value
        return value

    async def resolve(domain, record_type):
        return answer(ds)

    async def ask_signed(domain, extra_flag=0):
        return answer(unchecked if extra_flag else normal)

    monkeypatch.setattr(checks, "resolve", resolve)
    monkeypatch.setattr(tools, "ask_signed", ask_signed)
    assert await tools.dnssec("example.id") == says


async def test_any_single_port(public_ip, monkeypatch):
    asked = []

    async def connect(ip, port):
        asked.append(port)
        raise ConnectionRefusedError

    monkeypatch.setattr(tools.asyncio, "open_connection", connect)
    response = TestClient(main.app).get(f"/api/tools/port?domain={DOMAIN}&option=8443")
    assert response.json()["result"]["message"] == "Port 8443 is closed."
    assert asked == [8443]


@pytest.mark.parametrize(
    "typed, connects_to",
    [("8.8.8.8", "8.8.8.8"), ("[2606:4700:4700:0::1111]", "2606:4700:4700::1111")],
)
def test_port_check_of_an_address(client, monkeypatch, typed, connects_to):
    asked = []

    async def connect(ip, port):
        asked.append(ip)
        raise ConnectionRefusedError

    monkeypatch.setattr(tools.asyncio, "open_connection", connect)
    response = client.get("/api/tools/port", params={"domain": typed, "option": "443"})
    assert response.json()["domain"] == connects_to
    assert asked == [connects_to]


@pytest.mark.parametrize(
    "typed",
    [
        "127.0.0.1",
        "10.43.0.90",
        "10.10.0.226",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "255.255.255.255",
        "::1",
        "[::]",
        "fd00::1",
        "fe80::1",
        "::ffff:10.0.0.5",  # IPv4 addresses wrapped in IPv6
        "64:ff9b::a00:5",
        "2002:a00:5::",
        # Other spellings of 127.0.0.1, and an address tied to a network card.
        "127.1",
        "2130706433",
        "0x7f000001",
        "0177.0.0.1",
        "127.0.0.1.",
        "fe80::1%eth0",
        "2606:4700::1%eth0",
    ],
)
def test_port_check_never_connects_to_a_private_address(client, monkeypatch, typed):
    def forbidden(*args, **options):
        raise AssertionError("tried to connect")

    monkeypatch.setattr(tools.asyncio, "open_connection", forbidden)
    response = client.get("/api/tools/port", params={"domain": typed, "option": "443"})
    refused = response.status_code == 400
    assert refused or response.json()["result"]["message"].startswith("That is a private address")


def test_other_tools_want_a_domain(client):
    for path in ("/api/tools/ping", "/api/check"):
        response = client.get(path, params={"domain": "8.8.8.8"})
        assert (response.status_code, "Enter a domain" in response.text) == (400, True)


@pytest.mark.parametrize("typed", ["8.8.8.8", "dns.google"])
def test_ptr(client, monkeypatch, typed):
    async def lookup(name, record_type):
        return {("dns.google", "A"): ["8.8.8.8"], ("8.8.8.8.in-addr.arpa", "PTR"): ["dns.google."]}[name, record_type]

    monkeypatch.setattr(checks, "lookup", lookup)
    result = client.get("/api/tools/dns", params={"domain": typed, "option": "PTR"}).json()["result"]
    assert result["message"] == "8.8.8.8 points to dns.google."
    assert result["details"] == {"address": "8.8.8.8", "PTR": ["dns.google."]}


@pytest.mark.parametrize(
    "fault, outcome",
    [(dns.resolver.NXDOMAIN, "ok"), (dns.resolver.NoAnswer, "ok"), (dns.resolver.LifetimeTimeout, "error")],
)
def test_ptr_without_a_name(client, monkeypatch, fault, outcome):
    async def resolve(name, record_type):
        raise fault

    monkeypatch.setattr(checks, "resolve", resolve)
    result = client.get("/api/tools/dns", params={"domain": "8.8.8.8", "option": "PTR"}).json()["result"]
    assert result["outcome"] == outcome
    assert outcome == "error" or result["message"] == "8.8.8.8 has no PTR record."


def test_ptr_and_addresses_we_refuse(client, monkeypatch):
    async def forbidden(name, record_type):
        raise AssertionError("asked DNS")

    monkeypatch.setattr(checks, "resolve", forbidden)
    ask = lambda domain, option: client.get("/api/tools/dns", params={"domain": domain, "option": option})
    assert "private address" in ask("10.43.0.90", "PTR").json()["result"]["message"]
    assert ask("8.8.8.8", "A").status_code == 400
