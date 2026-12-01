"""Tests for checking a voting-procedures read (BR-45)."""

import copy
from pathlib import Path
from typing import Any

import pytest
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


def test_withheld_ignored_outside_plurality_elections() -> None:
    # Batch run: 13 proxies quoted "For Against Abstain" (proxy-card cells) for a
    # majority election, where withheld votes don't apply.
    read = good()
    read["items"][0]["withheld"] = _part("not_applicable", "For Against Abstain")
    assert problems(read, PROXY, ITEMS) == []
    plurality = [{**ITEMS[0], "vote_base": "plurality"}, *ITEMS[1:]]
    assert "item 1: withheld quote not found" in problems(read, PROXY, plurality)


NO_BROKER_VOTES = [
    "There are not expected to be any broker non-votes with respect to voting on Proposal 2.",
    "We do not expect broker non-votes for this proposal.",
    "Accordingly, there are no broker non-votes on this proposal.",
    "As described above, broker non-votes are not expected to occur in connection with "
    "Proposal Two.",
    "NYSE member brokers who do not receive instructions are expected to be able to vote on this "
    "proposal.",
    # Linde 2026: a broker as the subject of "entitled to vote" (final review recheck).
    "your broker is entitled to vote your shares on this proposal if no instructions are "
    "received from you",
]
BROKERS_CANNOT = (
    "If you do not provide instructions, the organization that holds your shares will not be "
    "authorized to vote your shares, which will result in a broker non-vote."
)


@pytest.mark.parametrize(
    ("quote", "accepted"),
    [*((q, True) for q in NO_BROKER_VOTES), (BROKERS_CANNOT, False),
     ("If brokers are not permitted to vote on this matter, the result is a broker non-vote.",
      False)],
)  # fmt: skip
def test_broker_not_applicable_wordings(quote: str, accepted: bool) -> None:
    text = PROXY + "\n" + quote + "\n"
    read = good()
    read["items"][1]["broker_non_votes"] = _part("not_applicable", quote)
    found = problems(read, text, ITEMS)
    assert (found == []) is accepted, found


@pytest.mark.parametrize(
    ("row", "accepted"),
    [
        # Capital One and Goldman Sachs 2026: the "Broker non-votes" column says so.
        ("3. | Ratification of selection of our independent registered public accounting firm | "
         "FOR | This item will be approved if a majority of the votes cast | No effect | "
         "Not Applicable", True),
        ("2. Ratification of PwC | FOR, AGAINST or ABSTAIN | Treated as a vote AGAINST the "
         "proposal | Yes | Not applicable", True),
        ("Ratification of PwC | FOR, AGAINST or ABSTAIN | Not applicable | No effect on the "
         "outcome", False),
        ("Not applicable to this proposal because the vote is advisory only", False),
    ],
)  # fmt: skip
def test_table_row_ending_not_applicable(row: str, accepted: bool) -> None:
    read = good()
    read["items"][1]["broker_non_votes"] = _part("not_applicable", row)
    found = problems(read, PROXY + "\n" + row + "\n", ITEMS, [row])
    assert (found == []) is accepted, found


@pytest.mark.parametrize(
    "quote",
    [
        "Brokers do not have discretionary authority to vote on this proposal.",
        "This is a non-routine matter on which brokers lack discretion to vote.",
        "Approval requires a majority of the shares present and entitled to vote on the proposal.",
    ],
)
def test_broker_cannot_vote_wordings_fail(quote: str) -> None:
    # Final review 1: these say brokers can't vote, or nothing about brokers.
    read = good()
    read["items"][1]["broker_non_votes"] = _part("not_applicable", quote)
    assert "item 2: broker_non_votes not_applicable quote doesn't say brokers may vote" in (
        problems(read, PROXY + "\n" + quote + "\n", ITEMS)
    )


AUDITOR_ROW = "2. Ratification of EY | FOR, AGAINST or ABSTAIN | Counted against | Not applicable"
OTHER_ROW = "3. Advisory Vote on Executive Compensation | FOR | No effect | No effect"


def test_not_applicable_row_must_be_one_row_naming_the_item() -> None:
    # Final review 3: a row for another item, or a span across two rows, isn't the answer.
    rows = [AUDITOR_ROW, OTHER_ROW]
    text = PROXY + "\n" + "\n".join(rows) + "\n"
    read = good()
    read["items"][1]["broker_non_votes"] = _part("not_applicable", AUDITOR_ROW)
    assert problems(read, text, ITEMS, rows) == []
    read = good()
    read["items"][2]["broker_non_votes"] = _part("not_applicable", AUDITOR_ROW)
    assert "item 3: broker_non_votes not_applicable quote doesn't say brokers may vote" in (
        problems(read, text, ITEMS, rows)
    )
    spanning = (
        "No effect | No effect\n2. Ratification of EY | FOR | Counted against | Not applicable"
    )
    read = good()
    read["items"][1]["broker_non_votes"] = _part("not_applicable", spanning)
    assert problems(read, PROXY + "\n" + spanning + "\n", ITEMS, spanning.splitlines())
