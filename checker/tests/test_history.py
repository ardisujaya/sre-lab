"""Tests for the IP history tool."""

import dns.exception
import httpx
import pytest

from app import checks
from app.tools import history

JAN_2020, MAR_2020, MAY_2021 = 1577836800000, 1583020800000, 1619827200000
LIMIT = {"responseCode": 402, "data": None, "metaData": {"millisUntilResourcesAvailable": 60_000}}


def seen(answer, first, last, times=500):
    return {"rrtype": "a", "times": times, "answer": answer, "firstSeenTimestamp": first, "lastSeenTimestamp": last}


@pytest.fixture
def source(monkeypatch, records):
    """Fake the history service. Set source.reply, and read the questions in source.asked."""

    class Source:
        reply = httpx.Response(200, json={"data": []})
        asked = []

        def has(self, *found):
            self.reply = httpx.Response(200, json={"data": list(found)})

    fake = Source()
    fake.asked = []
    real = httpx.AsyncClient

    def handler(request):
        fake.asked.append(request.url)
        if isinstance(fake.reply, Exception):
            raise fake.reply
        return fake.reply

    monkeypatch.setattr(history, "history", history.History())
    monkeypatch.setattr(
        history.httpx, "AsyncClient", lambda **options: real(transport=httpx.MockTransport(handler), **options)
    )
    return fake


async def test_shows_current_and_past_addresses(source, records):
    records["example.com", "A"] = ["3.3.3.3", "4.4.4.4"]
    records["1.1.1.1.origin.asn.cymru.com", "TXT"] = ['"13335 | 1.1.1.0/24 | AU | apnic | 2011-08-11"']
    records["AS13335.asn.cymru.com", "TXT"] = ['"13335 | US | arin | 2010-07-14 | CLOUDFLARENET, US"']
    source.has(
        seen("2.2.2.2", JAN_2020, MAY_2021),
        seen("1.1.1.1", MAR_2020, MAR_2020),
        seen("1.1.1.1", JAN_2020, JAN_2020),  # the same address again: one period
        seen("3.3.3.3", JAN_2020, JAN_2020),
        seen("5.5.5.5", JAN_2020, JAN_2020, times=1),
        seen("127.0.0.1", JAN_2020, MAY_2021),  # a false answer: nobody's public address
        seen("alias.example.net.", JAN_2020, JAN_2020),  # not an address
    )
    result = await history.ip_history("example.com", "")
    assert result.outcome == "ok" and result.message.startswith("5 addresses known")
    assert [(f["name"], f["outcome"], f["text"]) for f in result.details["findings"]] == [
        ("4.4.4.4", "ok", "In use now. Not in the history yet."),
        ("3.3.3.3", "ok", "In use now. Seen on 1 January 2020."),
        ("2.2.2.2", "info", "Seen from 1 January 2020 to 1 May 2021."),
        ("1.1.1.1", "info", "Seen from 1 January 2020 to 1 March 2020.\nCLOUDFLARENET"),
        ("5.5.5.5", "info", "Seen on 1 January 2020. Only 1 sighting, so it may be a false answer."),
    ]
    assert source.asked[0].path == "/pdns/v3/example.com"
    assert source.asked[0].params.get_list("rrType") == ["a", "aaaa"]


async def test_asks_once_a_day(source, monkeypatch):
    now = 1000.0
    monkeypatch.setattr(history.time, "monotonic", lambda: now)
    await history.ip_history("example.com", "")
    await history.ip_history("example.com", "")
    assert len(source.asked) == 1
    now += history.KEEP
    await history.ip_history("example.com", "")
    assert len(source.asked) == 2


async def test_memory_stays_small(source, monkeypatch):
    monkeypatch.setattr(history, "KEEP_DOMAINS", 2)
    for name in ("a.com", "b.com", "c.com"):
        await history.ip_history(name, "")
    assert list(history.history.answers) == ["b.com", "c.com"]


async def test_waits_after_a_refusal(source, monkeypatch):
    now = 1000.0
    monkeypatch.setattr(history.time, "monotonic", lambda: now)
    source.reply = httpx.Response(402, json=LIMIT)
    for _ in range(2):
        result = await history.ip_history("example.com", "")
        assert result.outcome == "error" and "Try again later" in result.message
    assert len(source.asked) == 1
    now += 61
    source.has()
    assert (await history.ip_history("example.com", "")).outcome == "info"


@pytest.mark.parametrize(
    "reply", [httpx.ConnectError("down"), httpx.ReadTimeout("slow"), httpx.Response(500),
              httpx.Response(200, text="<html>"), httpx.Response(200, json={"data": None}), httpx.Response(402, json={})],
)
async def test_a_broken_source_is_our_error(source, reply):
    source.reply = reply
    assert (await history.ip_history("example.com", "")).outcome == "error"


async def test_a_dead_domain_still_has_a_past(source, records):
    records["example.com", "A"] = dns.exception.Timeout()
    source.has(seen("1.1.1.1", JAN_2020, MAY_2021))
    result = await history.ip_history("example.com", "")
    assert result.message.startswith("1 address known") and "couldn't look up" in result.message
    assert result.details["findings"][0]["outcome"] == "info"


async def test_long_histories_are_cut(source, monkeypatch):
    monkeypatch.setattr(history, "MAX_RECORDS", 30)
    source.has(*(seen(f"8.8.8.{n}", JAN_2020, JAN_2020 + n) for n in range(30)))
    result = await history.ip_history("example.com", "")
    assert result.message.startswith("At least 30 addresses") and "This list shows 25." in result.message
    assert [f["name"] for f in result.details["findings"]][:2] == ["8.8.8.29", "8.8.8.28"]
    assert len(result.details["findings"]) == 25
