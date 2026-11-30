"""Tests for public finding statuses and disputes (BR-35 part C; ADR-0004)."""

from datetime import date
from pathlib import Path

import psycopg
import pytest
from review_seed import add_8k, seed_filing

from openboardroom.quality.findings import (
    FindingError,
    close_dispute,
    finding_for,
    history,
    open_dispute,
    status,
)
from openboardroom.quality.run import run_checks
from openboardroom.quality.store import decide, pending, review_state

TODAY = date(2026, 11, 30)


def _run(conn: psycopg.Connection, tmp_path: Path) -> None:
    run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")


def _seed(conn: psycopg.Connection, tmp_path: Path) -> None:
    seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=date(2026, 2, 24))
    conn.execute(
        "update ballot_items set published_at = now(), vote_standard_text = null, "
        "vote_base = 'votes_cast', vote_threshold_pct = 50"
    )
    add_8k(conn, "0001140361-26-006577", "2026-02-25")
    _run(conn, tmp_path)


def _miss(conn: psycopg.Connection) -> int:
    row = conn.execute(
        "select id from disclosure_checks where check_id = 'vote_required_stated' "
        "and outcome = 'misses' and superseded_at is null order by id limit 1"
    ).fetchone()
    assert row is not None
    return row[0]


def _statuses(conn: psycopg.Connection, finding: int) -> list[str]:
    return [s for s, _, _ in history(conn, finding)]


def test_confirming_creates_a_verified_finding(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)

    decide(conn, row, "confirmed", "quinn", "no vote standard in the proxy")

    finding = finding_for(conn, row)
    assert finding is not None and status(conn, finding) == "verified"
    assert _statuses(conn, finding) == ["verified"]


def test_dismissing_an_unconfirmed_miss_creates_nothing(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)

    decide(conn, row, "dismissed", "quinn", "stated in the Q&A section")

    assert finding_for(conn, row) is None
    assert conn.execute("select count(*) from disclosure_findings").fetchone() == (0,)


def test_dismissing_a_confirmed_finding_withdraws_it(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)
    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    decide(conn, row, "dismissed", "quinn", "found on page 90")

    finding = finding_for(conn, row)
    assert finding is not None
    assert history(conn, finding)[-1][0::2] == ("withdrawn", "found on page 90")


def test_replacement_rows_keep_the_status(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)
    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    finding = finding_for(conn, row)
    assert finding is not None
    conn.execute("update ballot_items set title = 'Renamed Item'")  # changes the evidence

    _run(conn, tmp_path)

    assert status(conn, finding) == "verified"
    latest = conn.execute(
        "select disclosure_check_id from disclosure_finding_events where finding_id = %s "
        "order by id desc limit 1",
        (finding,),
    ).fetchone()
    assert latest == (row,)
    replaced = conn.execute(
        "select id from disclosure_checks where check_id = 'vote_required_stated' and "
        "superseded_at is null and evidence like '%%Renamed Item%%' order by id limit 1"
    ).fetchone()
    assert replaced is not None and replaced[0] in {p.id for p in pending(conn)}


def test_meets_resolves_and_a_new_miss_reverifies(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)
    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    finding = finding_for(conn, row)
    assert finding is not None

    conn.execute("update ballot_items set vote_standard_text = 'A majority of votes cast.'")
    _run(conn, tmp_path)
    assert status(conn, finding) == "resolved"

    conn.execute("update ballot_items set vote_standard_text = null")
    _run(conn, tmp_path)
    assert status(conn, finding) == "resolved"  # unconfirmed: stays resolved
    again = conn.execute(
        "select dc.id from disclosure_checks dc join disclosure_findings f "
        "on f.check_id = dc.check_id and f.ballot_item_id = dc.ballot_item_id "
        "where f.id = %s and dc.superseded_at is null",
        (finding,),
    ).fetchone()
    assert again is not None
    decide(conn, again[0], "confirmed", "quinn", "removed again")

    assert _statuses(conn, finding) == ["verified", "resolved", "verified"]


def test_dispute_lifecycle(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)
    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    finding = finding_for(conn, row)
    assert finding is not None

    first = open_dispute(conn, finding, "company", "Stated on page 90", "quinn")
    assert status(conn, finding) == "disputed"
    close_dispute(conn, first, "upheld", "quinn", "Page 90 describes quorum, not the standard")
    assert status(conn, finding) == "verified"
    with pytest.raises(FindingError, match="closed"):
        close_dispute(conn, first, "upheld", "quinn", "again")

    second = open_dispute(conn, finding, "public", "See the Q&A", "quinn")
    close_dispute(conn, second, "withdrawn", "quinn", "The Q&A states it")
    assert status(conn, finding) == "withdrawn"
    assert review_state(conn, row) == "dismissed"


def test_dispute_survives_row_replacement(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)
    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    finding = finding_for(conn, row)
    assert finding is not None
    dispute = open_dispute(conn, finding, "company", "We disagree", "quinn")
    conn.execute("update ballot_items set title = 'Renamed Item'")
    _run(conn, tmp_path)

    close_dispute(conn, dispute, "withdrawn", "quinn", "Our check was wrong")

    assert status(conn, finding) == "withdrawn"
    assert review_state(conn, row) == "dismissed"


def test_disputes_need_a_live_public_finding(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)
    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    decide(conn, row, "dismissed", "quinn", "found it")
    finding = finding_for(conn, row)
    assert finding is not None

    with pytest.raises(FindingError, match="withdrawn"):
        open_dispute(conn, finding, "company", "x", "quinn")
    with pytest.raises(FindingError, match="raised_by"):
        open_dispute(conn, finding, "lawyer", "x", "quinn")


def test_edges(conn: psycopg.Connection, tmp_path: Path) -> None:
    from openboardroom.quality.findings import on_decision

    _seed(conn, tmp_path)
    row = _miss(conn)
    with pytest.raises(FindingError, match="no finding"):
        status(conn, 999_999)
    passing = conn.execute(
        "select id from disclosure_checks where outcome = 'meets' order by id limit 1"
    ).fetchone()
    assert passing is not None
    on_decision(conn, passing[0], "confirmed", "quinn", "r")  # not a miss: no finding
    assert finding_for(conn, passing[0]) is None

    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    decide(conn, row, "confirmed", "quinn", "still none")  # same row: no second event
    finding = finding_for(conn, row)
    assert finding is not None and _statuses(conn, finding) == ["verified"]

    with pytest.raises(FindingError, match="summary"):
        open_dispute(conn, finding, "company", " ", "quinn")
    dispute = open_dispute(conn, finding, "company", "We state it", "quinn")
    with pytest.raises(FindingError, match="reason"):
        close_dispute(conn, dispute, "upheld", "quinn", " ")
    with pytest.raises(FindingError, match="no dispute"):
        close_dispute(conn, 999_999, "upheld", "quinn", "r")

    # The company corrects it while the dispute is open: resolved, and upholding
    # the dispute afterwards doesn't undo that.
    conn.execute("update ballot_items set vote_standard_text = 'A majority of votes cast.'")
    _run(conn, tmp_path)
    assert status(conn, finding) == "resolved"
    _run(conn, tmp_path)  # meets again while resolved: no new event
    close_dispute(conn, dispute, "upheld", "quinn", "Our finding was right at the time")
    assert _statuses(conn, finding) == ["verified", "disputed", "resolved"]


# --- Final-review fixes -------------------------------------------------------------


def test_upholding_a_dispute_on_a_resolved_finding_keeps_it_resolved(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)
    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    finding = finding_for(conn, row)
    assert finding is not None
    conn.execute("update ballot_items set vote_standard_text = 'A majority of votes cast.'")
    _run(conn, tmp_path)
    assert status(conn, finding) == "resolved"

    dispute = open_dispute(conn, finding, "company", "Please remove it; we fixed it", "quinn")
    close_dispute(conn, dispute, "upheld", "quinn", "The finding was right at the time")

    assert status(conn, finding) == "resolved"


def test_dismissing_a_replacement_row_leaves_the_finding(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)
    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    finding = finding_for(conn, row)
    assert finding is not None
    conn.execute("update ballot_items set title = 'Renamed Item'")
    _run(conn, tmp_path)
    replacement = next(p.id for p in pending(conn) if "Renamed Item" in p.evidence)

    decide(conn, replacement, "dismissed", "quinn", "a rewording, not a new finding")

    assert status(conn, finding) == "verified"


def test_dismissing_the_confirmed_row_withdraws(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)
    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    decide(conn, row, "dismissed", "quinn", "found on page 90")
    finding = finding_for(conn, row)
    assert finding is not None and status(conn, finding) == "withdrawn"


def test_a_confirmation_during_a_dispute_is_kept(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    row = _miss(conn)
    decide(conn, row, "confirmed", "quinn", "none in the proxy")
    finding = finding_for(conn, row)
    assert finding is not None
    dispute = open_dispute(conn, finding, "company", "We disagree", "quinn")
    conn.execute("update ballot_items set title = 'Renamed Item'")
    _run(conn, tmp_path)
    replacement = next(p.id for p in pending(conn) if "Renamed Item" in p.evidence)
    decide(conn, replacement, "confirmed", "quinn", "still none")

    close_dispute(conn, dispute, "upheld", "quinn", "Still missing")
    latest = conn.execute(
        "select disclosure_check_id from disclosure_finding_events where finding_id = %s "
        "order by id desc limit 1",
        (finding,),
    ).fetchone()
    assert latest == (replacement,)  # the evidence a person checked most recently

    second = open_dispute(conn, finding, "company", "Again", "quinn")
    close_dispute(conn, second, "withdrawn", "quinn", "Our check was wrong")
    assert review_state(conn, replacement) == "dismissed"
    assert review_state(conn, row) == "dismissed"
