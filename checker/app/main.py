"""Web server: the page, the JSON API, the metrics and the health check."""

import asyncio
import logging
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from app import checks, status

log = logging.getLogger("uvicorn.error")

# Never add the domain as a label. Visitors can type endless different domains,
# and each one would create new time series until Prometheus runs out of memory.
CHECKS = Counter("checker_checks_total", "Checks run, by result.", ["check", "outcome"])
CHECK_SECONDS = Histogram(
    "checker_check_duration_seconds",
    "Time taken by one check.",
    ["check"],
    # 2.0 must stay a bucket: the SLO is "within 2 seconds".
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0),
)

ALL_CHECKS = {"dns": checks.check_dns, "ssl": checks.check_ssl, "http": checks.check_http}
for name in ALL_CHECKS:  # start every series at 0 so rate() sees the first failure
    CHECK_SECONDS.labels(name)
    for outcome in ("ok", "problem", "error"):
        CHECKS.labels(name, outcome)

app = FastAPI(title="Domain checker")


async def measured(name: str, domain: str) -> checks.CheckResult:
    started = time.perf_counter()
    try:
        result = await checks.run_check(ALL_CHECKS[name], domain)
    except Exception:  # a bug in our code: count it, log it, keep serving
        log.exception("%s check crashed", name)
        result = checks.CheckResult("error", "The checker had an internal error.")
    CHECK_SECONDS.labels(name).observe(time.perf_counter() - started)
    CHECKS.labels(name, result.outcome).inc()
    return result


@app.get("/api/check")
async def check(domain: str) -> dict:
    try:
        name = checks.normalise_domain(domain)
    except checks.InvalidDomain as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    results = await asyncio.gather(*(measured(check_name, name) for check_name in ALL_CHECKS))
    return {
        "domain": name,
        "checks": {key: result.as_dict() for key, result in zip(ALL_CHECKS, results)},
    }


@app.get("/api/status")
async def site_status() -> dict:
    """Uptime history of the monitored sites, and how we do against the SLO."""
    try:
        return await status.get()
    except status.StatusUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/healthz")
def healthz() -> dict:
    """For Kubernetes probes. It must not depend on other people's servers."""
    return {"status": "ok"}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(Path(__file__).parent / "static" / "index.html")
