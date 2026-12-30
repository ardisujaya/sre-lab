"""Check a fixed list of sites on a schedule and publish the results as metrics.

It asks our own API, the same way a visitor would. So every scheduled check
gives two answers:

  1. Is the site up? This feeds the uptime history on the page.
  2. Did OUR service give a proper answer quickly enough? This feeds the SLO.

Prometheus stores the history, so there is no separate database to run.
Domains can be a metric label here, because the list is short and we choose it.
"""

import asyncio
import logging
import math
import os
import time
from datetime import datetime

import httpx
from prometheus_client import Counter, Gauge, Histogram, start_http_server

log = logging.getLogger("monitor")

SLO_SECONDS = 2.0
REQUEST_TIMEOUT = 20.0
# Prometheus must read every counter at 0 before the first check. It measures
# growth between readings, so it would never see a failure that came earlier.
START_DELAY = 30.0

REQUESTS = Counter(
    "monitor_requests_total",
    "Scheduled requests to our own API. good: complete answer within the target. "
    "slow: complete but late. failed: no answer, or a check had an error.",
    ["result"],
)
REQUEST_SECONDS = Histogram(
    "monitor_request_duration_seconds",
    "Time our API took to give a complete answer.",
    buckets=(0.1, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0, 20.0),
)
SITE_CHECKS = Counter(
    "monitor_site_checks_total", "Scheduled checks of a site.", ["domain", "result"]
)
SITE_UP = Gauge(
    "monitor_site_up", "1: the site answers. 0: it does not. NaN: we could not tell.", ["domain"]
)
SITE_RESPONSE = Gauge(
    "monitor_site_response_seconds", "Time the site took to answer. NaN: it did not, or we could not tell.", ["domain"]
)
SITE_CERT_EXPIRY = Gauge(
    "monitor_site_certificate_expiry_timestamp_seconds",
    "When the site's certificate expires, in Unix time.",
    ["domain"],
)


def start_series_at_zero(domains: list[str]) -> None:
    for result in ("good", "slow", "failed"):
        REQUESTS.labels(result)
    for domain in domains:
        for result in ("up", "down", "unknown"):
            SITE_CHECKS.labels(domain, result)


async def check_once(client: httpx.AsyncClient, domain: str) -> None:
    started = time.perf_counter()
    try:
        response = await client.get("/api/check", params={"domain": domain})
        response.raise_for_status()
        results = response.json()["checks"]
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        log.warning("Our API did not answer for %s: %r", domain, exc)
        results = None
    seconds = time.perf_counter() - started
    record_our_service(results, seconds)
    record_site(domain, results)


def record_our_service(results: dict | None, seconds: float) -> None:
    if results is None or any(r["outcome"] == "error" for r in results.values()):
        REQUESTS.labels("failed").inc()
        return  # a quick failure must not make us look fast

    REQUEST_SECONDS.observe(seconds)
    if seconds > SLO_SECONDS:
        REQUESTS.labels("slow").inc()
    else:
        REQUESTS.labels("good").inc()


def record_site(domain: str, results: dict | None) -> None:
    outcome = results["http"]["outcome"] if results else "error"
    if outcome == "error":  # our fault, so it must not count against the site
        SITE_UP.labels(domain).set(math.nan)
        SITE_RESPONSE.labels(domain).set(math.nan)  # or the graph repeats the last value
        SITE_CHECKS.labels(domain, "unknown").inc()
        return

    SITE_UP.labels(domain).set(1 if outcome == "ok" else 0)
    SITE_CHECKS.labels(domain, "up" if outcome == "ok" else "down").inc()
    details = results["http"]["details"]
    SITE_RESPONSE.labels(domain).set(details.get("response_ms", math.nan) / 1000)
    if "expires" in results["ssl"]["details"]:
        expires = datetime.fromisoformat(results["ssl"]["details"]["expires"])
        SITE_CERT_EXPIRY.labels(domain).set(expires.timestamp())


async def check_forever(
    client: httpx.AsyncClient, domain: str, interval: float, delay: float
) -> None:
    await asyncio.sleep(delay)  # spread the sites out over the interval
    while True:
        started = time.monotonic()
        try:
            await check_once(client, domain)
        except Exception:  # one bad answer must not end the monitoring
            log.exception("Could not record the check of %s", domain)
        await asyncio.sleep(max(0, interval - (time.monotonic() - started)))


async def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    domains = [d.strip() for d in os.environ["MONITOR_DOMAINS"].split(",") if d.strip()]
    interval = float(os.environ.get("MONITOR_INTERVAL_SECONDS", "30"))
    start_series_at_zero(domains)
    start_http_server(9100)
    async with httpx.AsyncClient(
        base_url=os.environ["CHECKER_URL"], timeout=REQUEST_TIMEOUT, trust_env=False
    ) as client:
        await asyncio.gather(
            *(
                check_forever(client, domain, interval, START_DELAY + i * interval / len(domains))
                for i, domain in enumerate(domains)
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
