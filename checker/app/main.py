"""Web server: the page, the JSON API, the metrics and the health check."""

import asyncio
import hashlib
import logging
import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from app import checks, status, tools
from app.tools.addresses import parse_subnet
from app.tools.network import is_port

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
# Traceroute and ping need a network that passes them on, and some don't.
DISABLED_TOOLS = set(os.environ.get("DISABLED_TOOLS", "").split(","))
TOOLS = {name: tool for name, tool in tools.TOOLS.items() if name not in DISABLED_TOOLS}

for name in [*ALL_CHECKS, *(f"tool_{name}" for name in TOOLS)]:  # start at 0, so rate() sees the first failure
    CHECK_SECONDS.labels(name)
    for outcome in ("ok", "info", "problem", "error"):
        CHECKS.labels(name, outcome)

STATIC = Path(__file__).parent / "static"


def fingerprint(folder: Path) -> str:
    """A short code that changes when any file changes.

    It is part of the address of the static files. Browsers and Cloudflare can
    then keep them forever, and still get the new ones after a deploy.
    """
    files = sorted(path for path in folder.iterdir() if path.is_file())
    return hashlib.sha256(b"".join(path.read_bytes() for path in files)).hexdigest()[:12]


STATIC_PATH = f"/static/{fingerprint(STATIC)}"
PAGE = (STATIC / "index.html").read_text().replace("/static/FINGERPRINT", STATIC_PATH)
# We tell other sites to send these, so we send them too.
SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=15552000",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}

app = FastAPI(title="Domain checker", docs_url=None, redoc_url=None)
app.mount(STATIC_PATH, StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def add_headers(request: Request, call_next) -> Response:
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    keep = request.url.path.startswith(STATIC_PATH) and response.status_code == 200
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if keep else "no-store"
    return response


async def measured(name: str, check, domain: str) -> checks.CheckResult:
    started = time.perf_counter()
    try:
        result = await checks.run_check(check, domain)
    except Exception:  # a bug in our code: count it, log it, keep serving
        log.exception("%s check crashed", name)
        result = checks.CheckResult("error", "The checker had an internal error.")
    CHECK_SECONDS.labels(name).observe(time.perf_counter() - started)
    CHECKS.labels(name, result.outcome).inc()
    return result


def valid_domain(raw: str) -> str:
    if checks.parse_address(raw):
        raise HTTPException(status_code=400, detail="This tool needs a domain, not an IP address.")
    try:
        return checks.normalise_domain(raw)
    except checks.InvalidDomain as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def valid_target(takes: str, typed: str, request: Request) -> str:
    """Read what the visitor typed, in the way this tool needs it."""
    if takes == "nothing":  # the target is the visitor. Cloudflare adds this header, and nobody else can.
        visitor = request.headers.get("CF-Connecting-IP") or request.client.host
        return checks.parse_address(visitor) or ""
    if takes == "subnet":
        if subnet := parse_subnet(typed):
            return subnet
        raise HTTPException(status_code=400, detail="Enter an address and its size, such as 192.168.1.0/24.")
    return (takes == "host" and checks.parse_address(typed)) or valid_domain(typed)


@app.get("/api/check")
async def check(domain: str) -> dict:
    name = valid_domain(domain)
    results = await asyncio.gather(
        *(measured(key, function, name) for key, function in ALL_CHECKS.items())
    )
    return {
        "domain": name,
        "checks": {key: result.as_dict() for key, result in zip(ALL_CHECKS, results)},
    }


@app.get("/api/options")
def list_tools() -> dict:
    """The tools that work here, and what each one needs. The page shows only these."""
    return {name: {"takes": tool.takes, "options": tool.options} for name, tool in TOOLS.items()}


@app.get("/api/tools/{name}")
async def use_tool(name: str, request: Request, domain: str = "", option: str = "") -> dict:
    tool = TOOLS.get(name)
    if not tool:
        raise HTTPException(status_code=404, detail="There is no such tool.")
    if name == "port":
        if not is_port(option):
            raise HTTPException(status_code=400, detail="Enter one port from 1 to 65535.")
    elif tool.options and option not in tool.options:
        raise HTTPException(status_code=400, detail="Choose one of: " + ", ".join(tool.options) + ".")
    # Every DNS record type needs a domain, except PTR: the name of an address.
    target = valid_target("host" if option == "PTR" else tool.takes, domain, request)
    result = await measured(f"tool_{name}", lambda t: tool.run(t, option), target)
    return {"domain": target, "result": result.as_dict()}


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
def index() -> HTMLResponse:
    return HTMLResponse(PAGE)
