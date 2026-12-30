"""Tests for the scheduled checks and the status page data."""

import math

import httpx
import pytest
from prometheus_client import REGISTRY

from app import monitor, status

DOMAIN = "shop.example.com"


def answer(http="ok", dns="ok"):
    return {
        "dns": {"outcome": dns, "details": {}},
        "ssl": {"outcome": "ok", "details": {"expires": "2030-01-01T00:00:00+00:00"}},
        "http": {"outcome": http, "details": {"response_ms": 250}},
    }


def value(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0


async def run_once(handler):
    """Run one scheduled check against a fake API. Returns what it counted."""

    def counts():
        found = {r: value("monitor_requests_total", result=r) for r in ("good", "slow", "failed")}
        for r in ("up", "down", "unknown"):
            found[r] = value("monitor_site_checks_total", domain=DOMAIN, result=r)
        return found

    before = counts()
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(base_url="http://checker", transport=transport) as client:
        await monitor.check_once(client, DOMAIN)
    return {key for key, count in counts().items() if count > before[key]}


@pytest.mark.parametrize(
    "results, counted",
    [
        (answer(), {"good", "up"}),
        (answer(http="problem"), {"good", "down"}),  # the site is down, we are fine
        (answer(http="error"), {"failed", "unknown"}),  # our fault: don't blame the site
        (answer(dns="error"), {"failed", "up"}),
    ],
)
async def test_separates_their_faults_from_ours(results, counted):
    assert await run_once(lambda r: httpx.Response(200, json={"checks": results})) == counted


async def test_our_api_failing_is_our_fault():
    assert await run_once(lambda r: httpx.Response(500)) == {"failed", "unknown"}
    for metric in ("monitor_site_up", "monitor_site_response_seconds"):
        assert math.isnan(REGISTRY.get_sample_value(metric, {"domain": DOMAIN}))


async def test_quick_failures_do_not_make_us_look_fast():
    timed = "monitor_request_duration_seconds_count"
    before = value(timed)
    await run_once(lambda r: httpx.Response(500))
    assert value(timed) == before
    await run_once(lambda r: httpx.Response(200, json={"checks": answer()}))
    assert value(timed) == before + 1


async def test_slow_answer(monkeypatch):
    monkeypatch.setattr(monitor, "SLO_SECONDS", 0)
    counted = await run_once(lambda r: httpx.Response(200, json={"checks": answer()}))
    assert counted == {"slow", "up"}


@pytest.fixture
def prometheus(monkeypatch):
    """Answer every Prometheus query with one site and a 99.8% good share."""

    def handler(request):
        promql = request.url.params["query"]
        if request.url.path.endswith("query_range"):
            start = float(request.url.params["start"])
            series = {"metric": {"domain": DOMAIN}, "values": [[start + 22 * 3600, "0.5"], [start + 23 * 3600, "1"]]}
        elif "monitor_requests_total" in promql:
            series = {"metric": {}, "value": [0, "0.998"]}
        elif promql == "monitor_site_up":
            series = {"metric": {"domain": DOMAIN}, "value": [0, "NaN"]}
        else:
            series = {"metric": {"domain": DOMAIN}, "value": [0, "0.75"]}
        return httpx.Response(200, json={"data": {"result": [series]}})

    real = httpx.AsyncClient
    monkeypatch.setattr(status, "PROMETHEUS_URL", "http://prometheus")
    monkeypatch.setattr(
        status.httpx,
        "AsyncClient",
        lambda **options: real(transport=httpx.MockTransport(handler), **options),
    )


async def test_status(prometheus):
    result = await status.load()
    site = result["sites"][0]
    assert site["up"] is None
    assert site["uptime_24h"] == 0.75
    assert site["hours"] == [None] * 22 + [0.5, 1.0]
    # 0.2% of requests failed and 0.5% may fail, so 60% of the budget is left.
    assert result["slo"]["budget_left"] == pytest.approx(0.6)


async def test_status_without_prometheus():
    with pytest.raises(status.StatusUnavailable):
        await status.load()
