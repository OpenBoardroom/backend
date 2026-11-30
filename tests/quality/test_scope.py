"""Tests for the season's scope and the meeting-to-results-filing link (BR-35)."""

from datetime import date
from pathlib import Path

import psycopg
from review_seed import add_8k, seed_filing

from openboardroom.companies import sync_companies
from openboardroom.quality import scope

TODAY = date(2026, 11, 30)
HEADER = "cik,ticker,name,index,start_date,end_date,dates_approximate\n"


def _meeting(conn: psycopg.Connection, accession: str, day: date) -> int:
    seeded = seed_filing(conn, accession, stage="published", meeting_date=day)
    conn.execute(
        "update ballot_items set published_at = now() where meeting_id = "
        "(select id from meetings where proxy_filing_id = %s)",
        (seeded.filing_id,),
    )
    row = conn.execute(
        "select id from meetings where proxy_filing_id = %s", (seeded.filing_id,)
    ).fetchone()
    assert row is not None
    return row[0]


def test_scope_takes_held_meetings_and_published_items(conn: psycopg.Connection) -> None:
    held = _meeting(conn, "0000320193-26-000001", date(2026, 3, 1))
    _meeting(conn, "0000320193-26-000002", date(2026, 12, 20))
    conn.execute(
        "update ballot_items set published_at = null where id = "
        "(select min(id) from ballot_items where meeting_id = %s)",
        (held,),
    )

    assert [m.meeting_id for m in scope.meetings(conn, 2026, TODAY)] == [held]
    items = scope.items(conn, 2026, TODAY)
    assert items and all(i.meeting_id == held for i in items)
    total = conn.execute(
        "select count(*) from ballot_items where meeting_id = %s", (held,)
    ).fetchone()
    assert total is not None and len(items) == total[0] - 1


def test_link_prefers_vote_results_then_date(conn: psycopg.Connection) -> None:
    meeting_id = _meeting(conn, "0000320193-26-000001", date(2026, 3, 1))
    [meeting] = scope.meetings(conn, 2026, TODAY)

    assert scope.first_results_filing(conn, meeting) is None
    early = add_8k(conn, "0000320193-26-000101", "2026-03-04")
    found = scope.first_results_filing(conn, meeting)
    assert found is not None and found.filing_id == early and not found.competing

    late = add_8k(conn, "0000320193-26-000102", "2026-04-15")
    item = conn.execute(
        "select min(id) from ballot_items where meeting_id = %s", (meeting_id,)
    ).fetchone()
    assert item is not None
    conn.execute(
        "insert into vote_results (ballot_item_id, votes_for, outcome, source_filing_id) "
        "values (%s, 1, 'passed', %s)",
        (item[0], late),
    )
    found = scope.first_results_filing(conn, meeting)
    assert found is not None and found.filing_id == late


def test_a_filing_in_two_meetings_windows_competes(conn: psycopg.Connection) -> None:
    _meeting(conn, "0000320193-26-000001", date(2026, 3, 1))
    _meeting(conn, "0000320193-26-000002", date(2026, 3, 20))
    add_8k(conn, "0000320193-26-000101", "2026-03-25")

    first = scope.meetings(conn, 2026, TODAY)[0]
    found = scope.first_results_filing(conn, first)

    assert found is not None and found.competing


def test_not_checked_reasons(conn: psycopg.Connection, tmp_path: Path) -> None:
    path = tmp_path / "companies.csv"
    path.write_text(
        HEADER
        + "0000000001,OOS,Out Of Scope Inc.,sp100,2026-01-01,,false\n"
        + "0000000002,NOP,No Proxy Inc.,sp100,2026-01-01,,false\n"
        + "0000000003,LAT,Later Inc.,sp100,2026-01-01,,false\n"
        + "0000000004,NEX,Not Extracted Inc.,sp100,2026-01-01,,false\n"
        + "0000000005,HLD,Held Inc.,sp100,2026-01-01,,false\n"
    )
    sync_companies(conn, path)
    seed_filing(conn, "0000000001-26-000001", stage="out_of_scope", meeting_date=None,
                cik="0000000001", ticker="OOS")  # fmt: skip
    seed_filing(conn, "0000000003-26-000001", stage="published",
                meeting_date=date(2026, 12, 20), cik="0000000003", ticker="LAT")  # fmt: skip
    seed_filing(conn, "0000000004-26-000001", stage="fetched", meeting_date=None,
                cik="0000000004", ticker="NEX")  # fmt: skip
    seed_filing(conn, "0000000005-26-000001", stage="published",
                meeting_date=date(2026, 3, 1), cik="0000000005", ticker="HLD")  # fmt: skip

    # LAT's meeting is upcoming: it is checked on its proxy, so it's not listed.
    assert scope.not_checked(conn, 2026, TODAY) == [
        ("NEX", "proxy not extracted"),
        ("NOP", "no proxy discovered yet"),  # 2026 is still open on TODAY
        ("OOS", "proxy out of scope"),
    ]


def test_results_filings_lists_each_filing_once(conn: psycopg.Connection) -> None:
    _meeting(conn, "0000320193-26-000001", date(2026, 3, 1))
    _meeting(conn, "0000320193-26-000002", date(2026, 3, 10))
    shared = add_8k(conn, "0000320193-26-000101", "2026-03-12")

    filings = scope.results_filings(conn, 2026, TODAY)

    assert [f.filing_id for f in filings] == [shared]


def test_upcoming_meetings_are_in_scope_for_proxy_checks(conn: psycopg.Connection) -> None:
    held = _meeting(conn, "0000320193-26-000001", date(2026, 3, 1))
    upcoming = _meeting(conn, "0000320193-26-000002", date(2026, 12, 20))

    assert [m.meeting_id for m in scope.meetings(conn, 2026, TODAY)] == [held]
    assert [m.meeting_id for m in scope.meetings(conn, 2026, TODAY, held_only=False)] == [
        held, upcoming,
    ]  # fmt: skip
    assert {i.meeting_id for i in scope.items(conn, 2026, TODAY, held_only=False)} == {
        held, upcoming,
    }  # fmt: skip


def test_not_checked_in_a_season_still_open(conn: psycopg.Connection, tmp_path: Path) -> None:
    path = tmp_path / "companies.csv"
    path.write_text(
        HEADER
        + "0000000006,DEC,December Inc.,sp100,2026-01-01,,false\n"
        + "0000000007,NOP,No Proxy Inc.,sp100,2026-01-01,,false\n"
    )
    sync_companies(conn, path)
    # A proxy filed in the fall for a December 2026 meeting belongs to 2026, not 2027.
    seed_filing(conn, "0000000006-26-000001", stage="published", filed_at="2026-10-20",
                meeting_date=date(2026, 12, 10), cik="0000000006", ticker="DEC")  # fmt: skip

    assert scope.not_checked(conn, 2027, TODAY) == [
        ("DEC", "no proxy discovered yet"),
        ("NOP", "no proxy discovered yet"),
    ]
