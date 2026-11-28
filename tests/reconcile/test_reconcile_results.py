"""Tests for checking an 8-K results read: every count verbatim, every quote found."""

import copy
from typing import Any

import pytest
from results_fixtures import TEXT, apple

from openboardroom.reconcile.results import problems


def test_apple_read_passes() -> None:
    assert problems(apple(), TEXT) == []


def test_invented_count_fails_naming_item_and_field() -> None:
    out = apple()
    out["items"][1]["counts"]["against"] = 202_435_746

    assert problems(out, TEXT) == ["item 2: against 202435746 is not in the 8-K"]


def test_invented_nominee_count_fails() -> None:
    out = apple()
    out["items"][0]["nominees"][1]["counts"]["for"] = 9_022_191_820

    assert problems(out, TEXT) == ["item 1, Tim Cook: for 9022191820 is not in the 8-K"]


def test_counts_compare_digits_without_separators() -> None:
    # The model may drop the commas; the text keeps them.
    out = apple()
    assert "11,794,611,709" in TEXT
    assert out["items"][1]["counts"]["for"] == 11794611709
    assert problems(out, TEXT) == []
    # A count that is only part of a longer number in the text doesn't pass.
    out["items"][1]["counts"]["for"] = 794_611_709
    assert problems(out, TEXT) == ["item 2: for 794611709 is not in the 8-K"]


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("date_quote",), "The meeting took place on a day in February of this year.",
         "date_quote"),
        (("meeting_date",), "2026-02-25", "date_quote doesn't state 2026-02-25"),
        (("items", 4, "outcome_quote"), "The shareholders rejected this proposal at the meeting.",
         "item 5: outcome_quote"),
        (("items", 4, "outcome_quote"), "", "item 5: outcome_quote is required"),
    ],
)  # fmt: skip
def test_bad_quotes_fail(path: tuple[Any, ...], value: str, message: str) -> None:
    out = apple()
    target = out
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value

    found = problems(out, TEXT)

    assert len(found) == 1 and message in found[0], found


def test_schema_error() -> None:
    out = copy.deepcopy(apple())
    del out["items"][0]["counts"]["for"]
    found = problems(out, TEXT)
    assert found and found[0].startswith("items/0/counts")


def test_nominee_outcome_quote_is_checked() -> None:
    out = apple()
    out["items"][0]["nominees"][0]["outcome_quote"] = "Wanda Austin won her seat on the board."

    found = problems(out, TEXT)

    assert found == ["item 1, Wanda Austin: outcome_quote not found in filing text"]
