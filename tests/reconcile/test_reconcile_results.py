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


def _row_problem(problems_found: list[str], label: str) -> bool:
    return any(p.startswith(f"{label}: ") and "row of counts" in p for p in problems_found)


def test_swapped_for_and_against_fail() -> None:
    read = apple()
    counts = read["items"][1]["counts"]
    counts["for"], counts["against"] = counts["against"], counts["for"]

    assert _row_problem(problems(read, TEXT), "item 2")


def test_counts_from_another_nominee_fail() -> None:
    read = apple()
    nominees = read["items"][0]["nominees"]
    nominees[0]["counts"], nominees[1]["counts"] = nominees[1]["counts"], nominees[0]["counts"]

    found = problems(read, TEXT)

    assert _row_problem(found, "item 1, Wanda Austin") and _row_problem(found, "item 1, Tim Cook")


def test_counts_from_another_item_fail() -> None:
    read = apple()
    items = read["items"]
    items[2]["counts"], items[3]["counts"] = items[3]["counts"], items[2]["counts"]

    assert _row_problem(problems(read, TEXT), "item 4")


def test_counts_mixed_across_rows_fail() -> None:
    read = apple()
    read["items"][1]["counts"]["abstain"] = read["items"][4]["counts"]["abstain"]

    assert _row_problem(problems(read, TEXT), "item 2")


def test_nominees_sharing_a_surname_are_checked_by_position_only() -> None:
    text = "For\nAgainst\nAnn Smith\n10,000\n200\nBo Smith\n9,000\n300\n"
    read: dict[str, Any] = {
        "meeting_date": "2026-02-24",
        "date_quote": "",
        "items": [],
    }
    item = copy.deepcopy(apple()["items"][0])
    item["nominees"] = [
        {"name": name, "counts": {**item["nominees"][0]["counts"], "for": f, "against": a,
                                  "abstain": None, "broker_non_votes": None},
         "stated_outcome": None, "outcome_quote": ""}
        for name, f, a in (("Ann Smith", 10_000, 200), ("Bo Smith", 9_000, 300))
    ]  # fmt: skip
    read["items"] = [item]

    assert [p for p in problems(read, text) if "row of counts" in p] == []


def _nominee_read(rows: list[tuple[str, int, int]]) -> dict[str, Any]:
    item = copy.deepcopy(apple()["items"][0])
    blank = dict.fromkeys(item["nominees"][0]["counts"])
    item["nominees"] = [
        {"name": name, "counts": {**blank, "for": f, "against": a}, "stated_outcome": None,
         "outcome_quote": ""}
        for name, f, a in rows
    ]  # fmt: skip
    return {"meeting_date": "2026-02-24", "date_quote": "", "items": [item]}


NAMED = (
    "For\\nAgainst\\nDebra L. Reed-Klages\\n10,000\\n500\\nMichael G. O’Grady\\n9,000\\n600\\n"
    "Henry Samueli, Ph.D.\\n8,000\\n700\\n"
)


def test_hyphenated_apostrophe_and_degree_names_bind_their_rows() -> None:
    read = _nominee_read([("Debra L. Reed-Klages", 10_000, 500),
                          ("Michael G. O’Grady", 9_000, 600),
                          ("Henry Samueli, Ph.D.", 8_000, 700)])  # fmt: skip

    assert [p for p in problems(read, NAMED.replace("\\n", "\n")) if "row" in p] == []


def test_swapped_rows_still_fail_for_such_names() -> None:
    read = _nominee_read([("Debra L. Reed-Klages", 9_000, 600),
                          ("Michael G. O’Grady", 10_000, 500),
                          ("Henry Samueli, Ph.D.", 8_000, 700)])  # fmt: skip

    assert _row_problem(problems(read, NAMED.replace("\\n", "\n")), "item 1, Debra L. Reed-Klages")


def test_zero_broker_non_votes_written_in_words_pass() -> None:
    text = (
        "195,099,819 votes for\n11,573,499 votes against\n163,378 abstentions\n"
        "There were no broker non-votes for this item.\n"
    )
    item = copy.deepcopy(apple()["items"][1])
    item["number"], item["stated_outcome"], item["outcome_quote"] = 3, None, ""
    item["counts"].update({"for": 195_099_819, "against": 11_573_499, "abstain": 163_378,
                           "broker_non_votes": 0})  # fmt: skip
    read = {"meeting_date": "2026-02-24", "date_quote": "", "items": [item]}

    assert [p for p in problems(read, text) if p.startswith("item 3")] == []
    item["counts"]["against"] = 0
    assert [p for p in problems(read, text) if p.startswith("item 3")] == [
        "item 3: against 0 is not in the 8-K"
    ]


def test_a_surname_the_8k_does_not_print_fails_its_row() -> None:
    # The read copies the proxy's spelling; the 8-K prints another.
    text = "For\nAgainst\nAnn Baker\n100,000\n2,000\nCarol Smythe\n90,000\n5,000\n"
    read = _nominee_read([("Carol Smithe", 100_000, 2_000), ("Ann Baker", 90_000, 5_000)])

    found = problems(read, text)

    assert "item 1, Carol Smithe: the nominee's name is not in the 8-K" in found


def test_accents_and_dashes_fold_when_finding_a_surname() -> None:
    text = (
        "For\nAgainst\nAnn Baker\n100,000\n2,000\nCarol Tomé\n90,000\n5,000\n"
        "Mirian Graddick Weir\n80,000\n6,000\n"
    )
    read = _nominee_read([("Ann Baker", 100_000, 2_000), ("Carol Tome", 90_000, 5_000),
                          ("Mirian Graddick-Weir", 80_000, 6_000)])  # fmt: skip

    assert [p for p in problems(read, text) if p.startswith("item")] == []
