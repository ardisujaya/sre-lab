"""Tools about email: the DNS records that protect it, and the blocklists."""

import asyncio
import ipaddress
import re

import dns.exception

from app import checks
from app.checks import CheckResult, TargetProblem
from app.tools.names import name_or_none
from app.tools.network import ipv4_of
from app.tools.registry import suffixes
from app.tools.result import count, finding, plural

# A DKIM key has a name that only the sender knows. These are the usual ones.
SELECTORS = (
    "default", "dkim", "mail", "google", "selector1", "selector2", "k1", "k2", "k3",
    "s1", "s2", "fm1", "fm2", "protonmail", "zoho", "resend", "cf2024-1", "mandrill",
)
BLOCKLISTS = {
    "Spamhaus": "zen.spamhaus.org",
    "SpamCop": "bl.spamcop.net",
    "PSBL": "psbl.surriel.com",
    "DroneBL": "dnsbl.dronebl.org",
    "Mailspike": "bl.mailspike.net",
}
# Every list must include this address, so that people can test the list (RFC 5782).
ALWAYS_LISTED = "127.0.0.2"
# Spamhaus: addresses that shouldn't send email directly, such as home connections.
POLICY_CODES = {"127.0.0.10", "127.0.0.11"}


def plain(record: str) -> str:
    """DNS cuts long texts into quoted pieces: "v=spf1 inc" "lude:..." Join them again."""
    return "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', record))


# --- Email health ---


async def email_health(domain: str, _option: str) -> CheckResult:
    servers = await checks.lookup(domain, "MX")  # says so if the domain doesn't exist
    texts, dmarc, dkim = await asyncio.gather(
        checks.lookup(domain, "TXT"), find_dmarc(domain), find_dkim(domain)
    )
    findings = [judge_mx(servers), judge_spf([plain(t) for t in texts]), judge_dkim(dkim), judge_dmarc(dmarc)]
    problems = count(findings, "problem")
    message = f"{plural(problems, 'thing')} to fix." if problems else "The records look healthy."
    return CheckResult("problem" if problems else "ok", message, details={"findings": findings})


def judge_mx(records: list[str]) -> dict:
    name = "Mail servers (MX)"
    if records == ["0 ."]:
        return finding(name, "ok", "The domain says it receives no email.")
    if not records:
        return finding(name, "problem", "None, so email to this domain probably won't arrive.")
    by_priority = sorted(records, key=lambda record: int(record.split()[0]))
    return finding(name, "ok", "\n".join(record.split()[1].rstrip(".") for record in by_priority))


def judge_spf(texts: list[str]) -> dict:
    name = "Allowed senders (SPF)"
    found = [t for t in texts if re.match(r"v=spf1( |$)", t, re.I)]
    if not found:
        return finding(name, "problem", "Missing. Anyone can send email that seems to come from here.")
    if len(found) > 1:
        return finding(name, "problem", "More than one record, so receivers ignore them all.\n" + "\n".join(found))
    record = found[0]
    rule = re.search(r"\s([-~?+]?)all\b", record, re.I)
    if rule and rule[1] in ("", "+"):
        return finding(name, "problem", f"It allows every server in the world to send.\n{record}")
    if rule and rule[1] == "?" or not rule and "redirect=" not in record.lower():
        return finding(name, "problem", f"It doesn't say what to do with other senders.\n{record}")
    return finding(name, "ok", record)


async def find_dkim(domain: str) -> list[str]:
    async def has_key(selector: str) -> bool:
        try:
            records = await checks.lookup(f"{selector}._domainkey.{domain}", "TXT", must_exist=False)
        except (TargetProblem, dns.exception.DNSException):
            return False
        return any(re.search(r"\bp=\s*[A-Za-z0-9+/]", plain(record)) for record in records)

    found = await asyncio.gather(*(has_key(selector) for selector in SELECTORS))
    return [selector for selector, yes in zip(SELECTORS, found) if yes]


def judge_dkim(selectors: list[str]) -> dict:
    name = "Signature key (DKIM)"
    if selectors:
        return finding(name, "ok", "Found under the name " + ", ".join(selectors) + ".")
    return finding(name, "info", "Not found under the usual names. It may exist under a name we can't guess.")


async def find_dmarc(domain: str) -> str | None:
    """A subdomain without its own rule uses the rule of the registered domain."""
    for name in dict.fromkeys([domain, suffixes.privatesuffix(domain) or domain]):
        for record in await checks.lookup(f"_dmarc.{name}", "TXT", must_exist=False):
            if plain(record).lower().startswith("v=dmarc1"):
                return plain(record)
    return None


def judge_dmarc(record: str | None) -> dict:
    name = "Rule for fakes (DMARC)"
    if not record:
        return finding(name, "problem", "Missing. Receivers don't know what to do with fake email.")
    policy = re.search(r";\s*p\s*=\s*(\w+)", record, re.I)
    says = {"reject": "Fake email is refused.", "quarantine": "Fake email goes to spam."}
    action = says.get(policy[1].lower()) if policy else None
    if not action:
        return finding(name, "problem", f"It only watches. Fake email is still delivered.\n{record}")
    return finding(name, "ok", f"{action}\n{record}")


# --- Blocklists ---


async def blocklists(target: str, _option: str) -> CheckResult:
    """Look up an address in lists of known spam senders. For a domain, use its mail server."""
    host = target
    if not checks.parse_address(target):
        servers = await checks.lookup(target, "MX")
        if servers and servers != ["0 ."]:
            host = min(servers, key=lambda record: int(record.split()[0])).split()[1].rstrip(".")
    ip = await ipv4_of(host)
    server, *findings = await asyncio.gather(
        name_or_none(ip), *(ask_list(name, zone, ip) for name, zone in BLOCKLISTS.items())
    )
    listed, unknown = count(findings, "problem"), count(findings, "error")
    answered = len(findings) - unknown
    if not answered:
        return CheckResult("error", "None of the blocklists answered us.", details={"address": ip, "findings": findings})
    if listed:
        message = f"{ip} is on {listed} of the {plural(answered, 'list')} that answered."
    else:
        message = f"{ip} is not listed. {answered} of {len(findings)} blocklists answered."
    details = {"address": ip, "server": server or host, "findings": findings}
    return CheckResult("problem" if listed else "ok", message, details=details)


async def ask_list(name: str, zone: str, ip: str) -> dict:
    """Blocklists work over DNS: 1.2.3.4 is listed if 4.3.2.1.<list> has an address.

    A list that ignores us looks the same as "not listed". So we also ask about
    an address that is always listed, and only believe a list that knows it.
    """
    try:
        codes, test = await asyncio.gather(listing(zone, ip), listing(zone, ALWAYS_LISTED))
    except (TargetProblem, checks.OurDnsFailed, dns.exception.DNSException):
        return finding(name, "error", "No answer.")
    if not test or any(is_refusal(code) for code in codes + test):
        return finding(name, "error", "This list doesn't answer our DNS server, so we can't tell.")
    if not codes:
        return finding(name, "ok", "Not listed.")
    if set(codes) <= POLICY_CODES:
        return finding(name, "info", "Listed as an address that shouldn't send email directly. Normal for home connections.")
    return finding(name, "problem", "Listed.")


async def listing(zone: str, ip: str) -> list[str]:
    reversed_ip = ".".join(reversed(ip.split(".")))
    return await checks.lookup(f"{reversed_ip}.{zone}", "A", must_exist=False)


def is_refusal(code: str) -> bool:
    """Real answers start with 127. Lists use 127.255.255.x to say "we don't serve you"."""
    ip = ipaddress.ip_address(code)
    return not ip.is_loopback or ip in ipaddress.ip_network("127.255.255.0/24")
