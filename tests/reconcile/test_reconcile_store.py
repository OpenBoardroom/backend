"""Tests for linking 8-Ks to meetings, matching results, and writing them."""

from datetime import date
from decimal import Decimal
from typing import Any

import psycopg
from review_seed import add_8k, seed_filing

from openboardroom.reconcile import store
from openboardroom.reconcile.outcome import Counts

EIGHT_K = "0000320193-26-000201"


def _counts(**values: int | None) -> dict[str, int | None]:
    keys = ("for", "against", "abstain", "withheld", "broker_non_votes", "one_year",
            "two_years", "three_years")  # fmt: skip
    return {key: values.get(key) for key in keys}


def _read(*items: dict[str, Any]) -> dict[str, Any]:
    return {
        "meeting_date": "2026-03-01",
        "date_quote": "held on March 1, 2026",
        "items": list(items),
    }


def _election(*nominees: tuple[str, int, int]) -> dict[str, Any]:
    return {
        "number": 1, "part": "", "stated_outcome": None, "outcome_quote": "", "counts": _counts(),
        "nominees": [
            {"name": name, "counts": _counts(**{"for": f, "against": a}),
             "stated_outcome": "elected", "outcome_quote": "were elected as directors"}
            for name, f, a in nominees
        ],
    }  # fmt: skip


def _proposal(
    number: int = 2, outcome: str | None = "failed", votes: tuple[int, int] | None = None
) -> dict[str, Any]:
    counts = _counts(**{"for": votes[0], "against": votes[1]}) if votes else _counts()
    return {"number": number, "part": "", "stated_outcome": outcome,
            "outcome_quote": "the proposal was not approved" if outcome else "",
            "counts": counts, "nominees": []}  # fmt: skip


def _meeting(conn: psycopg.Connection) -> store.MeetingItems:
    seeded = seed_filing(conn, stage="published")
    conn.execute(
        "update ballot_items set vote_base = 'votes_cast', vote_threshold_pct = 50, "
        "abstentions_count_against = false"
    )
    meeting_id = store.meeting_for(conn, _company(conn), date(2026, 3, 1))
    assert meeting_id is not None
    del seeded
    return store.items_for(conn, meeting_id)


def _company(conn: psycopg.Connection) -> int:
    row = conn.execute("select id from companies where cik = '0000320193'").fetchone()
    assert row is not None
    return row[0]


def test_pending_8ks_flags_recent_meetings(conn: psycopg.Connection) -> None:
    seed_filing(conn)
    soon = add_8k(conn, EIGHT_K, "2026-03-05")
    late = add_8k(conn, "0000320193-26-000202", "2026-06-01")

    pending = store.pending_8ks(conn)

    assert [(e.filing_id, e.has_recent_meeting) for e in pending] == [(soon, True), (late, False)]
    assert [e.filing_id for e in store.pending_8ks(conn, limit=1)] == [soon]
    assert [e.filing_id for e in store.pending_8ks(conn, accession=EIGHT_K)] == [soon]


def test_meeting_for_exact_date_only(conn: psycopg.Connection) -> None:
    seed_filing(conn)
    company = _company(conn)
    assert store.meeting_for(conn, company, date(2026, 3, 1)) is not None
    assert store.meeting_for(conn, company, date(2026, 3, 2)) is None


def test_items_for_lists_standards_and_nominees(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)

    assert meeting.shares_outstanding == 1000
    election, proposal = meeting.items
    assert (election.number, [n[1] for n in election.nominees]) == ("1", ["Ann Lee", "Bo Chen"])
    assert proposal.standard.vote_threshold_pct == Decimal(50)
    assert store.prompt_items(meeting)[1] == {
        "number": "2", "title": "Report on Water Use", "category": "shareholder_proposal",
        "nominees": [],
    }  # fmt: skip


def test_match_pairs_items_and_nominees(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)
    read = _read(_election(("Ann B. Lee", 9, 1), ("Bo Chen", 8, 2)),
                 _proposal(votes=(30, 70)))  # fmt: skip

    result = store.match(read, meeting)

    assert result.problems == []
    nominee_rows = [r for r in result.rows if r.nominee_id is not None]
    assert [(r.counts.votes_for, r.outcome, r.computed_outcome) for r in nominee_rows] == [
        (9, "elected", "elected"), (8, "elected", "elected"),
    ]  # fmt: skip
    proposal = next(r for r in result.rows if r.ballot_item_id == meeting.items[1].id)
    assert (proposal.counts, proposal.outcome, proposal.computed_outcome) == (
        Counts(votes_for=30, against=70), "failed", "failed",
    )  # fmt: skip


def test_missing_active_item_is_a_problem(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)

    result = store.match(_read(_election(("Ann Lee", 9, 1), ("Bo Chen", 8, 2))), meeting)

    assert result.problems == ["item 2 has no result in the 8-K"]


def test_not_presented_and_withdrawn_items_are_not(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)
    not_presented = _proposal(outcome="not_presented")
    not_presented["outcome_quote"] = "the proposal was not presented at the meeting"

    result = store.match(_read(_election(("Ann Lee", 9, 1), ("Bo Chen", 8, 2)), not_presented),
                         meeting)  # fmt: skip

    assert result.problems == []
    assert next(r for r in result.rows if r.ballot_item_id == meeting.items[1].id).outcome == (
        "not_presented"
    )
    conn.execute("update ballot_items set status = 'withdrawn' where number = '2'")
    withdrawn = store.items_for(conn, meeting.meeting_id)
    assert (
        store.match(_read(_election(("Ann Lee", 9, 1), ("Bo Chen", 8, 2))), withdrawn).problems
        == []
    )


def test_unknown_item_and_nominee_are_problems(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)
    read = _read(_election(("Ann Lee", 9, 1), ("Bob Chen", 8, 2)),
                 _proposal(votes=(30, 70)), _proposal(number=3))  # fmt: skip

    assert store.match(read, meeting).problems == [
        "item 1: nominee Bob Chen isn't one we stored",
        "item 1: stored nominee Bo Chen has no result",
        "item 3 isn't on the ballot we stored",
    ]


def test_outcome_disagreement_is_a_problem(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)
    read = _read(_election(("Ann Lee", 9, 1), ("Bo Chen", 8, 2)),
                 _proposal(outcome="passed", votes=(30, 70)))  # fmt: skip

    assert store.match(read, meeting).problems == [
        "item 2: the 8-K says passed, the counts give failed"
    ]


def test_write_results_is_idempotent_and_spares_published(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)
    filing_id = add_8k(conn, EIGHT_K, "2026-03-05")
    read = _read(_election(("Ann Lee", 9, 1), ("Bo Chen", 8, 2)),
                 _proposal(votes=(30, 70)))  # fmt: skip
    rows = store.match(read, meeting).rows

    assert store.write_results(conn, filing_id, None, rows) == 4
    conn.execute(
        "update vote_results set published_at = now(), votes_for = 1 "
        "where nominee_id is null and votes_for = 30"
    )
    assert store.write_results(conn, filing_id, None, rows) == 0
    assert conn.execute("select count(*) from vote_results").fetchone() == (4,)
    assert conn.execute(
        "select votes_for from vote_results where published_at is not null"
    ).fetchone() == (1,)


def test_latest_meeting_before(conn: psycopg.Connection) -> None:
    seed_filing(conn)
    company = _company(conn)
    assert store.latest_meeting_before(conn, company, date(2026, 3, 9)) is not None
    assert store.latest_meeting_before(conn, company, date(2026, 2, 28)) is None


def test_nominees_that_share_a_name_key_are_a_problem(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)
    conn.execute("update nominees set name = 'John Smith Jr.' where name = 'Ann Lee'")
    conn.execute("update nominees set name = 'John Smith Sr.' where name = 'Bo Chen'")
    twins = store.items_for(conn, meeting.meeting_id)
    read = _read(_election(("John Smith Jr.", 9, 1), ("John Smith Sr.", 8, 2)),
                 _proposal(votes=(30, 70)))  # fmt: skip

    result = store.match(read, twins)

    assert "item 1: stored nominees John Smith Jr. and John Smith Sr. can't be told apart" in (
        result.problems
    )


def test_repeated_nominee_or_item_in_the_read_is_a_problem(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)
    read = _read(_election(("Ann Lee", 9, 1), ("Ann B. Lee", 9, 1), ("Bo Chen", 8, 2)),
                 _proposal(votes=(30, 70)), _proposal(votes=(30, 70)))  # fmt: skip

    problems = store.match(read, meeting).problems

    assert "item 1: the 8-K read names Ann B. Lee twice" in problems
    assert "item 2 appears twice in the 8-K read" in problems


def test_votes_on_a_withdrawn_item_are_a_problem(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)
    conn.execute("update ballot_items set status = 'withdrawn' where number = '2'")
    withdrawn = store.items_for(conn, meeting.meeting_id)
    read = _read(_election(("Ann Lee", 9, 1), ("Bo Chen", 8, 2)), _proposal(votes=(30, 70)))

    assert store.match(read, withdrawn).problems == [
        "item 2 is withdrawn, but the 8-K read reports votes on it"
    ]


def test_rows_flag_a_disagreement(conn: psycopg.Connection) -> None:
    meeting = _meeting(conn)
    read = _read(_election(("Ann Lee", 9, 1), ("Bo Chen", 8, 2)),
                 _proposal(outcome="passed", votes=(30, 70)))  # fmt: skip

    rows = store.match(read, meeting).rows

    assert [r.disagrees for r in rows if r.ballot_item_id == meeting.items[1].id] == [True]
    assert not any(r.disagrees for r in rows if r.ballot_item_id != meeting.items[1].id)


def test_nominees_match_through_titles_initials_order_and_nicknames(
    conn: psycopg.Connection,
) -> None:
    meeting = _meeting(conn)
    conn.execute("update nominees set name = 'Mary Agnes (Maggie) Lee' where name = 'Ann Lee'")
    conn.execute("update nominees set name = 'Geoff Chen CBE' where name = 'Bo Chen'")
    stored = store.items_for(conn, meeting.meeting_id)
    read = _read(_election(("Dr. Maggie Lee", 9, 1), ("Chen, Geoffrey S.", 8, 2)),
                 _proposal(votes=(30, 70)))  # fmt: skip

    result = store.match(read, stored)

    assert result.problems == []
    assert len([r for r in result.rows if r.nominee_id is not None]) == 2
