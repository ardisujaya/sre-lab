"""Tools about the website: certificate, redirects, headers and HTTP versions."""

import asyncio
import os
import re
import socket
import ssl
import time
import warnings

import httpx
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app import checks
from app.checks import CheckResult
from app.tools.result import count, finding

HTTPS_PORT = 443
MAX_REDIRECTS = 10
MAX_VISIT = 20.0  # seconds, for all redirects together
MAX_NAMES = 50  # some certificates cover hundreds of domains
TLS_VERSIONS = {
    "TLS 1.3": ssl.TLSVersion.TLSv1_3,
    "TLS 1.2": ssl.TLSVersion.TLSv1_2,
    "TLS 1.1": ssl.TLSVersion.TLSv1_1,
    "TLS 1.0": ssl.TLSVersion.TLSv1,
}
OLD_VERSIONS = ("TLS 1.1", "TLS 1.0")
OUR_TLS_LIMITS = ("NO_PROTOCOLS_AVAILABLE", "NO_CIPHERS_AVAILABLE")


# --- Certificate ---


async def ssl_details(domain: str, _option: str) -> CheckResult:
    ip = await checks.resolve_public_ip(domain)
    chain, fault = await checks.read_chain(ip, domain, HTTPS_PORT)
    findings = await asyncio.gather(*(try_version(ip, domain, name) for name in TLS_VERSIONS))
    result = checks.judge_certificate(chain[0], fault)
    if fault and len(chain) == 1 and "local issuer" in fault:
        result.message += " The server probably forgets to send the intermediate certificate."
    elif result.outcome == "ok" and count(findings, "problem"):
        result.outcome = "problem"
        result.message += " But the server still accepts old TLS versions."

    names = covered_names(chain[0])
    result.details = {
        "names_covered": names[:MAX_NAMES] + ([f"and {len(names) - MAX_NAMES} more"] if len(names) > MAX_NAMES else []),
        "valid_from": chain[0].not_valid_before_utc.isoformat(),
        "expires": result.details["expires"],
        "key": describe_key(chain[0]),
        "chain": [f"{common_name(c.subject)}, issued by {common_name(c.issuer)}" for c in chain],
        "findings": findings,
    }
    return result


def covered_names(cert: x509.Certificate) -> list[str]:
    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    return [str(name.value) for name in names]


def common_name(name: x509.Name) -> str:
    found = name.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    return str(found[0].value) if found else name.rfc4514_string() or "(no name)"


def describe_key(cert: x509.Certificate) -> str:
    key = cert.public_key()
    if isinstance(key, rsa.RSAPublicKey):
        return f"RSA, {key.key_size} bits"
    if isinstance(key, ec.EllipticCurvePublicKey):
        return f"Elliptic curve, {key.key_size} bits"
    return type(key).__name__.removesuffix("PublicKey")


def only_version(version: ssl.TLSVersion) -> ssl.SSLContext:
    context = checks.untrusted_context()
    context.set_ciphers("DEFAULT:@SECLEVEL=0")  # or our own side refuses TLS 1.0 and 1.1
    with warnings.catch_warnings():  # Python warns that these versions are old. That's the point.
        warnings.simplefilter("ignore", DeprecationWarning)
        context.minimum_version = context.maximum_version = version
    return context


async def try_version(ip: str, domain: str, name: str) -> dict:
    """Connect with exactly one TLS version, and see whether the server agrees."""
    old = name in OLD_VERSIONS
    try:
        async with asyncio.timeout(checks.CONNECT_TIMEOUT):
            _, writer = await asyncio.open_connection(
                ip, HTTPS_PORT, ssl=only_version(TLS_VERSIONS[name]), server_hostname=domain
            )
        writer.transport.abort()
    except TimeoutError:
        return finding(name, "error", "No answer, so we can't tell.")
    except (ssl.SSLError, ConnectionResetError) as exc:
        if getattr(exc, "reason", None) in OUR_TLS_LIMITS:
            return finding(name, "error", "Our server can't speak this version, so we can't tell.")
        return finding(name, "ok" if old else "info", "Refused, as it should be." if old else "Not supported.")
    except OSError:
        return finding(name, "error", "Could not connect, so we can't tell.")
    return finding(name, "problem" if old else "ok", "Accepted, but old and unsafe." if old else "Supported.")


# --- Redirects and timing ---


async def follow(url: httpx.URL) -> tuple[list[dict], httpx.Response, str | None]:
    """Visit a page and every redirect after it.

    Each step gets a fresh look at where it leads: any site can redirect to a
    private address. Returns the steps, the last response, and what went wrong.
    """
    steps, seen = [], set()
    while True:
        seen.add(url)
        response, step = await visit(url)
        steps.append(step)
        if not response.has_redirect_location:
            return steps, response, None
        try:
            url = url.join(response.headers["location"]).copy_with(fragment=None)
        except httpx.InvalidURL:
            return steps, response, "It redirects to an address that is not valid."
        if url.scheme not in ("http", "https") or not is_allowed_host(host_of(url)):
            return steps, response, "It redirects to a place we don't follow."
        if url in seen:
            return steps, response, "The redirects go in a circle, so the page never opens."
        if len(steps) > MAX_REDIRECTS:
            return steps, response, f"Stopped after {MAX_REDIRECTS} redirects."


def host_of(url: httpx.URL) -> str:
    return url.raw_host.decode()  # url.host would turn xn--... back into other alphabets


def is_allowed_host(host: str) -> bool:
    if checks.parse_address(host):
        return True  # resolve_public_ip refuses the private ones
    try:
        checks.normalise_domain(host)
    except checks.InvalidDomain:
        return False
    return True


async def visit(url: httpx.URL) -> tuple[httpx.Response, dict]:
    """Ask for one page, and time each part of the work."""
    moments = {}

    async def trace(event: str, _info: dict) -> None:
        moments[event.split(".", 1)[1]] = time.perf_counter()  # such as connect_tcp.started

    def took(start: str, end: str) -> int:
        return round((moments[end] - moments[start]) * 1000) if start in moments and end in moments else 0

    moments["dns.started"] = time.perf_counter()
    ip = await checks.resolve_public_ip(host_of(url))
    moments["dns.complete"] = time.perf_counter()
    response = await checks.fetch_headers(url, ip, trace)
    return response, {
        "url": str(url),
        "status": response.status_code,
        "dns_ms": took("dns.started", "dns.complete"),
        "connect_ms": took("connect_tcp.started", "connect_tcp.complete"),
        "tls_ms": took("start_tls.started", "start_tls.complete"),
        "first_byte_ms": took("send_request_headers.started", "receive_response_headers.complete"),
    }


async def open_site(domain: str) -> tuple[list[dict], httpx.Response, str | None]:
    """Start where a browser once started, at http://. Some sites only have https://."""
    async with asyncio.timeout(MAX_VISIT):
        try:
            return await follow(httpx.URL(f"http://{domain}/"))
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return await follow(httpx.URL(f"https://{domain}/"))


async def redirects(domain: str, _option: str) -> CheckResult:
    steps, response, fault = await open_site(domain)
    total = sum(value for step in steps for key, value in step.items() if key.endswith("_ms"))
    details = {"steps": steps}
    if fault:
        return CheckResult("problem", fault, details=details)
    if response.status_code >= 500:
        return CheckResult("problem", f"The page answers with an error, status {response.status_code}.", details=details)
    if steps[-1]["url"].startswith("http://"):
        return CheckResult("problem", "The site answers on http://, which is not encrypted, and doesn't send visitors to https://.", details=details)
    hops = len(steps) - 1
    route = "No redirects" if not hops else "1 redirect" if hops == 1 else f"{hops} redirects"
    if response.status_code >= 400:  # some sites only refuse robots like us, so it's not surely a fault
        return CheckResult("info", f"The page answers with status {response.status_code}, not with its content.", details=details)
    return CheckResult("ok", f"{route}. The first byte of the page came after {total} ms.", details=details)


# --- Headers ---


async def http_headers(domain: str, _option: str) -> CheckResult:
    result = await checks.check_http(domain, include_headers=True)
    if result.outcome == "ok" and result.details["status"] >= 400:
        result.outcome = "info"
    return result


async def security_headers(domain: str, _option: str) -> CheckResult:
    """Judge the page that visitors end up on, after the redirects."""
    steps, response, fault = await open_site(domain)
    if fault:
        return CheckResult("problem", fault)
    findings = judge_headers(response.headers, steps[-1]["url"].startswith("https://"))
    good = count(findings, "ok")
    outcome = "ok" if good == len(findings) else "problem"
    message = f"{good} of {len(findings)} protections are on."
    return CheckResult(outcome, message, details={"page": steps[-1]["url"], "findings": findings})


def judge_headers(headers: httpx.Headers, encrypted: bool) -> list[dict]:
    policy = headers.get("content-security-policy", "")
    age = re.search(r"max-age\s*=\s*\"?(\d+)", headers.get("strict-transport-security", ""), re.I)
    framing = headers.get("x-frame-options", "").strip().lower()
    tests = [
        ("Strict-Transport-Security", encrypted and age and int(age[1]) > 0,
         "Browsers always use HTTPS for this site.",
         "Missing. A first visit over http:// can be intercepted."),
        ("Content-Security-Policy", policy,
         "The site limits where scripts and other content may come from.",
         "Missing. Injected scripts are not blocked."),
        ("X-Frame-Options", framing in ("deny", "sameorigin") or "frame-ancestors" in policy.lower(),
         "Other sites can't hide this page inside their own.",
         "Missing, and no frame-ancestors rule either. Other sites can show this page inside their own."),
        ("X-Content-Type-Options", headers.get("x-content-type-options", "").strip().lower() == "nosniff",
         "Browsers don't guess file types.",
         "Missing. Browsers may guess a file's type and run it as a script."),
        ("Referrer-Policy", headers.get("referrer-policy"),
         "The site decides what other sites learn about where visitors came from.",
         "Missing. Modern browsers then use a safe default."),
    ]
    return [finding(name, *(("ok", good) if passed else ("problem", bad))) for name, passed, good, bad in tests]


# --- HTTP versions ---


async def http_versions(domain: str, _option: str) -> CheckResult:
    ip = await checks.resolve_public_ip(domain)
    http2, http3, response = await asyncio.gather(
        speaks_http2(ip, domain),
        asyncio.to_thread(speaks_http3, ip),
        checks.fetch_headers(httpx.URL(f"https://{domain}/"), ip),
    )
    announced = bool(re.search(r"\bh3(-\d+)?=", response.headers.get("alt-svc", "")))
    if http3:
        third = finding("HTTP/3", "ok", "Supported." if announced else "The server answers, but doesn't tell browsers about it.")
    elif announced:
        third = finding("HTTP/3", "error", "The site announces it, but the server didn't answer us over UDP.")
    else:
        third = finding("HTTP/3", "info", "Not supported.")
    findings = [
        finding("HTTP/1.1", "ok", "Supported."),
        finding("HTTP/2", "ok", "Supported.") if http2 else finding("HTTP/2", "info", "Not supported."),
        third,
    ]
    newest = next(f["name"] for f in reversed(findings) if f["outcome"] == "ok")
    return CheckResult("ok", f"The newest version that works is {newest}.", details={"address": ip, "findings": findings})


async def speaks_http2(ip: str, domain: str) -> bool:
    """The HTTP version is agreed while the encryption is set up, in a step called ALPN."""
    context = checks.untrusted_context()
    context.set_alpn_protocols(["h2", "http/1.1"])
    async with asyncio.timeout(checks.CONNECT_TIMEOUT):
        _, writer = await asyncio.open_connection(ip, HTTPS_PORT, ssl=context, server_hostname=domain)
    protocol = writer.get_extra_info("ssl_object").selected_alpn_protocol()
    writer.transport.abort()
    return protocol == "h2"


QUIC_VERSION_1 = bytes.fromhex("00000001")


def speaks_http3(ip: str) -> bool:
    """Say hello in a QUIC version that doesn't exist.

    HTTP/3 runs on QUIC, over UDP. A QUIC server answers an unknown version with
    a list of the versions it knows (RFC 9000, section 6), so we can find out
    without a full HTTP/3 client.
    """
    our_id = os.urandom(8)
    unknown_version = bytes.fromhex("1a2a3a4a")
    hello = b"\xc0" + unknown_version + b"\x08" + os.urandom(8) + b"\x08" + our_id
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as udp:
        udp.settimeout(1.0)
        udp.connect((ip, HTTPS_PORT))
        for _attempt in range(2):  # UDP packets can get lost
            try:
                udp.send(hello.ljust(1200, b"\0"))  # servers ignore a shorter hello
                return knows_version_1(udp.recv(1500), our_id)
            except OSError:  # no answer in time, or nothing listens there
                continue
    return False


def knows_version_1(answer: bytes, our_id: bytes) -> bool:
    """Read: 1 byte of flags, version 0, our id, the server's id, then the versions."""
    if len(answer) < 7 or answer[1:5] != bytes(4) or answer[6 : 6 + answer[5]] != our_id:
        return False
    start = 6 + answer[5]
    start += 1 + answer[start] if start < len(answer) else 0
    versions = answer[start:]
    return QUIC_VERSION_1 in [versions[i : i + 4] for i in range(0, len(versions), 4)]
