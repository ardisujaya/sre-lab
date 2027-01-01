"""Tools that send packets to one address: ping, traceroute and the port check."""

import asyncio
import ipaddress
import time

from app import checks, icmp
from app.checks import CheckResult, TargetProblem

# The names of common ports, to explain the result. A visitor may type any port.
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


async def ipv4_of(domain: str) -> str:
    ip = await checks.resolve_public_ip(domain)
    if ":" in ip:
        raise TargetProblem("This tool needs an IPv4 address, and this one is IPv6.")
    return ip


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
    outcome = "ok" if len(times) == PINGS else "info"
    return CheckResult(outcome, f"{len(times)} of {PINGS} pings were answered.", details=details)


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
            "problem", f"{name} did not answer. A firewall probably blocks it.", details=details
        )
    except ConnectionRefusedError:
        return CheckResult("problem", f"{name} is closed.", details=details)
    writer.transport.abort()
    details["response_ms"] = round((time.perf_counter() - started) * 1000)
    return CheckResult("ok", f"{name} is open.", details=details)
