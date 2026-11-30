"""Tests for the public views of vote-disclosure findings (BR-35 part C; ADR-0004).

Rows are seeded through the pipeline's own code as the superuser, then read as
web_ro in the same transaction, as the frontend would.
"""

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import psycopg
import pytest
from review_seed import add_8k, seed_filing

from openboardroom.quality.findings import close_dispute, finding_for, open_dispute
from openboardroom.quality.run import run_checks
from openboardroom.quality.store import decide

TODAY = date(2026, 11, 30)


@pytest.fixture
def admin_conn(pg_url: str) -> Iterator[psycopg.Connection]:
    connection = psycopg.connect(pg_url)
    try:
        yield connection
    finally:
        connection.rollback()
        connection.close()


def _seed(conn: psycopg.Connection, tmp_path: Path) -> None:
    seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=date(2026, 2, 24))
    conn.execute(
        "update ballot_items set published_at = now(), vote_standard_text = null, "
        "vote_base = 'votes_cast', vote_threshold_pct = 50"
    )
    add_8k(conn, "0001140361-26-006577", "2026-02-25")
    run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")


def _misses(conn: psycopg.Connection, check_id: str) -> list[int]:
    return [r for (r,) in conn.execute(
        "select id from disclosure_checks where check_id = %s and outcome = 'misses' "
        "and superseded_at is null order by id", (check_id,)
    ).fetchall()]  # fmt: skip


def _as_web(conn: psycopg.Connection) -> None:
    conn.execute("set local role web_ro")


def test_unverified_results_never_named(admin_conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(admin_conn, tmp_path)
    first, _ = _misses(admin_conn, "vote_required_stated")
    decide(admin_conn, first, "dismissed", "quinn", "stated elsewhere")  # never confirmed

    _as_web(admin_conn)

    assert admin_conn.execute("select count(*) from published_disclosure_findings").fetchone() == (
        0,
    )


def test_findings_view_shows_status_and_confirmed_evidence(
    admin_conn: psycopg.Connection, tmp_path: Path
) -> None:
    _seed(admin_conn, tmp_path)
    one, two = _misses(admin_conn, "vote_required_stated")
    for row in (one, two):
        decide(admin_conn, row, "confirmed", "quinn", "none in the proxy")
    withdrawn_row = _misses(admin_conn, "vote_counting_stated")
    if withdrawn_row:
        decide(admin_conn, withdrawn_row[0], "confirmed", "quinn", "none")
        decide(admin_conn, withdrawn_row[0], "dismissed", "quinn", "found in the proxy")
    disputed = finding_for(admin_conn, two)
    assert disputed is not None
    open_dispute(admin_conn, disputed, "company", "We state it on page 90", "quinn")
    admin_conn.execute(
        "update ballot_items set vote_standard_text = 'A majority of votes cast.' "
        "where number = '1'"
    )
    run_checks(admin_conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")

    _as_web(admin_conn)
    rows = admin_conn.execute(
        "select check_id, subject_label, status, status_reason, evidence, resolution_evidence "
        "from published_disclosure_findings order by finding_id"
    ).fetchall()

    by_status = {r[2]: r for r in rows}
    assert by_status["resolved"][1] == "item 1"
    assert by_status["resolved"][4].startswith("No vote standard stated for item 1")
    assert by_status["resolved"][5] == "Vote standard stated for item 1"
    assert by_status["disputed"][3] == "We state it on page 90"
    if withdrawn_row:
        assert by_status["withdrawn"][3] == "found in the proxy"
    history = admin_conn.execute(
        "select status from published_disclosure_finding_events where finding_id = %s "
        "order by at, status",
        (disputed,),
    ).fetchall()
    assert [s for (s,) in history] == ["disputed", "verified"]


def test_counts_partition_sums(admin_conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(admin_conn, tmp_path)
    first, second = _misses(admin_conn, "vote_required_stated")
    decide(admin_conn, first, "confirmed", "quinn", "none")
    decide(admin_conn, second, "dismissed", "quinn", "stated")
    _as_web(admin_conn)

    rows = admin_conn.execute(
        "select check_id, subjects, meets, not_applicable, awaiting_review, dismissed, verified, "
        "disputed from published_disclosure_counts where season = 2026"
    ).fetchall()

    assert rows
    for check_id, subjects, *parts in rows:
        assert sum(parts) == subjects, check_id
    required = next(r for r in rows if r[0] == "vote_required_stated")
    assert (required[5], required[6]) == (1, 1)  # one dismissed, one verified


def test_counts_offer_no_company_columns(admin_conn: psycopg.Connection) -> None:
    _as_web(admin_conn)
    columns = [d.name for d in admin_conn.execute(
        "select * from published_disclosure_counts limit 0").description or []]  # fmt: skip
    assert "ticker" not in columns and "company_id" not in columns


def test_definitions_follow_the_registry(admin_conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(admin_conn, tmp_path)
    _as_web(admin_conn)

    rows = admin_conn.execute(
        "select check_id, tier, phase, basis from published_disclosure_checks order by check_id"
    ).fetchall()

    assert len(rows) == 11
    by_id = {r[0]: r for r in rows}
    assert by_id["vote_required_stated"][1:3] == ("required", "proxy")
    assert by_id["results_timely"][1:3] == ("required", "results")
    assert all(r[3] for r in rows)


def test_dispute_closed_withdrawn_shows_withdrawn(
    admin_conn: psycopg.Connection, tmp_path: Path
) -> None:
    _seed(admin_conn, tmp_path)
    row = _misses(admin_conn, "vote_required_stated")[0]
    decide(admin_conn, row, "confirmed", "quinn", "none")
    finding = finding_for(admin_conn, row)
    assert finding is not None
    dispute = open_dispute(admin_conn, finding, "company", "Stated on page 4", "quinn")
    close_dispute(admin_conn, dispute, "withdrawn", "quinn", "It is stated on page 4")
    _as_web(admin_conn)

    assert admin_conn.execute(
        "select status, status_reason from published_disclosure_findings where finding_id = %s",
        (finding,),
    ).fetchone() == ("withdrawn", "It is stated on page 4")
