"""WHOIS: who a domain is registered with, and whether its DNS is signed."""

import asyncio
import re
import time

import dns.asyncresolver
import dns.exception
import dns.flags
import dns.resolver
import httpx
from publicsuffixlist import PublicSuffixList

from app import checks
from app.checks import CheckResult, TargetProblem
from app.tools.result import without_empty

RDAP_DIRECTORY = "https://data.iana.org/rdap/dns.json"
DAY = 86400

suffixes = PublicSuffixList()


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
