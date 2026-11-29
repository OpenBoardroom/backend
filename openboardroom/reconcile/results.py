"""Checks on an 8-K results read: every count verbatim in the 8-K, every quote found.

The 8-K and the model's output are untrusted. A count the 8-K doesn't print
(an invented number, or one read from the wrong column) sends the 8-K to
review, and nothing from it is written (spec §6.5, update 2026-11-28).
"""

import re
import unicodedata
from collections import Counter
from typing import Any, cast

from openboardroom.extract.checks import date_in_quote, iso_date, quote_problem
from openboardroom.extract.spec import validate_results
from openboardroom.reconcile import names as nominee_names

# A run of digits, possibly grouped by commas ("9,077,916,399").
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+|\d+")
# The same, but a decimal ("98.5" in a percentage column) is one token, not two.
_TOKEN = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")


def numbers_in(text: str) -> set[int]:
    """Every whole number the text prints, with digit-group commas removed.

    Args:
        text: Plain text of the 8-K.

    Returns:
        The numbers, as integers.
    """
    return {int(match.replace(",", "")) for match in _NUMBER.findall(text)}


def _unprinted_zero(field: str, value: int) -> bool:
    # "There were no broker non-votes" is a zero in words. Broker non-votes
    # enter no outcome we compute, so a zero there needn't be printed.
    return field == "broker_non_votes" and value == 0


def _count_problems(label: str, counts: dict[str, Any], printed: set[int]) -> list[str]:
    return [
        f"{label}: {field} {value} is not in the 8-K"
        for field, value in counts.items()
        if value is not None and value not in printed and not _unprinted_zero(field, value)
    ]


_DASHES = "-‐‑‒–—"


def _fold(text: str) -> str:
    """Lowercase, without accents, dashes as spaces, curly apostrophes straight.

    Each character folds to exactly one, so positions in the result are
    positions in the text.
    """
    out: list[str] = []
    for char in text.lower():
        if char in _DASHES:
            out.append(" ")
        elif char in "’‘":
            out.append("'")
        else:
            base = unicodedata.normalize("NFKD", char)[:1]
            out.append(base if base.isalpha() and base.isascii() else char)
    return "".join(out)


class _Rows:
    """Checks that each row's counts are printed together, in the read's order.

    A count only has to appear somewhere for ``numbers_in``; this catches a
    read that swaps for and against, gives one nominee another's counts, or
    mixes counts from different rows. Each row's counts must sit within a few
    numbers of each other (a percentage column may sit between them), rows
    must come in the order the read lists them, for must come before against
    (as in every 8-K surveyed), and a nominee's counts must follow that
    nominee's name before any other nominee's.
    """

    def __init__(self, text: str) -> None:
        self.text = _fold(text)
        self.tokens: list[tuple[int | None, int]] = [
            (None if "." in m.group() else int(m.group().replace(",", "")), m.start())
            for m in _TOKEN.finditer(text)
        ]
        self.cursor = -1

    def _names(self, names: list[str]) -> dict[str, list[int]]:
        """Where each nominee's surname is printed; an empty list when it isn't.

        Two nominees sharing a surname can't be told apart by it, so neither
        is listed, and their rows are checked by position only.
        """
        lasts = [_fold(nominee_names.parse(n).printed_last) for n in names]
        found: dict[str, list[int]] = {}
        for name, last in zip(names, lasts, strict=True):
            if last and lasts.count(last) == 1:
                pattern = rf"(?<!\w){re.escape(last)}(?!\w)"
                found[name] = [m.start() for m in re.finditer(pattern, self.text)]
        return found

    def unprinted(self, nominee: str, names: list[str]) -> bool:
        """Whether a nominee's surname, unique on the ballot, isn't in the 8-K.

        Such a row can't be tied to its name, and position alone would let a
        neighbor's name own it, so the read goes to review.
        """
        return self._names(names).get(nominee) == []

    def _place(self, counts: dict[str, int], start: int) -> int | None:
        """The last token index of the row starting at ``start``, or None if it doesn't fit."""
        need = Counter(counts.values())
        first = self.tokens[start][0]
        if first is None or need[first] == 0:
            return None
        at: dict[int, int] = {}
        last = start
        for j in range(start, min(start + 2 * len(counts) + 2, len(self.tokens))):
            value = self.tokens[j][0]
            if value is not None and need[value] > 0:
                need[value] -= 1
                at.setdefault(value, j)
                last = j
                if not +need:
                    break
        if +need:
            return None
        f, a = counts.get("for"), counts.get("against")
        if f is not None and a is not None and f != a and at[f] > at[a]:
            return None
        return last

    def _owned_by(self, names: dict[str, list[int]], nominee: str, first: int, last: int) -> bool:
        """Whether ``nominee``'s name is the nearest before the row, and no other's is inside it."""
        begin, end = self.tokens[first][1], self.tokens[last][1]
        nearest: tuple[int, str] | None = None
        for name, places in names.items():
            if name != nominee and any(begin < p < end for p in places):
                return False
            before = [p for p in places if p < begin]
            if before and (nearest is None or max(before) > nearest[0]):
                nearest = (max(before), name)
        return nearest is not None and nearest[1] == nominee

    def check(
        self, counts: dict[str, Any], nominee: str | None = None, names: list[str] | None = None
    ) -> bool:
        """Whether a row's counts are printed together after the previous row's.

        Args:
            counts: The row's counts; ``None`` values are ignored.
            nominee: For a nominee's row, the nominee's name.
            names: For a nominee's row, every nominee of the item.

        Returns:
            True when a place in the 8-K fits; the cursor moves past it.
        """
        given = {k: v for k, v in counts.items() if v is not None and not _unprinted_zero(k, v)}
        if not given:
            return True
        found = {n: p for n, p in self._names(names or []).items() if p} if nominee else {}
        for start in range(self.cursor + 1, len(self.tokens)):
            last = self._place(given, start)
            if last is None:
                continue
            if nominee in found and not self._owned_by(found, nominee, start, last):
                continue
            self.cursor = last
            return True
        return False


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
        per item and nominee, a count the 8-K doesn't print, a row of counts it
        doesn't print together in that order (see ``_Rows``), or an outcome
        quote that fails. Empty when the read may be used.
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
    rows = _Rows(text)
    for item in read["items"]:
        label = f"item {item['number']}{item['part']}"
        found += _row_problems(label, item["counts"], printed, rows)
        problem = _outcome_problem(label, item, text)
        if problem:
            found.append(problem)
        names = [n["name"] for n in item["nominees"]]
        for nominee in item["nominees"]:
            nominee_label = f"{label}, {nominee['name']}"
            found += _row_problems(
                nominee_label, nominee["counts"], printed, rows, nominee["name"], names
            )
            problem = _outcome_problem(nominee_label, nominee, text)
            if problem:
                found.append(problem)
    return found


def _row_problems(
    label: str,
    counts: dict[str, Any],
    printed: set[int],
    rows: _Rows,
    nominee: str | None = None,
    names: list[str] | None = None,
) -> list[str]:
    missing = _count_problems(label, counts, printed)
    if missing:
        return missing
    if nominee is not None and rows.unprinted(nominee, names or []):
        return [f"{label}: the nominee's name is not in the 8-K"]
    if not rows.check(counts, nominee, names):
        return [f"{label}: this row of counts is not in the 8-K"]
    return []
