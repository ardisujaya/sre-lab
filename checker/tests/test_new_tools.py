"""Tests for the website, DNS, email and address tools."""

import asyncio
import socket
import ssl
import threading
import warnings

import dns.exception
import httpx
import pytest

from app import checks
from app.tools import addresses, mail, names, website
from conftest import DOMAIN, server_tls


def outcomes(result):
    return {f["name"]: f["outcome"] for f in result.details["findings"]}


@pytest.fixture
def this_machine(monkeypatch, records):
    """Point the domain at this machine and allow that for the test."""
    records[DOMAIN, "A"] = ["127.0.0.1"]
    monkeypatch.setattr(checks, "is_public", lambda address: address == "127.0.0.1")


def redirect(to):
    return f"HTTP/1.1 301 Moved\r\nLocation: {to}\r\nContent-Length: 0\r\n\r\n".encode()


# --- redirects ---


async def test_follows_a_redirect_and_times_it(this_machine, serve, ca):
    end = await serve(tls=server_tls(ca))
    start = await serve(redirect(f"https://{DOMAIN}:{end}/home"))
    steps, response, fault = await website.follow(httpx.URL(f"http://{DOMAIN}:{start}/"))
    assert (len(steps), response.status_code, fault) == (2, 200, None)
    assert steps[1]["url"] == f"https://{DOMAIN}:{end}/home"
    assert steps[0]["tls_ms"] == 0 and steps[1]["tls_ms"] > 0


@pytest.mark.parametrize("host", ["10.43.0.90", "[::1]", "internal.example.com"])
async def test_never_follows_a_redirect_to_a_private_address(this_machine, records, serve, host):
    records["internal.example.com", "A"] = ["169.254.169.254"]
    start = await serve(redirect(f"http://{host}/"))
    with pytest.raises(checks.TargetProblem, match="private address"):
        await website.follow(httpx.URL(f"http://{DOMAIN}:{start}/"))
    assert len(serve.requests) == 1


@pytest.mark.parametrize("place", ["file:///etc/passwd", "http://localhost/", "http://2130706433/", "http://127.1/", "ftp://example.com/"])
async def test_refuses_strange_places(this_machine, serve, place):
    start = await serve(redirect(place))
    _, _, fault = await website.follow(httpx.URL(f"http://{DOMAIN}:{start}/"))
    assert "don't follow" in fault


async def test_redirects_in_a_circle(this_machine, serve):
    start = await serve(redirect("/"))
    _, _, fault = await website.follow(httpx.URL(f"http://{DOMAIN}:{start}/"))
    assert "circle" in fault


async def test_stops_after_many_redirects(this_machine, serve, monkeypatch):
    monkeypatch.setattr(website, "MAX_REDIRECTS", 3)
    start = await serve(redirect("a/"))  # a/, a/a/, a/a/a/ and so on
    steps, _, fault = await website.follow(httpx.URL(f"http://{DOMAIN}:{start}/"))
    assert (len(steps), "Stopped" in fault) == (4, True)


# --- certificate ---


async def test_ssl_details(this_machine, serve, ca, monkeypatch):
    monkeypatch.setattr(website, "HTTPS_PORT", await serve(tls=server_tls(ca)))
    result = await website.ssl_details(DOMAIN, "")
    assert (result.outcome, result.details["names_covered"]) == ("ok", [DOMAIN])
    assert outcomes(result) == {"TLS 1.3": "ok", "TLS 1.2": "ok", "TLS 1.1": "ok", "TLS 1.0": "ok"}


async def test_finds_old_tls_versions(this_machine, serve, ca, monkeypatch):
    """Also proves that our own side can speak the old versions."""
    old = server_tls(ca)
    old.set_ciphers("DEFAULT:@SECLEVEL=0")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        old.minimum_version, old.maximum_version = ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_2
    monkeypatch.setattr(website, "HTTPS_PORT", await serve(tls=old))
    result = await website.ssl_details(DOMAIN, "")
    assert result.outcome == "problem"
    assert outcomes(result) == {"TLS 1.3": "info", "TLS 1.2": "ok", "TLS 1.1": "problem", "TLS 1.0": "problem"}


# --- headers ---


def test_judge_headers():
    good = httpx.Headers(
        {
            "strict-transport-security": "max-age=31536000",
            "content-security-policy": "default-src 'self'; frame-ancestors 'none'",
            "x-content-type-options": "nosniff",
            "referrer-policy": "no-referrer",
        }
    )
    assert {f["outcome"] for f in website.judge_headers(good, True)} == {"ok"}
    assert {f["outcome"] for f in website.judge_headers(httpx.Headers(), True)} == {"problem"}
    off = httpx.Headers({"strict-transport-security": "max-age=0"})
    assert website.judge_headers(off, True)[0]["outcome"] == "problem"


def test_our_own_page_passes(client):
    findings = website.judge_headers(httpx.Headers(client.get("/").headers), True)
    assert {f["outcome"] for f in findings} == {"ok"}


# --- HTTP versions ---


@pytest.mark.parametrize("protocols, expected", [(["h2"], True), (["http/1.1"], False)])
async def test_http2(serve, ca, monkeypatch, protocols, expected):
    tls = server_tls(ca)
    tls.set_alpn_protocols(protocols)
    monkeypatch.setattr(website, "HTTPS_PORT", await serve(tls=tls))
    assert await website.speaks_http2("127.0.0.1", DOMAIN) is expected


@pytest.mark.parametrize("versions, expected", [("0a1a2a3a00000001", True), ("6b3343cf", False)])
async def test_http3(monkeypatch, versions, expected):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.bind(("127.0.0.1", 0))
        monkeypatch.setattr(website, "HTTPS_PORT", server.getsockname()[1])

        def answer():
            hello, visitor = server.recvfrom(2000)
            assert len(hello) == 1200
            their_id, our_id = hello[6:14], hello[15:23]
            server.sendto(b"\x80" + bytes(4) + b"\x08" + our_id + b"\x08" + their_id + bytes.fromhex(versions), visitor)

        threading.Thread(target=answer).start()
        assert await asyncio.to_thread(website.speaks_http3, "127.0.0.1") is expected


@pytest.mark.parametrize("answer", [b"", b"hello", b"\x80" + bytes(5), b"\x80" + bytes(4) + b"\x08" + b"12345678"])
def test_http3_with_a_strange_answer(answer):
    assert not website.knows_version_1(answer, b"12345678")


# --- propagation and CAA ---


async def test_propagation(records, monkeypatch):
    records[DOMAIN.split(".", 1)[1], "NS"] = ["ns1.example.com."]
    records["ns1.example.com", "A"] = ["93.184.216.34"]
    answers = {"93.184.216.34": ["2.2.2.2"], "8.8.8.8": ["1.1.1.1"], "9.9.9.9": None}

    async def ask(server, domain, record_type):
        return answers.get(server, ["2.2.2.2"])

    monkeypatch.setattr(names, "ask", ask)
    result = await names.propagation(DOMAIN, "A")
    assert result.message.startswith("4 of 5 resolvers")
    found = outcomes(result)
    assert (found["The domain's own server"], found["Google"], found["Quad9"], found["Cloudflare"]) == ("ok", "info", "error", "ok")


async def test_propagation_never_asks_a_private_server(records, monkeypatch):
    records["example.com", "NS"] = ["ns1.example.com."]
    records["ns1.example.com", "A"] = ["10.43.0.10"]
    asked = []

    async def ask(server, domain, record_type):
        asked.append(server)
        return ["2.2.2.2"]

    monkeypatch.setattr(names, "ask", ask)
    result = await names.propagation(DOMAIN, "A")
    assert sorted(asked) == sorted(names.PUBLIC_RESOLVERS.values())
    assert outcomes(result)["The domain's own server"] == "info"


async def test_caa_climbs_to_the_parent(records):
    records["example.com", "CAA"] = ['0 issue "letsencrypt.org"', '0 issue "pki.goog; cansignhttpexchanges=yes"', '0 iodef "mailto:a@example.com"']
    result = await names.caa(DOMAIN, "")
    assert result.message == "Only letsencrypt.org and pki.goog may issue certificates."
    assert result.details["set_on"] == "example.com"


async def test_caa_without_records_and_for_nobody(records):
    assert "any certificate authority" in (await names.caa(DOMAIN, "")).message
    records[DOMAIN, "CAA"] = ['0 issue ";"']
    assert (await names.caa(DOMAIN, "")).message.startswith("Nobody")


@pytest.mark.parametrize("wild, allowed", [(None, "a.com"), ('0 issuewild ";"', "Nobody"), ('0 issuewild "b.com"', "b.com")])
def test_caa_wildcards(wild, allowed):
    result = names.explain_caa(DOMAIN, ['0 issue "a.com"'] + ([wild] if wild else []))
    assert result.details["may_issue_wildcards"] == [allowed]


# --- email ---


async def test_healthy_email(records):
    records[DOMAIN, "MX"] = ["20 b.example.com.", "10 a.example.com."]
    records[DOMAIN, "TXT"] = ['"v=spf1 include:_spf.goo" "gle.com ~all"']
    records["google._domainkey." + DOMAIN, "TXT"] = ['"v=DKIM1; p=MIIB"']
    records["_dmarc.example.com", "TXT"] = ['"v=DMARC1; p=reject"']
    result = await mail.email_health(DOMAIN, "")
    assert (result.outcome, set(outcomes(result).values())) == ("ok", {"ok"})
    assert result.details["findings"][0]["text"] == "a.example.com\nb.example.com"


async def test_email_without_protection(records):
    records[DOMAIN, "MX"] = ["10 a.example.com."]
    result = await mail.email_health(DOMAIN, "")
    assert result.message == "2 things to fix."
    assert list(outcomes(result).values()) == ["ok", "problem", "info", "problem"]


@pytest.mark.parametrize(
    "texts, outcome",
    [
        (["v=spf1 -all"], "ok"),
        (["v=spf1 redirect=_spf.example.com"], "ok"),
        (["v=spf1 +all"], "problem"),
        (["v=spf1 all"], "problem"),
        (["v=spf1 ?all"], "problem"),
        (["v=spf1 a mx"], "problem"),
        (["v=spf1 -all", "v=spf1 ~all"], "problem"),
        (["v=spf10 -all"], "problem"),
    ],
)
def test_spf(texts, outcome):
    assert mail.judge_spf(texts)["outcome"] == outcome


@pytest.mark.parametrize(
    "record, outcome",
    [("v=DMARC1; p=quarantine", "ok"), ("v=DMARC1; p=none; sp=reject", "problem"), ("v=DMARC1; sp=reject", "problem")],
)
def test_dmarc(record, outcome):
    assert mail.judge_dmarc(record)["outcome"] == outcome


@pytest.mark.parametrize(
    "codes, test_codes, outcome",
    [
        ([], ["127.0.0.2"], "ok"),
        (["127.0.0.2"], ["127.0.0.2"], "problem"),
        (["127.0.0.10"], ["127.0.0.2"], "problem"),  # the last number is only the reason
        ([], [], "error"),  # it doesn't know the address that is always listed
        (["127.255.255.254"], ["127.255.255.254"], "error"),  # it refuses to serve us
        (["93.184.216.34"], ["93.184.216.34"], "error"),  # a list that closed down
        (dns.exception.Timeout(), ["127.0.0.2"], "error"),
    ],
)
async def test_blocklist(records, codes, test_codes, outcome):
    records["4.3.2.1.list.example", "A"] = codes
    records["2.0.0.127.list.example", "A"] = test_codes
    assert (await mail.ask_list("List", "list.example", "1.2.3.4"))["outcome"] == outcome


async def test_blocklists_check_the_main_mail_server(records):
    records[DOMAIN, "MX"] = ["20 b.example.com.", "5 a.example.com."]
    records["a.example.com", "A"] = ["1.2.3.4"]
    records["2.0.0.127.bl.spamcop.net", "A"] = ["127.0.0.2"]
    result = await mail.blocklists(DOMAIN, "")
    assert result.message == "1.2.3.4 is not listed. 1 of 4 blocklists answered."


# --- addresses ---


async def test_ip_owner(records):
    records["1.1.1.1.origin.asn.cymru.com", "TXT"] = [
        '"3356 | 1.0.0.0/8 | US | arin | 1992-12-01"', '"13335 | 1.1.1.0/24 | AU | apnic | 2011-08-11"',
    ]
    records["AS13335.asn.cymru.com", "TXT"] = ['"13335 | US | arin | 2010-07-14 | CLOUDFLARENET - Cloudflare, Inc., US"']
    result = await addresses.ip_owner("1.1.1.1", "")
    assert result.message == "1.1.1.1 belongs to CLOUDFLARENET - Cloudflare, Inc."
    assert (result.details["network"], result.details["country"]) == ("1.1.1.0/24 (AS13335)", "AU")


def test_my_ip_comes_from_cloudflare(client, records):
    ask = lambda address: client.get("/api/tools/myip", headers={"CF-Connecting-IP": address}).json()["result"]
    assert ask("8.8.8.8")["message"] == "Your address is 8.8.8.8, over IPv4."
    assert "private network" in ask("10.1.2.3")["message"]
    assert "private network" in ask("nonsense")["message"]


@pytest.mark.parametrize(
    "typed, network, first, last, usable",
    [
        ("192.168.1.10/24", "192.168.1.0/24", "192.168.1.1", "192.168.1.254", "254"),
        ("10.0.0.5 255.255.255.252", "10.0.0.4/30", "10.0.0.5", "10.0.0.6", "2"),
        ("10.0.0.0/31", "10.0.0.0/31", "10.0.0.0", "10.0.0.1", "2"),
        ("10.0.0.7/32", "10.0.0.7/32", "10.0.0.7", "10.0.0.7", "1"),
        ("0.0.0.0/0", "0.0.0.0/0", "0.0.0.1", "255.255.255.254", "4,294,967,294"),
        ("2001:db8::1/126", "2001:db8::/126", "2001:db8::", "2001:db8::3", "4"),
    ],
)
def test_subnet(client, typed, network, first, last, usable):
    details = client.get("/api/tools/subnet", params={"domain": typed}).json()["result"]["details"]
    assert (details["network"], details["first_host"], details["last_host"], details["usable_hosts"]) == (network, first, last, usable)


@pytest.mark.parametrize("typed", ["", "example.com/24", "10.0.0.1", "10.0.0.0/33", "10.0.0.0/8/8"])
def test_bad_subnet(client, typed):
    assert client.get("/api/tools/subnet", params={"domain": typed}).status_code == 400


# --- the page ---


def test_static_files_get_a_new_address_when_they_change(client):
    page = client.get("/")
    assert "FINGERPRINT" not in page.text
    paths = [part.split('"')[0] for part in page.text.split('="/static/')[1:]]
    assert len(paths) == 3
    for path in paths:
        response = client.get(f"/static/{path}")
        assert (response.status_code, "immutable" in response.headers["Cache-Control"]) == (200, True)
    old = client.get("/static/0123456789ab/app.js")
    assert (old.status_code, old.headers["Cache-Control"], page.headers["Cache-Control"]) == (404, "no-store", "no-store")


# --- the mark next to a result: a check mark must mean good news ---


@pytest.mark.parametrize("tool, option", [("dns", "MX"), ("caa", "")])
def test_nothing_found_gets_no_check_mark(client, records, tool, option):
    result = client.get(f"/api/tools/{tool}", params={"domain": DOMAIN, "option": option}).json()["result"]
    assert result["outcome"] == "info"


async def test_missing_page_gets_no_check_mark(monkeypatch):
    async def check_http(domain, include_headers):
        return checks.CheckResult("ok", "Answered with status 404 over HTTPS.", details={"status": 404})

    monkeypatch.setattr(checks, "check_http", check_http)
    assert (await website.http_headers(DOMAIN, "")).outcome == "info"
