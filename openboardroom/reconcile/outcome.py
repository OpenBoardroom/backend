"""A vote's outcome computed from its counts and stored standard (spec §6.5).

The company's stated outcome is stored alongside; the two disagreeing sends
the 8-K to review. ``None`` means the outcome can't be computed from what is
stored: a plurality or "other" standard, a missing count or threshold, a
frequency tie, or a shares-outstanding standard without the share count.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

Kind = Literal["item", "nominee", "frequency"]


@dataclass(frozen=True)
class Standard:
    """An item's structured vote standard (spec §8.2).

    Attributes:
        vote_base: ``votes_cast``, ``shares_present_and_voting``,
            ``shares_present``, ``shares_outstanding``, ``plurality``, or ``other``.
        vote_threshold_pct: 50 for a majority; the percentage for a supermajority.
        abstentions_count_against: Whether abstentions count against under
            ``votes_cast``; ``None`` when the filing doesn't say.
    """

    vote_base: str | None
    vote_threshold_pct: Decimal | None
    abstentions_count_against: bool | None


@dataclass(frozen=True)
class Counts:
    """One item's or nominee's counts, as the 8-K prints them; ``None`` when not given."""

    votes_for: int | None = None
    against: int | None = None
    abstain: int | None = None
    withheld: int | None = None
    broker_non_votes: int | None = None
    one_year: int | None = None
    two_years: int | None = None
    three_years: int | None = None

    @classmethod
    def from_read(cls, counts: dict[str, Any]) -> "Counts":
        """Build from a results read's ``counts`` object, whose first key is ``for``."""
        return cls(
            votes_for=counts.get("for"),
            against=counts.get("against"),
            abstain=counts.get("abstain"),
            withheld=counts.get("withheld"),
            broker_non_votes=counts.get("broker_non_votes"),
            one_year=counts.get("one_year"),
            two_years=counts.get("two_years"),
            three_years=counts.get("three_years"),
        )


def _frequency(counts: Counts) -> str | None:
    votes = {
        "one_year": counts.one_year,
        "two_years": counts.two_years,
        "three_years": counts.three_years,
    }
    if any(v is None for v in votes.values()):
        return None
    ordered = sorted(votes.items(), key=lambda kv: kv[1] or 0, reverse=True)
    return None if ordered[0][1] == ordered[1][1] else ordered[0][0]


def _denominator(standard: Standard, counts: Counts, shares_outstanding: int | None) -> int | None:
    base, f, a, ab = standard.vote_base, counts.votes_for, counts.against, counts.abstain
    if base == "shares_outstanding":
        return shares_outstanding
    if f is None or a is None:
        return None
    if base == "votes_cast":
        if standard.abstentions_count_against:
            return None if ab is None else f + a + ab
        return f + a
    if base in ("shares_present", "shares_present_and_voting"):
        return None if ab is None else f + a + ab
    return None


def compute(
    standard: Standard, counts: Counts, shares_outstanding: int | None, *, kind: Kind
) -> str | None:
    """Compute an outcome from counts under the item's standard.

    A 50% threshold means more than half; any other percentage means at least
    that share.

    Args:
        standard: The item's structured vote standard.
        counts: The counts from the 8-K.
        shares_outstanding: The meeting's record-date share count, if stored.
        kind: ``item``, ``nominee`` (a director in an election), or
            ``frequency`` (the say-on-pay frequency vote).

    Returns:
        ``passed`` or ``failed`` for an item, ``elected`` or ``not_elected`` for
        a nominee, a frequency value, or ``None`` when it can't be computed.
    """
    if kind == "frequency":
        return _frequency(counts)
    threshold = standard.vote_threshold_pct
    denominator = _denominator(standard, counts, shares_outstanding)
    if threshold is None or counts.votes_for is None or not denominator:
        return None
    share = Decimal(counts.votes_for) * 100
    needed = threshold * denominator
    won = share > needed if threshold == 50 else share >= needed
    if kind == "nominee":
        return "elected" if won else "not_elected"
    return "passed" if won else "failed"
