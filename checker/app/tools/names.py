"""Tools about DNS: lookup, reverse lookup, propagation and CAA."""

import asyncio

import dns.asyncresolver
import dns.exception
import dns.resolver
import dns.reversename

from app import checks
from app.checks import CheckResult, TargetProblem
from app.tools.result import finding, plural, without_empty

DNS_TYPES = ("A", "AAAA", "CNAME", "MX", "NS", "TXT", "SOA", "CAA", "PTR")
PROPAGATION_TYPES = ("A", "AAAA", "CNAME", "MX", "NS", "TXT")
PUBLIC_RESOLVERS = {
    "Google": "8.8.8.8",
    "Cloudflare": "1.1.1.1",
    "Quad9": "9.9.9.9",
    "OpenDNS": "208.67.222.222",
    "AdGuard": "94.140.14.140",
    "Yandex": "77.88.8.8",
}


async def dns_lookup(target: str, record_type: str) -> CheckResult:
    if record_type == "PTR":
        return await reverse_lookup(target)
    records = await checks.lookup(target, record_type)
    if not records:
        return CheckResult("info", f"The domain has no {record_type} records.")
    return CheckResult(
        "ok", f"Found {plural(len(records), record_type + ' record')}.", details={record_type: records}
    )


async def reverse_lookup(target: str) -> CheckResult:
    """Find the name of an IP address. For a domain, use the domain's address."""
    ip = await checks.resolve_public_ip(target)
    names = await names_of(ip)
    if not names:
        return CheckResult("info", f"{ip} has no PTR record.", details={"address": ip})
    return CheckResult("ok", f"{ip} points to {names[0].rstrip('.')}.", details={"address": ip, "PTR": names})


async def names_of(ip: str) -> list[str]:
    question = dns.reversename.from_address(ip).to_text(omit_final_dot=True)
    return await checks.lookup(question, "PTR", must_exist=False)


async def name_or_none(ip: str) -> str | None:
    """For tools where the name is only an extra."""
    try:
        names = await names_of(ip)
    except (TargetProblem, dns.exception.DNSException):
        return None
    return names[0].rstrip(".") if names else None


# --- Propagation ---


async def propagation(domain: str, record_type: str) -> CheckResult:
    """Ask well-known resolvers the same question, and compare with the domain's own server."""
    own, *public = await asyncio.gather(
        ask_own_server(domain, record_type),
        *(ask(server, domain, record_type) for server in PUBLIC_RESOLVERS.values()),
    )
    answers = dict(zip(PUBLIC_RESOLVERS, public))
    known = [answer for answer in public if answer is not None]
    if not known:
        return CheckResult("error", "No public resolver answered us.")
    # Without the domain's own answer, compare with what most resolvers say.
    expected = own if own is not None else max(known, key=known.count)
    own_name = "The domain's own server"
    findings = [
        finding(own_name, *describe_answer(own, expected)) if own is not None
        else finding(own_name, "info", "Not compared. It didn't answer, or this name is an alias of another domain.")
    ]
    findings += [finding(name, *describe_answer(a, expected)) for name, a in answers.items()]
    # Show a long answer once, not seven times.
    for repeated in [f for f in findings if f["outcome"] == "ok"][1:]:
        repeated["text"] = "The same answer."

    same = known.count(expected)
    verb = "agree" if own is None else "match the domain's own server"
    if same == len(known):
        outcome, message = "ok", f"All {plural(same, 'resolver')} that answered give the same answer."
    else:
        outcome, message = "info", (
            f"{same} of {plural(len(known), 'resolver')} {verb}. Old answers stay "
            "for a while after a change. Large sites also give each region its own address."
        )
    return CheckResult(outcome, message, details={"findings": findings})


def describe_answer(answer: list[str] | None, expected: list[str]) -> tuple[str, str]:
    if answer is None:
        return "error", "No answer."
    text = "\n".join(answer) or "No records."
    return ("ok", text) if answer == expected else ("info", f"Different:\n{text}")


async def ask(server: str, domain: str, record_type: str) -> list[str] | None:
    """Ask one DNS server directly. None means that it gave no usable answer."""
    resolver = dns.asyncresolver.Resolver(configure=False)
    resolver.nameservers = [server]
    resolver.timeout = 1.0
    try:
        answer = await resolver.resolve(domain + ".", record_type, lifetime=checks.DNS_TIMEOUT)
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
        return []
    except (dns.exception.DNSException, OSError):
        return None
    return sorted(record.to_text() for record in answer)


async def ask_own_server(domain: str, record_type: str) -> list[str] | None:
    """Ask a server that holds the original records, so its answer is never an old copy."""
    try:
        if record_type != "CNAME" and await checks.lookup(domain, "CNAME", must_exist=False):
            return None  # the name is an alias, and another domain's server holds the answer
        for zone in with_parents(domain):
            servers = await checks.lookup(zone, "NS", must_exist=False)
            if servers:
                ip = await checks.resolve_public_ip(servers[0].rstrip("."))
                return await ask(ip, domain, record_type)
    except (TargetProblem, checks.OurDnsFailed, dns.exception.DNSException):
        pass
    return None


def with_parents(domain: str) -> list[str]:
    """www.example.com, example.com, com"""
    labels = domain.split(".")
    return [".".join(labels[start:]) for start in range(len(labels))]


# --- CAA ---


async def caa(domain: str, _option: str) -> CheckResult:
    """Find who may issue certificates. The closest name with CAA records decides."""
    await checks.lookup(domain, "A")  # says so if the domain doesn't exist
    for name in with_parents(domain):
        records = await checks.lookup(name, "CAA", must_exist=False)
        if records:
            return explain_caa(name, records)
    return CheckResult("info", "No CAA records, so any certificate authority may issue a certificate.")


def explain_caa(name: str, records: list[str]) -> CheckResult:
    allowed = {"issue": [], "issuewild": [], "iodef": []}
    for record in records:  # such as: 0 issue "letsencrypt.org; validationmethods=dns-01"
        _, tag, value = record.split(" ", 2)
        if tag in allowed:
            allowed[tag].append(value.strip('"').split(";")[0].strip())
    issuers = sorted({issuer for issuer in allowed["issue"] if issuer})
    if issuers:
        message = "Only " + " and ".join(issuers) + " may issue certificates."
    elif allowed["issue"]:
        message = "Nobody may issue certificates for this domain."
    else:
        message = "The CAA records don't limit who may issue ordinary certificates."
    # Without a rule of their own, wildcards such as *.example.com follow the ordinary rule.
    wildcards = sorted({i for i in allowed["issuewild"] if i}) or ["Nobody"] if allowed["issuewild"] else issuers
    details = {
        "set_on": name,
        "may_issue": issuers,
        "may_issue_wildcards": wildcards,
        "report_to": allowed["iodef"],
    }
    return CheckResult("ok", message, details=without_empty(details))
