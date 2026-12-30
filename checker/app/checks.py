"""The three checks: DNS, SSL and HTTP.

Each check returns a CheckResult with one of three outcomes:

  ok       the check ran and the domain looks healthy
  problem  the check ran and the domain has a fault (expired cert, no DNS, ...)
  error    we could not find out, because something on OUR side failed

The single tools have one more: info, for an answer that is neither good nor
bad, such as "the domain has no MX records".

Keeping "problem" and "error" apart matters for the SLO. If someone types a
domain with an expired certificate, we did our job. Only "error" is our outage.
"""

import asyncio
import errno
import ipaddress
import re
import ssl
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

import certifi
import dns.asyncresolver
import dns.exception
import dns.resolver
import httpx
import idna
from cryptography import x509

CONNECT_TIMEOUT = 5.0  # seconds, for each network step
DNS_TIMEOUT = 3.0
# DNS packets sometimes get lost. Ask again soon: the default is to wait 2 seconds,
# which is already our whole target for a complete answer.
DNS_RETRY_AFTER = 0.5
CERT_WARNING_DAYS = 14
RECORD_TYPES = ("A", "AAAA", "CNAME", "MX", "NS", "TXT")
LABEL = re.compile(r"^(?!-)[a-z0-9_-]{1,63}(?<!-)$")
CONTROL_DOMAIN = "example.com"  # known to work, to test our own DNS
INTERNAL_SUFFIXES = ("local", "localhost", "internal", "arpa", "onion")
# Errors that mean this machine has a network problem, not the target.
OUR_ERRNOS = {errno.EPERM, errno.EACCES, errno.ENETUNREACH, errno.ENETDOWN, errno.EADDRNOTAVAIL, errno.EMFILE}


@dataclass
class CheckResult:
    outcome: str
    message: str
    duration_ms: int = 0
    details: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


class InvalidDomain(ValueError):
    """The input is not a public domain name we are willing to check."""


class TargetProblem(Exception):
    """The domain has a fault. The checker itself worked."""


class OurDnsFailed(Exception):
    """Our own DNS server is broken, so we know nothing about the domain."""


def normalise_domain(raw: str) -> str:
    """Turn user input into a plain ASCII domain, or raise InvalidDomain."""
    text = raw.strip().lower()
    text = re.sub(r"^https?://", "", text)  # people paste whole URLs
    text = re.split(r"[/?#]", text, maxsplit=1)[0].rstrip(".")
    try:
        domain = idna.encode(text, uts46=True).decode() if not text.isascii() else text
    except idna.IDNAError as exc:
        raise InvalidDomain("That is not a valid domain name.") from exc

    labels = domain.split(".")
    if len(domain) > 253 or not all(LABEL.match(label) for label in labels):
        raise InvalidDomain("That is not a valid domain name.")
    if len(labels) < 2 or labels[-1].isdigit():
        raise InvalidDomain("Enter a full domain, such as example.com.")
    if labels[-1] in INTERNAL_SUFFIXES:
        raise InvalidDomain("Internal domain names can't be checked.")
    return domain


def parse_address(raw: str) -> str | None:
    """Return a typed IP address in its normal form, or None if it isn't one.

    ipaddress is strict. It refuses other spellings of an IPv4 address, such as
    127.1 or 0177.0.0.1, which some programs read as a private address.
    """
    try:
        ip = ipaddress.ip_address(raw.strip().removeprefix("[").removesuffix("]"))
    except ValueError:
        return None
    return None if getattr(ip, "scope_id", None) else str(ip)


def is_public(address: str) -> bool:
    """Say whether an address is on the public internet.

    Visitors choose which host we connect to. Without this, someone could point
    a domain at 127.0.0.1 or 169.254.169.254 and use us to reach private
    services on our own network. That attack is called SSRF.
    """
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast:
        return False
    if ip.version == 6:
        # Only ordinary IPv6. This drops formats that wrap an IPv4 address.
        return ip in ipaddress.ip_network("2000::/3") and ip.sixtofour is None
    return True


async def resolve(domain: str, record_type: str) -> dns.resolver.Answer:
    resolver = dns.asyncresolver.get_default_resolver()
    resolver.timeout = DNS_RETRY_AFTER
    # The final dot means "exactly this name", never one inside our cluster.
    return await resolver.resolve(domain + ".", record_type, lifetime=DNS_TIMEOUT)


async def our_dns_works() -> bool:
    """Look up a domain that always exists."""
    try:
        await resolve(CONTROL_DOMAIN, "A")
    except dns.exception.DNSException:
        return False
    return True


async def lookup(domain: str, record_type: str, must_exist: bool = True) -> list[str]:
    """Return records of one type. An empty list means there are none.

    Use must_exist=False for a name that is often missing, such as _dmarc.example.com.
    """
    try:
        answer = await resolve(domain, record_type)
    except dns.resolver.NoAnswer:
        return []
    except dns.resolver.NXDOMAIN as exc:
        if not must_exist:
            return []
        raise TargetProblem("This domain does not exist in DNS.") from exc
    except dns.resolver.NoNameservers as exc:
        # "Server failure" can come from the domain's DNS or from our own.
        if not await our_dns_works():
            raise OurDnsFailed from exc
        raise TargetProblem("The domain's DNS servers returned an error.") from exc
    return sorted(record.to_text() for record in answer)


async def resolve_public_ip(domain: str) -> str:
    """Pick the address to connect to.

    Checks and tools connect to this exact address. If they looked the name
    up again, the answer could change to a private address in between.
    Some tools also take an address instead of a domain.
    """
    if parse_address(domain):
        if not is_public(domain):
            raise TargetProblem("That is a private address, so we leave it alone.")
        return domain
    addresses = await lookup(domain, "A") or await lookup(domain, "AAAA")
    if not addresses:
        raise TargetProblem("The domain has no A or AAAA record.")
    if not all(is_public(address) for address in addresses):
        raise TargetProblem("The domain points to a private address.")
    return addresses[0]


async def check_dns(domain: str) -> CheckResult:
    answers = await asyncio.gather(*(lookup(domain, t) for t in RECORD_TYPES))
    records = {t: found for t, found in zip(RECORD_TYPES, answers) if found}
    if "A" not in records and "AAAA" not in records:
        return CheckResult(
            "problem", "The domain has no A or AAAA record.", details={"records": records}
        )
    total = sum(len(found) for found in records.values())
    return CheckResult("ok", f"Found {total} {'record' if total == 1 else 'records'}.", details={"records": records})


async def fetch_chain(
    ip: str, domain: str, port: int, context: ssl.SSLContext
) -> list[x509.Certificate]:
    """Return the certificates the server sends. The first one is its own."""
    async with asyncio.timeout(CONNECT_TIMEOUT):
        _, writer = await asyncio.open_connection(
            ip, port, ssl=context, server_hostname=domain
        )
    try:
        chain = writer.get_extra_info("ssl_object").get_unverified_chain()
    finally:
        writer.transport.abort()  # we have the certificates, no need for a goodbye
    return [x509.load_der_x509_certificate(der) for der in chain]


def trusted_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def untrusted_context() -> ssl.SSLContext:
    """Accept any certificate, so that we can read the details of a bad one."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


async def check_ssl(domain: str, port: int = 443) -> CheckResult:
    ip = await resolve_public_ip(domain)
    chain, fault = await read_chain(ip, domain, port)
    return judge_certificate(chain[0], fault)


async def read_chain(
    ip: str, domain: str, port: int = 443
) -> tuple[list[x509.Certificate], str | None]:
    """Return the certificates, and why a browser would not trust them (or None)."""
    try:
        return await fetch_chain(ip, domain, port, trusted_context()), None
    except ssl.SSLCertVerificationError as exc:
        return await fetch_chain(ip, domain, port, untrusted_context()), exc.verify_message


def judge_certificate(cert: x509.Certificate, fault: str | None) -> CheckResult:
    expires = cert.not_valid_after_utc
    days_left = (expires - datetime.now(timezone.utc)).days
    details = {
        "expires": expires.isoformat(),
        "days_left": days_left,
        "issuer": cert.issuer.rfc4514_string(),
    }
    if fault:
        return CheckResult("problem", f"Certificate not trusted: {fault}.", details=details)
    if days_left < CERT_WARNING_DAYS:
        return CheckResult(
            "problem", f"Certificate expires in {days_left} days.", details=details
        )
    return CheckResult("ok", f"Certificate is valid for {days_left} more days.", details=details)


async def check_http(
    domain: str, https_port: int = 443, http_port: int = 80, include_headers: bool = False
) -> CheckResult:
    """Ask for the home page. Try HTTPS first, then plain HTTP."""
    ip = await resolve_public_ip(domain)
    try:
        return await request_home_page("https", ip, domain, https_port, include_headers)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return await request_home_page("http", ip, domain, http_port, include_headers)


async def request_home_page(
    scheme: str, ip: str, domain: str, port: int, include_headers: bool
) -> CheckResult:
    started = time.perf_counter()
    response = await fetch_headers(httpx.URL(f"{scheme}://{domain}:{port}/"), ip)
    response_ms = round((time.perf_counter() - started) * 1000)

    details = {"scheme": scheme, "status": response.status_code, "response_ms": response_ms}
    if "location" in response.headers:
        details["redirects_to"] = response.headers["location"]
    if include_headers:
        details["headers"] = [f"{name}: {value}" for name, value in response.headers.multi_items()]
    message = f"Answered with status {response.status_code} over {scheme.upper()}."
    # A 404 still proves the server is up. A 5xx means it is failing.
    outcome = "problem" if response.status_code >= 500 else "ok"
    return CheckResult(outcome, message, details=details)


async def fetch_headers(url: httpx.URL, ip: str, trace=None) -> httpx.Response:
    """Ask one address for a page, and read only the headers.

    httpx calls trace at every step of the connection, which gives the timings.
    """
    extensions = {"sni_hostname": url.raw_host.decode()}
    if trace:
        extensions["trace"] = trace
    # verify=False because the SSL check already reports certificate faults.
    # Redirects are never followed here: they could lead to a private host.
    # trust_env=False ignores proxy variables, so we connect to the checked IP.
    async with httpx.AsyncClient(
        verify=False, follow_redirects=False, trust_env=False, timeout=CONNECT_TIMEOUT
    ) as client:
        async with client.stream(
            "GET",
            url.copy_with(host=ip),
            headers={"Host": url.netloc.decode(), "User-Agent": "sre-lab-checker/0.1"},
            extensions=extensions,
        ) as response:  # stream: never download the page itself
            return response


async def run_check(check, domain: str) -> CheckResult:
    """Run one check, time it, and turn every exception into an outcome."""
    started = time.perf_counter()
    try:
        result = await check(domain)
    except TargetProblem as exc:
        result = CheckResult("problem", str(exc))
    except OurDnsFailed:
        result = CheckResult("error", "Our DNS server is not working.")
    except dns.exception.Timeout:
        result = CheckResult("error", "Our DNS lookup timed out.")
    except (TimeoutError, httpx.TimeoutException):
        result = CheckResult("problem", "The server did not answer in time.")
    except (OSError, httpx.TransportError) as exc:
        if find_errno(exc) in OUR_ERRNOS:
            result = CheckResult("error", "Our network could not reach the server.")
        else:
            result = CheckResult("problem", "Could not connect to the server.")
    result.duration_ms = round((time.perf_counter() - started) * 1000)
    return result


def find_errno(exc: BaseException | None) -> int | None:
    """httpx wraps the original OSError, so walk back through the causes."""
    while exc is not None:
        if isinstance(exc, OSError) and exc.errno:
            return exc.errno
        exc = exc.__cause__ or exc.__context__
    return None
