"""Tests for checking a voting-procedures read (BR-45)."""

import copy
from pathlib import Path
from typing import Any

from review_seed import SETTINGS

from openboardroom.extract.llm import procedures_request_params
from openboardroom.procedures.checks import problems

PROXY = (Path(__file__).parents[1] / "fixtures" / "filings" / "googl-2026-def14a.txt").read_text(
    encoding="utf-8"
)
ABSTAIN = "If you elect to “ABSTAIN,” the abstention has the same effect as a vote “AGAINST.”"
BROKER = (
    "Broker non-votes (described in Question 18) will not affect the outcome of any item of "
    "business being voted on at the Annual Meeting, assuming that a quorum is obtained."
)
DEADLINE = (
    "For a shareholder proposal to be considered timely for inclusion in our proxy statement for "
    "our 2027 Annual Meeting of Shareholders, the Corporate Secretary must receive the written "
    "proposal at the email address set forth on page 104 of this proxy statement no later than "
    "Friday, December 25, 2026."
)
ITEMS: list[dict[str, object]] = [
    {"number": "1", "title": "Election of Directors", "category": "director_election",
     "vote_base": "votes_cast"},
    {"number": "2", "title": "Ratification of EY", "category": "auditor_ratification",
     "vote_base": "shares_present"},
    {"number": "3", "title": "Advisory Vote on Executive Compensation", "category": "say_on_pay",
     "vote_base": "shares_present"},
]  # fmt: skip


def _part(effect: str, quote: str) -> dict[str, str]:
    return {"effect": effect, "quote": quote}


def good() -> dict[str, Any]:
    return {
        "items": [
            {"number": n, "part": "", "abstentions": _part("counted_against", ABSTAIN),
             "broker_non_votes": _part("no_effect", BROKER), "withheld": None}
            for n in ("1", "2", "3")
        ],
        "proposal_deadline": {"date": "2026-12-25", "quote": DEADLINE},
    }  # fmt: skip


def test_good_read_passes() -> None:
    assert problems(good(), PROXY, ITEMS) == []


def test_shared_general_quote_is_fine() -> None:
    # Review Focus 1: one general sentence covers every item.
    read = good()
    assert len({i["broker_non_votes"]["quote"] for i in read["items"]}) == 1
    assert problems(read, PROXY, ITEMS) == []


def test_invented_quote_fails() -> None:
    read = good()
    read["items"][1]["broker_non_votes"]["quote"] = "Broker non-votes count against item 2."

    assert "item 2: broker_non_votes quote not found" in problems(read, PROXY, ITEMS)


def test_not_stated_needs_no_quote() -> None:
    read = good()
    read["items"][2]["broker_non_votes"] = _part("not_stated", "")
    assert problems(read, PROXY, ITEMS) == []


def test_missing_and_repeated_items_fail() -> None:
    read = good()
    read["items"][2] = copy.deepcopy(read["items"][1])
    found = problems(read, PROXY, ITEMS)
    assert "item 2 appears twice" in found
    assert "item 3 is missing" in found
    read = good()
    read["items"][0]["number"] = "9"
    assert "item 9 isn't one we sent" in problems(read, PROXY, ITEMS)


def test_deadline_must_be_the_14a8_one() -> None:
    # Review Focus 4.
    advance = (
        "Our bylaws also establish an advance notice procedure for shareholders who wish to "
        "present a proposal before an annual meeting of shareholders but do not intend for the "
        "proposal to be included in"
    )
    read = good()
    read["proposal_deadline"] = {"date": "2026-12-25", "quote": advance}
    assert "proposal_deadline quote is not the Rule 14a-8 deadline" in problems(read, PROXY, ITEMS)
    read = good()
    read["proposal_deadline"] = {"date": "2026-12-26", "quote": DEADLINE}
    assert "proposal_deadline quote doesn't state 2026-12-26" in problems(read, PROXY, ITEMS)
    read = good()
    read["proposal_deadline"] = None
    assert problems(read, PROXY, ITEMS) == []


def test_schema_errors_come_first() -> None:
    assert problems({"items": "nope"}, PROXY, ITEMS)


def test_request_params_shape() -> None:
    params = procedures_request_params(SETTINGS, "passages here", ITEMS)
    schema = params["output_config"]["format"]["schema"]  # type: ignore[index]
    assert schema["additionalProperties"] is False
    content = params["messages"][0]["content"]  # type: ignore[index]
    assert "Advisory Vote on Executive Compensation" in content and "passages here" in content


ROUTINE = (
    "All of the matters scheduled to be voted on at the Annual Meeting are “non-routine,” except "
    "for the proposal to ratify the appointment of Ernst & Young LLP as Alphabet’s independent "
    "registered public accounting firm for the fiscal year ending December 31, 2026."
)


def test_broker_not_applicable_must_say_brokers_may_vote() -> None:
    # Final review: a found quote isn't enough; it must be about brokers voting.
    read = good()
    read["items"][1]["broker_non_votes"] = _part("not_applicable", BROKER)
    assert "item 2: broker_non_votes not_applicable quote doesn't say brokers may vote" in (
        problems(read, PROXY, ITEMS)
    )
    read["items"][1]["broker_non_votes"] = _part("not_applicable", ROUTINE)
    assert problems(read, PROXY, ITEMS) == []
