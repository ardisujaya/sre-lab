"""The single tools: DNS lookup, ping, traceroute, port check, headers, WHOIS.

They follow the same rules as the checks. Every tool that connects to the
domain uses resolve_public_ip, so none can reach a private address.
"""

import asyncio
import ipaddress
import re
import time

import dns.asyncresolver
import dns.exception
import dns.flags
import dns.resolver
import dns.reversename
import httpx
from publicsuffixlist import PublicSuffixList

from app import checks, icmp
from app.checks import CheckResult, TargetProblem

DNS_TYPES = ("A", "AAAA", "CNAME", "MX", "NS", "TXT", "SOA", "CAA", "PTR")
# The common ports, by name. A visitor may also type one other port.
PORTS = {
    "22": "SSH",
    "53": "DNS",
    "80": "HTTP",
    "443": "HTTPS",
    "587": "email sending",
    "993": "email reading (IMAP)",
    "3306": "MySQL",
    "5432": "PostgreSQL",
}
PINGS = 4
MAX_HOPS = 24
RDAP_DIRECTORY = "https://data.iana.org/rdap/dns.json"
DAY = 86400

suffixes = PublicSuffixList()


async def ipv4_of(domain: str) -> str:
    ip = await checks.resolve_public_ip(domain)
    if ":" in ip:
        raise TargetProblem("This tool needs IPv4, and the domain only has IPv6.")
    return ip


async def dns_lookup(domain: str, record_type: str) -> CheckResult:
    if record_type == "PTR":
        return await reverse_lookup(domain)
    records = await checks.lookup(domain, record_type)
    if not records:
        return CheckResult("ok", f"The domain has no {record_type} records.")
    noun = "record" if len(records) == 1 else "records"
    return CheckResult(
        "ok", f"Found {len(records)} {record_type} {noun}.", details={record_type: records}
    )


async def reverse_lookup(target: str) -> CheckResult:
    """Find the name of an IP address. For a domain, use the domain's address."""
    ip = await checks.resolve_public_ip(target)
    question = dns.reversename.from_address(ip).to_text(omit_final_dot=True)
    try:
        names = await checks.lookup(question, "PTR")
    except TargetProblem as exc:
        if not isinstance(exc.__cause__, dns.resolver.NXDOMAIN):
            raise
        names = []
    if not names:
        return CheckResult("ok", f"{ip} has no PTR record.", details={"address": ip})
    return CheckResult("ok", f"{ip} points to {names[0].rstrip('.')}.", details={"address": ip, "PTR": names})


async def ping(domain: str, _option: str) -> CheckResult:
    ip = await ipv4_of(domain)
    times = []
    for sequence in range(1, PINGS + 1):
        answer = await asyncio.to_thread(icmp.probe, ip, sequence)
        if answer and answer.reached:
            times.append(answer.ms)
    details = {"address": ip, "sent": PINGS, "received": len(times)}
    if not times:
        return CheckResult(
            "problem",
            "No answer. Many servers ignore ping, so the site may still be up.",
            details=details,
        )
    details |= {
        "fastest_ms": round(min(times), 1),
        "average_ms": round(sum(times) / len(times), 1),
        "slowest_ms": round(max(times), 1),
    }
    return CheckResult("ok", f"{len(times)} of {PINGS} pings were answered.", details=details)


async def traceroute(domain: str, _option: str) -> CheckResult:
    ip = await ipv4_of(domain)
    # Ask about every distance at once. One at a time could take a minute.
    answers = await asyncio.gather(
        *(asyncio.to_thread(icmp.probe, ip, ttl, ttl, 2.0) for ttl in range(1, MAX_HOPS + 1))
    )
    hops, reached = [], False
    for ttl, answer in enumerate(answers, start=1):
        hops.append(f"{ttl}. {describe_hop(answer)}")
        if answer and answer.reached:
            reached = True
            break
    if not any(answers):
        return CheckResult("problem", "No router answered.", details={"address": ip})
    if not reached:
        while hops[-1].endswith("no answer"):  # silence after the last router
            hops.pop()
        message = f"The trail goes quiet after {len(hops)} hops. Many servers don't answer."
        return CheckResult("problem", message, details={"address": ip, "hops": hops})
    return CheckResult("ok", f"Reached in {len(hops)} hops.", details={"address": ip, "hops": hops})


def describe_hop(answer: icmp.Answer | None) -> str:
    if answer is None:
        return "no answer"
    # The first hops are our own network. Visitors don't need its addresses.
    public = ipaddress.ip_address(answer.address).is_global
    return f"{answer.address if public else 'private network'}, {answer.ms:.1f} ms"


def is_port(text: str) -> bool:
    """One port number. No lists or ranges, so this can't become a port scanner."""
    return text.isascii() and text.isdigit() and len(text) <= 5 and 1 <= int(text) <= 65535


async def port_check(domain: str, port: str) -> CheckResult:
    ip = await checks.resolve_public_ip(domain)
    name = f"Port {port} ({PORTS[port]})" if port in PORTS else f"Port {port}"
    details = {"address": ip}
    started = time.perf_counter()
    try:
        async with asyncio.timeout(checks.CONNECT_TIMEOUT):
            _, writer = await asyncio.open_connection(ip, int(port))
    except TimeoutError:
        return CheckResult(
            "ok", f"{name} did not answer. A firewall probably blocks it.", details=details
        )
    except ConnectionRefusedError:
        return CheckResult("ok", f"{name} is closed.", details=details)
    writer.transport.abort()
    details["response_ms"] = round((time.perf_counter() - started) * 1000)
    return CheckResult("ok", f"{name} is open.", details=details)


async def http_headers(domain: str, _option: str) -> CheckResult:
    return await checks.check_http(domain, include_headers=True)


# --- WHOIS ---


class Directory:
    """IANA's list of which server knows each ending (.com, .id), kept for a day."""

    def __init__(self) -> None:
        self.servers: dict[str, str] = {}
        self.loaded_at = float("-inf")

    async def server_for(self, client: httpx.AsyncClient, ending: str) -> str | None:
        if time.monotonic() - self.loaded_at > DAY:
            response = await client.get(RDAP_DIRECTORY)
            response.raise_for_status()
            self.servers = {
                name: next((url for url in urls if url.startswith("https")), urls[0])
                for names, urls in response.json()["services"]
                for name in names
            }
            self.loaded_at = time.monotonic()
        return self.servers.get(ending)


directory = Directory()


async def whois(domain: str, _option: str) -> CheckResult:
    """Use RDAP, which replaced WHOIS. Use old WHOIS where RDAP doesn't exist."""
    registered = suffixes.privatesuffix(domain)
    if not registered:
        raise TargetProblem("That is a public ending, not a registered domain.")
    ending = registered.rsplit(".", 1)[-1]
    try:
        async with httpx.AsyncClient(
            timeout=checks.CONNECT_TIMEOUT, follow_redirects=True, max_redirects=3, trust_env=False
        ) as client:
            server = await directory.server_for(client, ending)
            if server:
                details = await ask_rdap(client, server, registered)
            else:
                details = await ask_whois(registered, ending)
    except (httpx.HTTPError, OSError, TimeoutError, ValueError):
        # A registry that fails says nothing about the domain itself.
        return CheckResult("error", "The registry did not answer. Try again later.")
    if not details:
        return CheckResult("problem", f"{registered} is not registered.")
    signed = without_empty({"dnssec": await dnssec(registered)})
    return CheckResult(
        "ok", f"{registered} is registered.", details={"domain": registered} | details | signed
    )


async def dnssec(domain: str) -> str | None:
    """Say whether the domain's DNS answers are signed. None if we can't tell.

    The registry publishes a DS record for a signed domain. Our DNS resolver
    checks the signatures and sets the AD flag ("authentic data") if they are good.
    """
    try:
        await checks.resolve(domain, "DS")
    except dns.resolver.NoAnswer:
        return "Not signed"
    except dns.exception.DNSException:
        return None
    try:
        return "Signed and valid" if await ask_signed(domain) & dns.flags.AD else "Signed"
    except dns.resolver.NoNameservers:
        pass  # a resolver hides answers with a bad signature
    except dns.exception.DNSException:
        return "Signed"
    try:  # does it work when we ask the resolver not to check?
        await ask_signed(domain, dns.flags.CD)
    except dns.exception.DNSException:
        return "Signed"
    return "Signed, but the signature is wrong. Many visitors can't open this domain."


async def ask_signed(domain: str, extra_flag: int = 0) -> int:
    """Look up the domain with DNSSEC turned on, and return the answer's flags."""
    resolver = dns.asyncresolver.Resolver()
    resolver.timeout = checks.DNS_RETRY_AFTER
    resolver.flags = dns.flags.RD | dns.flags.AD | extra_flag
    resolver.use_edns(0, dns.flags.DO, 1232)
    answer = await resolver.resolve(domain + ".", "SOA", lifetime=checks.DNS_TIMEOUT)
    return answer.response.flags


async def ask_rdap(client: httpx.AsyncClient, server: str, domain: str) -> dict:
    response = await client.get(f"{server.rstrip('/')}/domain/{domain}")
    if response.status_code == 404:
        return {}
    response.raise_for_status()
    data = response.json()
    dates = {e.get("eventAction"): e.get("eventDate", "")[:10] for e in data.get("events", [])}
    registrar = next(
        (e for e in data.get("entities", []) if "registrar" in e.get("roles", [])), {}
    )
    names = [f[3] for f in registrar.get("vcardArray", [None, []])[1] if f[0] == "fn"]
    # Owner details are left out on purpose, even where a registry shows them.
    return without_empty(
        {
            "registrar": names[0] if names else None,
            "registered": dates.get("registration"),
            "expires": dates.get("expiration"),
            "changed": dates.get("last changed"),
            "status": data.get("status"),
            "name_servers": sorted(
                n["ldhName"].lower() for n in data.get("nameservers", []) if "ldhName" in n
            ),
        }
    )


async def ask_whois(domain: str, ending: str) -> dict:
    referral = re.search(r"^whois:\s+(\S+)", await whois_text("whois.iana.org", ending), re.M)
    if not referral:
        raise ValueError("no WHOIS server for this ending")
    text = await whois_text(referral[1], domain)

    def find(*labels: str) -> list[str]:
        pattern = rf"^\s*(?:{'|'.join(labels)}):[ \t]*(\S.*?)\s*$"
        return re.findall(pattern, text, re.M | re.I)

    def first(*labels: str) -> str | None:
        return next(iter(find(*labels)), None)

    return without_empty(
        {
            "registrar": first("Registrar", "Registrar Name", "Sponsoring Registrar Organization"),
            "registered": first("Creation Date", "Created On", "created"),
            "expires": first("Registry Expiry Date", "Expiration Date", "expires"),
            "changed": first("Updated Date", "Last Updated On"),
            "name_servers": sorted({n.lower() for n in find("Name Server", "nserver")}),
        }
    )


async def whois_text(server: str, question: str) -> str:
    async with asyncio.timeout(checks.CONNECT_TIMEOUT):
        reader, writer = await asyncio.open_connection(server, 43)
        try:
            writer.write(f"{question}\r\n".encode())
            text = b""
            while len(text) < 100_000 and (chunk := await reader.read(65536)):
                text += chunk
            return text.decode(errors="replace")
        finally:
            writer.close()


def without_empty(details: dict) -> dict:
    return {key: value for key, value in details.items() if value}


# Each tool, and the options a visitor may choose from.
TOOLS = {
    "dns": (dns_lookup, DNS_TYPES),
    "ping": (ping, ()),
    "traceroute": (traceroute, ()),
    "port": (port_check, tuple(PORTS)),
    "headers": (http_headers, ()),
    "whois": (whois, ()),
}
