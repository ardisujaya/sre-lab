"""IP history: which addresses a domain used before, and when.

DNS only knows the present. The past comes from passive DNS: sensors on other
people's networks that write down the DNS answers they see. We use the public
data of mnemonic, a security company. It is free and needs no key.
"""

import asyncio
import time
from datetime import datetime, timezone

import dns.exception
import httpx

from app import checks
from app.checks import CheckResult, TargetProblem
from app.tools.addresses import network_of
from app.tools.result import finding, plural

SOURCE = "https://api.mnemonic.no/pdns/v3/"
SOURCE_TIMEOUT = 10.0  # seconds. It searches years of data, so give it longer than a website.
MAX_RECORDS = 1000  # the most that the source gives without an account
MAX_SHOWN = 25  # large sites have used hundreds of addresses
KEEP = 86400  # seconds. The past hardly changes, and we may only ask 1000 times a day.
KEEP_DOMAINS = 500
FEW = 10  # sightings. Some networks give false DNS answers, and the sensors write those down too.
NOTE = "The history comes from mnemonic's passive DNS, which sees only part of the internet, so some addresses and dates can be missing."


# When each address was last seen and first seen, in milliseconds, and how many times.
Periods = dict[str, tuple[int, int, int]]


class LimitReached(Exception):
    """The source won't answer us again until later."""


class History:
    """Asks the source, and remembers the answers for a day."""

    def __init__(self) -> None:
        self.answers: dict[str, tuple[float, Periods, bool]] = {}  # the oldest answer comes first
        self.closed_until = float("-inf")

    async def periods(self, domain: str) -> tuple[Periods, bool]:
        """Return the addresses, and whether that is the complete list."""
        now = time.monotonic()
        asked_at, periods, complete = self.answers.get(domain, (float("-inf"), {}, True))
        if now - asked_at < KEEP:
            return periods, complete
        if now < self.closed_until:
            raise LimitReached
        records = await self.ask(domain)
        periods, complete = merge(records), len(records) < MAX_RECORDS
        self.answers.pop(domain, None)
        self.answers[domain] = (now, periods, complete)
        if len(self.answers) > KEEP_DOMAINS:
            del self.answers[next(iter(self.answers))]
        return periods, complete

    async def ask(self, domain: str) -> list[dict]:
        async with httpx.AsyncClient(timeout=SOURCE_TIMEOUT, trust_env=False) as client:
            response = await client.get(
                SOURCE + domain, params={"rrType": ["a", "aaaa"], "limit": MAX_RECORDS}
            )
        if response.status_code == 402:  # over the limit. The answer says how long to wait.
            wait = response.json()["metaData"]["millisUntilResourcesAvailable"] / 1000
            self.closed_until = time.monotonic() + wait
            raise LimitReached
        response.raise_for_status()
        return response.json()["data"]


history = History()


async def ip_history(domain: str, _option: str) -> CheckResult:
    try:
        (periods, complete), current = await asyncio.gather(history.periods(domain), addresses_now(domain))
    except LimitReached:
        return CheckResult("error", "The history service has had enough questions from us. Try again later.")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):  # no answer, or not in the form we expect
        return CheckResult("error", "The history service did not answer. Try again later.")

    if not periods and not current:
        return CheckResult("info", f"No addresses are known for this domain. {NOTE}")
    # Addresses in use now come first, then the ones seen last.
    unseen = [ip for ip in current or [] if ip not in periods]
    order = unseen + sorted(periods, key=lambda ip: (ip in (current or []), periods[ip]), reverse=True)
    shown = order[:MAX_SHOWN]
    owners = await asyncio.gather(*(owner_of(ip) for ip in shown))
    findings = [describe(ip, periods.get(ip), ip in (current or []), owner) for ip, owner in zip(shown, owners)]

    amount = "1 address" if len(order) == 1 else f"{len(order)} addresses"
    if not complete:
        amount = f"At least {amount}"
    message = f"{amount} known for this domain. {NOTE}"
    if len(order) > MAX_SHOWN:
        message += f" This list shows {MAX_SHOWN}."
    if current is None:
        message += " We couldn't look up which address it uses now."
    return CheckResult("ok", message, details={"findings": findings})


async def addresses_now(domain: str) -> list[str] | None:
    """Ask DNS. A domain that no longer works still has a past, so a fault only gives None."""
    try:
        found = await asyncio.gather(
            *(checks.lookup(domain, record_type, must_exist=False) for record_type in ("A", "AAAA"))
        )
    except (TargetProblem, checks.OurDnsFailed, dns.exception.DNSException):
        return None
    return [checks.parse_address(ip) for ip in found[0] + found[1]]


def merge(records: list[dict]) -> Periods:
    """Give each address one period, from the first time it was seen to the last."""
    periods = {}
    for record in records:
        ip = checks.parse_address(record["answer"])
        if not ip or not checks.is_public(ip):
            continue
        last, first, times = record["lastSeenTimestamp"], record["firstSeenTimestamp"], record["times"]
        if ip in periods:
            known = periods[ip]
            last, first, times = max(last, known[0]), min(first, known[1]), times + known[2]
        periods[ip] = (last, first, times)
    return periods


def describe(ip: str, period: tuple[int, int, int] | None, in_use: bool, owner: str | None) -> dict:
    if not period:
        text = "In use now. Not in the history yet."
    else:
        last, first = day(period[0]), day(period[1])
        seen = f"Seen on {last}" if first == last else f"Seen from {first} to {last}"
        text = f"In use now. {seen}." if in_use else f"{seen}."
        if not in_use and period[2] < FEW:
            text += f" Only {plural(period[2], 'sighting')}, so it may be a false answer."
    return finding(ip, "ok" if in_use else "info", f"{text}\n{owner}" if owner else text)


def day(milliseconds: int) -> str:
    moment = datetime.fromtimestamp(milliseconds / 1000, timezone.utc)
    return f"{moment.day} {moment:%B %Y}"


async def owner_of(ip: str) -> str | None:
    """Whose address it is today. It may have belonged to someone else back then."""
    try:
        return (await network_of(ip)).get("owner")
    except (TargetProblem, checks.OurDnsFailed, dns.exception.DNSException):
        return None  # only an extra
