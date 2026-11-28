"""Tests for computing a vote's outcome from its counts and stored standard."""

from decimal import Decimal

import pytest

from openboardroom.reconcile.outcome import Counts, Standard, compute


def votes_cast(pct: str = "50", abstentions_against: bool | None = False) -> Standard:
    return Standard("votes_cast", Decimal(pct), abstentions_against)


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        (Counts(votes_for=51, against=49, abstain=1000), "passed"),
        (Counts(votes_for=50, against=50), "failed"),  # exactly half isn't more than half
        (Counts(votes_for=49, against=51), "failed"),
    ],
)
def test_votes_cast_majority(counts: Counts, expected: str) -> None:
    assert compute(votes_cast(), counts, None, kind="item") == expected


def test_abstentions_count_against_changes_the_outcome() -> None:
    counts = Counts(votes_for=51, against=49, abstain=10)
    assert compute(votes_cast(abstentions_against=False), counts, None, kind="item") == "passed"
    assert compute(votes_cast(abstentions_against=True), counts, None, kind="item") == "failed"


def test_supermajority_threshold_is_at_least() -> None:
    assert (
        compute(votes_cast("75"), Counts(votes_for=75, against=25), None, kind="item") == "passed"
    )
    assert (
        compute(votes_cast("75"), Counts(votes_for=74, against=26), None, kind="item") == "failed"
    )


@pytest.mark.parametrize("base", ["shares_present", "shares_present_and_voting"])
def test_shares_present_counts_abstentions(base: str) -> None:
    standard = Standard(base, Decimal(50), True)
    assert (
        compute(standard, Counts(votes_for=60, against=30, abstain=20), None, kind="item")
        == "passed"
    )
    assert (
        compute(standard, Counts(votes_for=50, against=30, abstain=20), None, kind="item")
        == "failed"
    )


def test_shares_outstanding_needs_the_share_count() -> None:
    standard = Standard("shares_outstanding", Decimal(80), None)
    counts = Counts(votes_for=850, against=10)
    assert compute(standard, counts, 1000, kind="item") == "passed"
    assert compute(standard, counts, 1100, kind="item") == "failed"
    assert compute(standard, counts, None, kind="item") is None


def test_nominee_outcomes_say_elected() -> None:
    assert compute(votes_cast(), Counts(votes_for=9, against=1), None, kind="nominee") == "elected"
    assert (
        compute(votes_cast(), Counts(votes_for=1, against=9), None, kind="nominee") == "not_elected"
    )


@pytest.mark.parametrize(
    ("standard", "counts"),
    [
        (Standard("plurality", None, None), Counts(votes_for=9, withheld=1)),
        (Standard("other", Decimal(50), None), Counts(votes_for=9, against=1)),
        (Standard("votes_cast", None, None), Counts(votes_for=9, against=1)),
        (votes_cast(), Counts(votes_for=9)),
        (votes_cast(abstentions_against=True), Counts(votes_for=9, against=1)),
        (votes_cast(), Counts(votes_for=0, against=0)),
        (Standard(None, Decimal(50), None), Counts(votes_for=9, against=1)),
    ],
)
def test_outcomes_that_cant_be_computed(standard: Standard, counts: Counts) -> None:
    assert compute(standard, counts, None, kind="item") is None


def test_frequency_goes_to_the_most_votes() -> None:
    standard = Standard("votes_cast", Decimal(50), False)
    counts = Counts(one_year=90, two_years=2, three_years=8)
    assert compute(standard, counts, None, kind="frequency") == "one_year"
    assert compute(standard, Counts(one_year=5, two_years=1, three_years=9), None,
                   kind="frequency") == "three_years"  # fmt: skip


def test_frequency_tie_or_missing_count_isnt_computed() -> None:
    standard = Standard("votes_cast", Decimal(50), False)
    assert compute(standard, Counts(one_year=5, two_years=5, three_years=1), None,
                   kind="frequency") is None  # fmt: skip
    assert compute(standard, Counts(one_year=5, three_years=1), None, kind="frequency") is None


def test_counts_from_a_read_map_the_for_key() -> None:
    read = {"for": 9, "against": 1, "abstain": None, "withheld": None, "broker_non_votes": 3,
            "one_year": None, "two_years": None, "three_years": None}  # fmt: skip
    assert Counts.from_read(read) == Counts(votes_for=9, against=1, broker_non_votes=3)
