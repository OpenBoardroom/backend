"""Tests for confirming and dismissing check results (BR-35)."""

from datetime import date
from pathlib import Path

import psycopg
import pytest
from review_seed import add_8k, seed_filing

from openboardroom.quality.run import run_checks
from openboardroom.quality.store import (
    QualityError,
    decide,
    decide_meeting,
    pending,
    review_state,
)

TODAY = date(2026, 11, 30)


def _seed(conn: psycopg.Connection, tmp_path: Path) -> int:
    seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=date(2026, 2, 24))
    conn.execute(
        "update ballot_items set published_at = now(), vote_standard_text = null, "
        "vote_base = 'votes_cast', vote_threshold_pct = 50"
    )
    add_8k(conn, "0001140361-26-006577", "2026-02-25")
    run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")
    row = conn.execute("select id from meetings").fetchone()
    assert row is not None
    return row[0]


def _row(conn: psycopg.Connection, check_id: str, outcome: str) -> int:
    row = conn.execute(
        "select id from disclosure_checks where check_id = %s and outcome = %s "
        "and superseded_at is null order by id limit 1",
        (check_id, outcome),
    ).fetchone()
    assert row is not None
    return row[0]


def test_decide_and_state(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    miss = _row(conn, "vote_required_stated", "misses")
    assert review_state(conn, miss) == "pending"
    assert miss in {p.id for p in pending(conn, 2026)}

    decide(conn, miss, "confirmed", "quinn", "No vote standard in the proxy")
    assert review_state(conn, miss) == "confirmed"
    assert miss not in {p.id for p in pending(conn, 2026)}
    decide(conn, miss, "dismissed", "quinn", "Found it in the Q&A section")
    assert review_state(conn, miss) == "dismissed"
    assert conn.execute(
        "select count(*) from disclosure_check_reviews where disclosure_check_id = %s", (miss,)
    ).fetchone() == (2,)


def test_pending_rows_carry_what_a_reviewer_needs(conn: psycopg.Connection, tmp_path: Path) -> None:
    meeting_id = _seed(conn, tmp_path)
    found = next(p for p in pending(conn, 2026) if p.check_id == "vote_required_stated")
    assert (found.ticker, found.tier, found.meeting_id) == ("AAPL", "required", meeting_id)
    assert found.subject_label.startswith("item ")


def test_decide_refuses_passes_and_superseded(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    passing = _row(conn, "vote_standard_plain", "meets")
    with pytest.raises(QualityError, match="needs no review"):
        decide(conn, passing, "confirmed", "quinn", "r")
    miss = _row(conn, "vote_required_stated", "misses")
    conn.execute("update disclosure_checks set superseded_at = now() where id = %s", (miss,))
    with pytest.raises(QualityError, match="superseded"):
        decide(conn, miss, "confirmed", "quinn", "r")
    with pytest.raises(QualityError, match="reason"):
        decide(conn, _row(conn, "vote_required_stated", "misses"), "confirmed", "quinn", " ")


def test_decide_meeting_only_touches_pending_misses(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    meeting_id = _seed(conn, tmp_path)
    conn.execute(
        "update ballot_items set vote_standard_text = 'A majority of votes cast.' "
        "where number = '1'"
    )
    # Counting misses need a procedures read that leaves broker non-votes unstated (BR-45).
    conn.execute(
        "insert into item_vote_procedures (ballot_item_id, abstentions_effect, abstentions_quote, "
        "broker_non_votes_effect) select id, 'no_effect', 'Abstentions have no effect.', "
        "'not_stated' from ballot_items"
    )
    run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")
    already = _row(conn, "vote_counting_stated", "misses")
    decide(conn, already, "dismissed", "quinn", "stated in the voting section")

    decided = decide_meeting(conn, meeting_id, "vote_required_stated", "misses", "confirmed",
                             "quinn", "No vote standard anywhere in the proxy")  # fmt: skip

    assert decided == 1  # item 2 only; item 1 now meets
    meets = _row(conn, "vote_required_stated", "meets")
    assert review_state(conn, meets) == "not_needed"
    assert decide_meeting(conn, meeting_id, "vote_counting_stated", "misses", "confirmed", "quinn",
                          "r") == 1  # fmt: skip
    assert review_state(conn, already) == "dismissed"


def test_unknown_result_ids(conn: psycopg.Connection) -> None:
    with pytest.raises(QualityError, match="no check result"):
        review_state(conn, 999_999)
    with pytest.raises(QualityError, match="no check result"):
        decide(conn, 999_999, "confirmed", "quinn", "r")


def test_unclear_can_be_dismissed_not_confirmed(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    unclear = _row(conn, "results_tagged", "unclear")
    with pytest.raises(QualityError, match="unclear"):
        decide(conn, unclear, "confirmed", "quinn", "r")
    decide(conn, unclear, "dismissed", "quinn", "tag not stored yet")


def test_decide_meeting_keeps_to_one_outcome(conn: psycopg.Connection, tmp_path: Path) -> None:
    meeting_id = _seed(conn, tmp_path)
    rows = conn.execute(
        "select id from disclosure_checks where check_id = 'vote_required_stated' "
        "and superseded_at is null order by id"
    ).fetchall()
    conn.execute("update disclosure_checks set outcome = 'unclear' where id = %s", (rows[0][0],))

    decided = decide_meeting(conn, meeting_id, "vote_required_stated", "misses", "confirmed",
                             "quinn", "none in the proxy")  # fmt: skip

    assert decided == 1
    assert review_state(conn, rows[0][0]) == "pending"


def test_upcoming_meetings_come_first(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)  # a held meeting with misses
    seed_filing(conn, "0000320193-27-000001", stage="published", meeting_date=date(2027, 6, 1))
    conn.execute("update ballot_items set published_at = now(), vote_standard_text = null")
    run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")
    run_checks(conn, 2027, TODAY, tmp_path / "text", tmp_path / "raw")

    first = pending(conn)[0]

    assert first.meeting_date == date(2027, 6, 1)
