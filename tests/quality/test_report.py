"""Tests for the season report: tallies with no per-company score (BR-35)."""

import io
from datetime import date
from pathlib import Path

import psycopg
from review_seed import add_8k, seed_filing

from openboardroom.companies import sync_companies
from openboardroom.quality.report import Tally, TallyRow, render, tally
from openboardroom.quality.run import run_checks
from openboardroom.quality.store import decide, pending

TODAY = date(2026, 11, 30)
HEADER = "cik,ticker,name,index,start_date,end_date,dates_approximate\n"


def _seed(conn: psycopg.Connection, tmp_path: Path) -> None:
    path = tmp_path / "companies.csv"
    path.write_text(
        HEADER
        + "0000320193,AAPL,Apple Inc.,sp100,2026-01-01,,false\n"
        + "0000000001,OOS,Out Of Scope Inc.,sp100,2026-01-01,,false\n"
    )
    sync_companies(conn, path)
    seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=date(2026, 2, 24))
    seed_filing(conn, "0000000001-26-000001", stage="out_of_scope", meeting_date=None,
                cik="0000000001", ticker="OOS")  # fmt: skip
    conn.execute("update ballot_items set published_at = now(), vote_standard_text = null")
    add_8k(conn, "0001140361-26-006577", "2026-02-25")
    run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")


def _row(result: Tally, check_id: str) -> TallyRow:
    return next(r for r in result.rows if r.check_id == check_id)


def test_tally_counts_only_confirmed_misses(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    misses = [p for p in pending(conn, 2026) if p.check_id == "vote_required_stated"]
    assert len(misses) == 2
    decide(conn, misses[0].id, "confirmed", "quinn", "not in the proxy")
    decide(conn, misses[1].id, "dismissed", "quinn", "in the voting section")

    row = _row(tally(conn, 2026, TODAY), "vote_required_stated")

    assert (row.subjects, row.companies, row.confirmed_misses, row.pending) == (2, 1, 1, 0)


def test_not_checked_stays_out_of_denominators(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)

    result = tally(conn, 2026, TODAY)

    assert result.not_checked == [("OOS", "proxy out of scope")]
    assert all(r.companies == 1 for r in result.rows)


def test_report_has_no_score(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    out = io.StringIO()

    render(tally(conn, 2026, TODAY), out, by_company=True, conn=conn, season=2026)

    text = out.getvalue()
    assert "Required disclosures" in text and "Filing practices" in text
    assert "AAPL" in text and "vote_required_stated" in text
    assert "Not checked: OOS (proxy out of scope)" in text
    for banned in ("%", "score", "total", "rank"):
        assert banned not in text.lower(), banned


def test_only_confirmed_misses_count(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    conn.execute(
        "insert into disclosure_check_reviews (disclosure_check_id, decision, reviewer, reason) "
        "select id, 'confirmed', 'quinn', 'legacy' from disclosure_checks "
        "where check_id = 'results_tagged' and outcome = 'unclear'"
    )
    assert _row(tally(conn, 2026, TODAY), "results_tagged").confirmed_misses == 0


def test_report_lists_upcoming_meetings(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn, tmp_path)
    seed_filing(conn, "0000320193-26-000009", stage="published", meeting_date=date(2026, 12, 20))
    conn.execute("update ballot_items set published_at = now()")
    run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")
    out = io.StringIO()

    render(tally(conn, 2026, TODAY), out)

    assert "Upcoming meetings checked on their proxies: AAPL (2026-12-20)" in out.getvalue()
