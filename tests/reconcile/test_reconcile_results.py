"""Tests for checking an 8-K results read: every count verbatim, every quote found."""

import copy
from pathlib import Path
from typing import Any

import pytest

from openboardroom.reconcile.results import problems

TEXT = (Path(__file__).parent.parent / "fixtures" / "filings" / "aapl-2026-8k.txt").read_text(
    encoding="utf-8"
)
NOMINEES = [
    ("Wanda Austin", 9_077_916_399, 40_654_561, 17_836_844),
    ("Tim Cook", 9_022_191_821, 101_386_531, 12_829_452),
    ("Alex Gorsky", 9_001_470_972, 117_520_533, 17_416_299),
    ("Andrea Jung", 8_607_730_931, 512_347_459, 16_329_414),
    ("Art Levinson", 8_297_337_255, 822_322_806, 16_747_743),
    ("Monica Lozano", 9_077_081_775, 41_951_291, 17_374_738),
    ("Ron Sugar", 8_717_147_160, 401_351_569, 17_909_075),
    ("Sue Wagner", 8_596_360_759, 522_576_019, 17_471_026),
]
BROKER = 2_889_260_668


def _counts(**values: int | None) -> dict[str, int | None]:
    keys = ("for", "against", "abstain", "withheld", "broker_non_votes", "one_year",
            "two_years", "three_years")  # fmt: skip
    return {key: values.get(key) for key in keys}


def apple() -> dict[str, Any]:
    """A correct read of Apple's 2026 8-K, written by hand from the filing."""
    return {
        "meeting_date": "2026-02-24",
        "date_quote": "The 2026 Annual Meeting of Shareholders (the “Annual Meeting”) of Apple "
        "Inc. (“Apple”) was held on February 24, 2026.",
        "items": [
            {
                "number": 1, "part": "", "stated_outcome": None, "outcome_quote": "",
                "counts": _counts(),
                "nominees": [
                    {
                        "name": name, "stated_outcome": "elected",
                        "outcome_quote": "The individuals listed below were elected at the "
                        "Annual Meeting to serve as directors of Apple",
                        "counts": _counts(**{"for": f, "against": a, "abstain": ab,
                                             "broker_non_votes": BROKER}),
                    }
                    for name, f, a, ab in NOMINEES
                ],
            },
            {
                "number": 2, "part": "", "stated_outcome": "passed",
                "outcome_quote": "A management proposal to ratify the appointment of Ernst & "
                "Young LLP as Apple’s independent registered public accounting firm for fiscal "
                "year 2026 was approved.",
                "counts": _counts(**{"for": 11_794_611_709, "against": 202_435_745,
                                     "abstain": 28_621_018}),
                "nominees": [],
            },
            {
                "number": 3, "part": "", "stated_outcome": "passed",
                "outcome_quote": "An advisory resolution to approve executive compensation was "
                "approved.",
                "counts": _counts(**{"for": 8_304_055_118, "against": 781_645_634,
                                     "abstain": 50_707_052, "broker_non_votes": BROKER}),
                "nominees": [],
            },
            {
                "number": 4, "part": "", "stated_outcome": "passed",
                "outcome_quote": "A management proposal to approve the Apple Inc. Non-Employee "
                "Director Stock Plan, as Amended and Restated was approved.",
                "counts": _counts(**{"for": 8_927_137_986, "against": 178_910_631,
                                     "abstain": 30_359_187, "broker_non_votes": BROKER}),
                "nominees": [],
            },
            {
                "number": 5, "part": "", "stated_outcome": "failed",
                "outcome_quote": "A shareholder proposal entitled “China Entanglement Audit” was "
                "not approved.",
                "counts": _counts(**{"for": 129_158_181, "against": 8_939_194_258,
                                     "abstain": 68_055_365, "broker_non_votes": BROKER}),
                "nominees": [],
            },
        ],
    }  # fmt: skip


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
