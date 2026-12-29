"""Read uptime history and SLO results from Prometheus for the page."""

import asyncio
import math
import os
import time

import httpx

PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "")
SLO_TARGET = 0.995
SLO_WINDOW = "28d"
CACHE_SECONDS = 15
HOUR = 3600


def uptime(window: str) -> str:
    """PromQL for the share of checks that found the site up. Unknown is left out."""
    return (
        f'sum by (domain) (increase(monitor_site_checks_total{{result="up"}}[{window}]))'
        f' / sum by (domain) (increase(monitor_site_checks_total{{result=~"up|down"}}[{window}]))'
    )


GOOD_SHARE = (
    f'sum(increase(monitor_requests_total{{result="good"}}[{SLO_WINDOW}]))'
    f" / sum(increase(monitor_requests_total[{SLO_WINDOW}]))"
)


class StatusUnavailable(Exception):
    """Prometheus is not set up, or did not answer."""


def number(text: str) -> float | None:
    value = float(text)
    return value if math.isfinite(value) else None


async def query(client: httpx.AsyncClient, promql: str) -> dict[str, float | None]:
    """Run an instant query. Returns {domain: value}, or {"": value} without domains."""
    response = await client.get("/api/v1/query", params={"query": promql})
    response.raise_for_status()
    return {
        series["metric"].get("domain", ""): number(series["value"][1])
        for series in response.json()["data"]["result"]
    }


async def query_hours(client: httpx.AsyncClient, now: float) -> dict[str, list[float | None]]:
    """Uptime in each of the last 24 hours, oldest first. None means no data."""
    times = [now - HOUR * back for back in range(23, -1, -1)]
    response = await client.get(
        "/api/v1/query_range",
        params={"query": uptime("1h"), "start": times[0], "end": times[-1], "step": HOUR},
    )
    response.raise_for_status()
    hours = {}
    for series in response.json()["data"]["result"]:
        found = {round((float(t) - times[0]) / HOUR): number(v) for t, v in series["values"]}
        hours[series["metric"]["domain"]] = [found.get(slot) for slot in range(24)]
    return hours


async def load() -> dict:
    if not PROMETHEUS_URL:
        raise StatusUnavailable("Monitoring is not set up here.")
    try:
        async with httpx.AsyncClient(
            base_url=PROMETHEUS_URL, timeout=5, trust_env=False
        ) as client:
            up, response, cert, day, hours, good = await asyncio.gather(
                query(client, "monitor_site_up"),
                query(client, "monitor_site_response_seconds"),
                query(client, "monitor_site_certificate_expiry_timestamp_seconds - time()"),
                query(client, uptime("24h")),
                query_hours(client, time.time()),
                query(client, GOOD_SHARE),
            )
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise StatusUnavailable("The monitoring system did not answer.") from exc

    share = good.get("")
    return {
        "sites": [
            {
                "domain": domain,
                "up": None if up[domain] is None else up[domain] == 1,
                "uptime_24h": day.get(domain),
                "hours": hours.get(domain, [None] * 24),
                "response_seconds": response.get(domain),
                "certificate_days": None if cert.get(domain) is None else int(cert[domain] // 86400),
            }
            for domain in sorted(up)
        ],
        "slo": {
            "target": SLO_TARGET,
            "window": SLO_WINDOW,
            "good_share": share,
            # 1 means nothing used, 0 means all used, below 0 means we missed it.
            "budget_left": None if share is None else 1 - (1 - share) / (1 - SLO_TARGET),
        },
    }


_lock = asyncio.Lock()
_cached: tuple[float, dict] | None = None


async def get() -> dict:
    """Return the status, asking Prometheus at most once every few seconds."""
    global _cached
    async with _lock:
        if _cached is None or time.monotonic() - _cached[0] > CACHE_SECONDS:
            _cached = (time.monotonic(), await load())
        return _cached[1]
