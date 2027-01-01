"""Tools about IP addresses: whose it is, the visitor's own, and subnets."""

import asyncio
import ipaddress

import dns.reversename

from app import checks
from app.checks import CheckResult
from app.tools.mail import plain
from app.tools.names import name_or_none
from app.tools.result import without_empty

REGISTRIES = {
    "arin": "ARIN (North America)",
    "ripencc": "RIPE NCC (Europe, Middle East)",
    "apnic": "APNIC (Asia, Pacific)",
    "lacnic": "LACNIC (Latin America)",
    "afrinic": "AFRINIC (Africa)",
}


async def ip_owner(target: str, _option: str) -> CheckResult:
    ip = await checks.resolve_public_ip(target)
    details = await describe(ip)
    if "network" not in details:
        return CheckResult("info", f"No network on the internet announces {ip}.", details=details)
    return CheckResult("ok", f"{ip} belongs to {details['owner'].rstrip('.')}.", details=details)


async def my_ip(visitor: str, _option: str) -> CheckResult:
    """The address comes from the request itself, not from anything the visitor types."""
    if not visitor or not checks.is_public(visitor):
        return CheckResult("ok", "You reach this page over a private network.", details={"address": visitor or "unknown"})
    version = ipaddress.ip_address(visitor).version
    return CheckResult("ok", f"Your address is {visitor}, over IPv{version}.", details=await describe(visitor))


async def describe(ip: str) -> dict:
    network, name = await asyncio.gather(network_of(ip), name_or_none(ip))
    return without_empty({"address": ip, "name": name} | network)


async def network_of(ip: str) -> dict:
    """Ask Team Cymru, who publish the internet's routing table through DNS."""
    question = dns.reversename.from_address(ip).to_text(omit_final_dot=True)
    question = question.replace("in-addr.arpa", "origin.asn.cymru.com").replace("ip6.arpa", "origin6.asn.cymru.com")
    routes = await checks.lookup(question, "TXT", must_exist=False)
    if not routes:
        return {}
    # Such as: 13335 | 1.1.1.0/24 | AU | apnic | 2011-08-11. The smallest network is the closest match.
    fields = [[field.strip() for field in plain(route).split("|")] for route in routes]
    number, network, country, registry, *_ = max(fields, key=lambda f: int(f[1].split("/")[1]))
    number = number.split()[0]  # sometimes several networks announce the same addresses
    return {
        "owner": await owner_name(number),
        "network": f"{network} (AS{number})",
        "country": country,
        "registry": REGISTRIES.get(registry, registry),
    }


async def owner_name(number: str) -> str:
    """Such as: 13335 | US | arin | 2010-07-14 | CLOUDFLARENET - Cloudflare, Inc., US"""
    records = await checks.lookup(f"AS{number}.asn.cymru.com", "TXT", must_exist=False)
    if not records:
        return f"AS{number}"
    name = plain(records[0]).split("|")[-1].strip()
    return name.rsplit(", ", 1)[0]  # the country at the end is shown on its own


# --- Subnets ---


def parse_subnet(raw: str) -> str | None:
    """Accept 192.168.1.10/24 and 192.168.1.10 255.255.255.0. Return None for anything else."""
    text = "/".join(raw.replace("/", " ").split())
    if "/" not in text:
        return None
    try:
        return str(ipaddress.ip_interface(text))
    except ValueError:
        return None


async def subnet(typed: str, _option: str) -> CheckResult:
    """Pure arithmetic. Nothing is sent anywhere, so private networks are fine here."""
    network = ipaddress.ip_interface(typed).network
    first, last = network[0], network[-1]
    details = {"network": str(network)}
    if network.version == 4:
        details |= {"netmask": str(network.netmask), "wildcard": str(network.hostmask)}
        if network.prefixlen < 31:  # a /31 joins two routers, and a /32 is one address
            details["broadcast"] = str(last)
            first, last = first + 1, last - 1
    usable = int(last) - int(first) + 1
    details |= {
        "first_host": str(first),
        "last_host": str(last),
        "usable_hosts": f"{usable:,}",
        "all_addresses": f"{network.num_addresses:,}",
        "kind": "Public" if network.is_global else "Private or reserved",
    }
    return CheckResult("ok", f"{network} has room for {usable:,} {'device' if usable == 1 else 'devices'}.", details=details)
