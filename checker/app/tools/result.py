"""The shapes that several tools use to report details."""


def finding(name: str, outcome: str, text: str) -> dict:
    """One line of a report, such as "SPF: missing".

    The outcome is ok, problem, error (we couldn't find out) or info (neither good nor bad).
    """
    return {"name": name, "outcome": outcome, "text": text}


def count(findings: list[dict], outcome: str) -> int:
    return sum(f["outcome"] == outcome for f in findings)


def plural(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def without_empty(details: dict) -> dict:
    return {key: value for key, value in details.items() if value}
