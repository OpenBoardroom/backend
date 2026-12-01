"""Checks on a voting-procedures read: every quote found, every item once (BR-45).

The proxy and the model's output are untrusted. Any problem sends the read to
review and nothing from it is written.
"""

import re
from collections.abc import Sequence
from typing import Any, cast

from openboardroom.extract.checks import date_in_quote, iso_date, quote_problem
from openboardroom.extract.spec import validate_procedures

PARTS = ("abstentions", "broker_non_votes", "withheld")
# A Rule 14a-8 deadline is about inclusion in the proxy materials.
_RULE_14A8 = re.compile(r"(?i)14a-8|proxy\s+statement|proxy\s+materials")
_OTHER_DEADLINE = re.compile(r"(?i)14a-19|advance\s+notice")
# A broker non-vote can't occur only where brokers may vote: the quote must say
# so, or say that no broker non-votes are expected (batch run, 2026-11-30).
_BROKERS_MAY_VOTE = re.compile(
    r"(?i)routine|discretion|may\s+vote|permitted\s+to\s+vote|authority\s+to\s+vote"
    r"|able\s+to\s+vote"
    # "Entitled to vote" only with a broker as its subject, not "shares … entitled to vote".
    r"|\bbrokers?\b[^.]{0,60}?\bentitled\s+to\s+vote"
)
# Wording that says brokers can't vote (final review): it never earns not_applicable.
_BROKERS_CANNOT = re.compile(
    r"(?i)\bnot\s+(be\s+)?(permitted|authorized|able|entitled)\s+to\s+vote"
    r"|\bdo(es)?\s+not\s+have\s+(discretionary\s+)?(authority|discretion)"
    r"|\black(s|ing)?\s+(the\s+)?(discretionary\s+)?(authority|discretion)"
    r"|\b(without|no)\s+(discretionary\s+)?(authority|discretion)"
)
_TITLE_WORD = re.compile(r"[a-z]{6,}")
_COMMON_WORDS = frozenset({"proposal", "approve", "approval", "shareholder", "stockholder",
                           "advisory", "company", "regarding", "report"})  # fmt: skip
_NO_BROKER_NON_VOTES = re.compile(
    r"(?i)\bno\s+broker\s+non[-\u2010\u2011]?votes"
    r"|not\s+expect(ed)?\s+(to\s+be\s+any\s+)?broker\s+non[-\u2010\u2011]?votes"
    r"|broker\s+non[-\u2010\u2011]?votes\s+(are|is)\s+not\s+expected"
)


def withheld_applies(item: dict[str, object]) -> bool:
    """Whether withheld votes are part of Item 21(b) for an item: plurality director elections.

    The same rule as ``quality.checks``; an answer for an item where it doesn't
    apply is neither checked nor stored.
    """
    return item.get("vote_base") == "plurality" and item.get("category") == "director_election"


# A rebuilt table row (``procedures.tables``) whose last cell, the broker
# non-vote column, reads "not applicable" (Capital One, Goldman Sachs 2026).
_ROW_NOT_APPLICABLE = re.compile(r"(?i)\s\|\s*(not\s+applicable|n/a)\.?\s*$")


def _flat(value: str) -> str:
    return " ".join(value.split())


def _names_item(row: str, item: dict[str, object]) -> bool:
    """Whether a table row is the item's own: its number first, or a distinctive title word."""
    if re.match(rf"\s*{re.escape(str(item['number']))}\b", row):
        return True
    words = set(_TITLE_WORD.findall(str(item.get("title") or "").lower())) - _COMMON_WORDS
    return any(word in row.lower() for word in words)


def _says_no_broker_non_votes(quote: str, item: dict[str, object], rows: Sequence[str]) -> bool:
    if _NO_BROKER_NON_VOTES.search(quote):
        return True
    # A rebuilt table row ending in "not applicable" counts only as exactly one
    # row, and only the item's own (final review: not a span across rows, not
    # another item's row).
    if _ROW_NOT_APPLICABLE.search(quote):
        flat = _flat(quote)
        return any(_flat(row) == flat for row in rows) and _names_item(quote, item)
    return bool(_BROKERS_MAY_VOTE.search(quote)) and not _BROKERS_CANNOT.search(quote)


def _key(entry: dict[str, Any]) -> str:
    return f"{entry['number']}{entry['part']}"


def _item_problems(
    read: dict[str, Any], text: str, items: list[dict[str, object]], rows: Sequence[str]
) -> list[str]:
    by_key = {f"{item['number']}{item.get('part', '')}": item for item in items}
    sent = list(by_key)
    found: list[str] = []
    seen: set[str] = set()
    for entry in read["items"]:
        key = _key(entry)
        if key not in sent:
            found.append(f"item {key} isn't one we sent")
            continue
        if key in seen:
            found.append(f"item {key} appears twice")
            continue
        seen.add(key)
        for part in PARTS:
            treatment = entry[part]
            if treatment is None or treatment["effect"] == "not_stated":
                continue
            if part == "withheld" and not withheld_applies(by_key[key]):
                continue
            if quote_problem(f"{part} quote", treatment["quote"], text):
                found.append(f"item {key}: {part} quote not found")
            elif (
                part == "broker_non_votes"
                and treatment["effect"] == "not_applicable"
                and not _says_no_broker_non_votes(treatment["quote"], by_key[key], rows)
            ):
                found.append(
                    f"item {key}: broker_non_votes not_applicable quote "
                    "doesn't say brokers may vote"
                )
    found += [f"item {key} is missing" for key in sent if key not in seen]
    return found


def _deadline_problems(read: dict[str, Any], text: str) -> list[str]:
    deadline = read["proposal_deadline"]
    if deadline is None:
        return []
    quote = deadline["quote"]
    if quote_problem("proposal_deadline quote", quote, text):
        return ["proposal_deadline quote not found"]
    found: list[str] = []
    day = iso_date(deadline["date"])
    if day is None or not date_in_quote(day, quote):
        found.append(f"proposal_deadline quote doesn't state {deadline['date']}")
    if not _RULE_14A8.search(quote) or _OTHER_DEADLINE.search(quote):
        found.append("proposal_deadline quote is not the Rule 14a-8 deadline")
    return found


def deadline_only(found: list[str]) -> bool:
    """Whether every problem is with the proposal deadline, so the items can still be stored."""
    return bool(found) and all(problem.startswith("proposal_deadline") for problem in found)


def problems(
    output: object, text: str, items: list[dict[str, object]], rows: Sequence[str] = ()
) -> list[str]:
    """Everything that stops a voting-procedures read from being stored.

    Args:
        output: Parsed JSON from the model.
        text: The proxy's plain text.
        items: The items sent, each with ``number`` as stored (part included).
        rows: The rebuilt vote-table rows sent (``procedures.tables``).

    Returns:
        Schema errors; or per item, a quote not found, a missing, repeated or
        unknown item; and a deadline quote that fails, doesn't state its date,
        or isn't the Rule 14a-8 deadline. Empty when the read may be stored.
    """
    errors = validate_procedures(output)
    if errors:
        return errors
    read = cast(dict[str, Any], output)
    return _item_problems(read, text, items, rows) + _deadline_problems(read, text)
