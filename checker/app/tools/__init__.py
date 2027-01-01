"""The single tools, next to the full check.

Every tool is a function f(target, option) that returns a CheckResult, and it
follows the same rules as the checks. Every tool that connects to a visitor's
target uses resolve_public_ip, so none can reach a private address.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.checks import CheckResult
from app.tools import addresses, history, mail, names, network, registry, website


@dataclass(frozen=True)
class Tool:
    run: Callable[[str, str], Awaitable[CheckResult]]
    takes: str = "domain"  # or host (a domain or an IP address), subnet, or nothing
    options: tuple[str, ...] = ()  # the only ones allowed. The port check takes any port instead.


TOOLS = {
    "redirects": Tool(website.redirects),
    "ssl": Tool(website.ssl_details),
    "headers": Tool(website.http_headers),
    "security": Tool(website.security_headers),
    "http": Tool(website.http_versions),
    "dns": Tool(names.dns_lookup, options=names.DNS_TYPES),
    "propagation": Tool(names.propagation, options=names.PROPAGATION_TYPES),
    "history": Tool(history.ip_history),
    "whois": Tool(registry.whois),
    "caa": Tool(names.caa),
    "email": Tool(mail.email_health),
    "blocklist": Tool(mail.blocklists, takes="host"),
    "ping": Tool(network.ping, takes="host"),
    "traceroute": Tool(network.traceroute, takes="host"),
    "port": Tool(network.port_check, takes="host"),
    "owner": Tool(addresses.ip_owner, takes="host"),
    "myip": Tool(addresses.my_ip, takes="nothing"),
    "subnet": Tool(addresses.subnet, takes="subnet"),
}
