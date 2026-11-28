"""Checks on an 8-K results read: every count verbatim in the 8-K, every quote found.

The 8-K and the model's output are untrusted. A count the 8-K doesn't print
(an invented number, or one read from the wrong column) sends the 8-K to
review, and nothing from it is written (spec §6.5, update 2026-11-28).
"""

import re
from typing import Any, cast

from openboardroom.extract.checks import date_in_quote, iso_date, quote_problem
from openboardroom.extract.spec import validate_results

# A run of digits, possibly grouped by commas ("9,077,916,399").
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+|\d+")


def numbers_in(text: str) -> set[int]:
    """Every whole number the text prints, with digit-group commas removed.

    Args:
        text: Plain text of the 8-K.

    Returns:
        The numbers, as integers.
    """
    return {int(match.replace(",", "")) for match in _NUMBER.findall(text)}


def _count_problems(label: str, counts: dict[str, Any], printed: set[int]) -> list[str]:
    return [
        f"{label}: {field} {value} is not in the 8-K"
        for field, value in counts.items()
        if value is not None and value not in printed
    ]


def _outcome_problem(label: str, entry: dict[str, Any], text: str) -> str | None:
    if entry["stated_outcome"] is None:
        return None
    if not entry["outcome_quote"].strip():
        return f"{label}: outcome_quote is required"
    problem = quote_problem("outcome_quote", entry["outcome_quote"], text)
    return f"{label}: {problem}" if problem else None


def problems(output: object, text: str) -> list[str]:
    """Everything that stops an 8-K results read from being trusted.

    Args:
        output: Parsed JSON from the model.
        text: Plain text of the 8-K.

    Returns:
        Schema errors; or a date quote that fails or doesn't state the date; or,
        per item and nominee, a count the 8-K doesn't print or an outcome quote
        that fails. Empty when the read may be used.
    """
    errors = validate_results(output)
    if errors:
        return errors
    read = cast(dict[str, Any], output)
    found: list[str] = []
    date_problem = quote_problem("date_quote", read["date_quote"], text)
    day = iso_date(read["meeting_date"])
    if date_problem:
        found.append(date_problem)
    elif day is None or not date_in_quote(day, read["date_quote"]):
        found.append(f"date_quote doesn't state {read['meeting_date']}")
    printed = numbers_in(text)
    for item in read["items"]:
        label = f"item {item['number']}{item['part']}"
        found += _count_problems(label, item["counts"], printed)
        problem = _outcome_problem(label, item, text)
        if problem:
            found.append(problem)
        for nominee in item["nominees"]:
            nominee_label = f"{label}, {nominee['name']}"
            found += _count_problems(nominee_label, nominee["counts"], printed)
            problem = _outcome_problem(nominee_label, nominee, text)
            if problem:
                found.append(problem)
    return found
