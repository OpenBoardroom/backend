"""Tests for the vote-disclosure check tables (BR-35)."""

import psycopg
import pytest
from psycopg import sql
from review_seed import seed_filing


def _ids(conn: psycopg.Connection) -> tuple[int, int, int]:
    seeded = seed_filing(conn)
    row = conn.execute(
        "select f.company_id, m.id from filings f join meetings m on m.proxy_filing_id = f.id "
        "where f.id = %s",
        (seeded.filing_id,),
    ).fetchone()
    assert row is not None
    return row[0], seeded.filing_id, row[1]


INSERT = (
    "insert into disclosure_checks (check_id, tier, season, company_id, meeting_id, filing_id, "
    "outcome, evidence) values ('results_timely', 'required', 2026, %s, %s, %s, 'meets', 'e') "
    "returning id"
)


def test_one_subject_per_check_row(conn: psycopg.Connection) -> None:
    company_id, filing_id, meeting_id = _ids(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(INSERT, (company_id, meeting_id, filing_id))


def test_one_live_row_per_check_and_subject(conn: psycopg.Connection) -> None:
    company_id, _, meeting_id = _ids(conn)
    row = conn.execute(INSERT, (company_id, meeting_id, None)).fetchone()
    assert row is not None
    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        conn.execute(INSERT, (company_id, meeting_id, None))
    conn.execute("update disclosure_checks set superseded_at = now() where id = %s", (row[0],))
    conn.execute(INSERT, (company_id, meeting_id, None))


def test_review_needs_a_reason(conn: psycopg.Connection) -> None:
    company_id, _, meeting_id = _ids(conn)
    row = conn.execute(INSERT, (company_id, meeting_id, None)).fetchone()
    assert row is not None
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "insert into disclosure_check_reviews "
            "(disclosure_check_id, decision, reviewer, reason) "
            "values (%s, 'confirmed', 'quinn', '')",
            (row[0],),
        )


@pytest.mark.parametrize("table", ["disclosure_checks", "disclosure_check_reviews"])
def test_web_ro_reads_neither_table(role_urls: dict[str, str], table: str) -> None:
    with (
        psycopg.connect(role_urls["web_ro"]) as web,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        web.execute(sql.SQL("select count(*) from {}").format(sql.Identifier(table)))
