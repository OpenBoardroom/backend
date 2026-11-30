"""Tests for the public-findings tables (BR-35 part C)."""

import psycopg
import pytest
from psycopg import sql
from review_seed import seed_filing


def _ids(conn: psycopg.Connection) -> tuple[int, int]:
    seeded = seed_filing(conn)
    row = conn.execute(
        "select f.company_id, m.id from filings f join meetings m on m.proxy_filing_id = f.id "
        "where f.id = %s",
        (seeded.filing_id,),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def _finding(conn: psycopg.Connection) -> int:
    company_id, meeting_id = _ids(conn)
    row = conn.execute(
        "insert into disclosure_findings (check_id, tier, season, company_id, meeting_id) "
        "values ('results_filed', 'required', 2026, %s, %s) returning id",
        (company_id, meeting_id),
    ).fetchone()
    assert row is not None
    return row[0]


def test_one_finding_per_check_and_subject(conn: psycopg.Connection) -> None:
    _finding(conn)
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(
            "insert into disclosure_findings (check_id, tier, season, company_id, meeting_id) "
            "select check_id, tier, season, company_id, meeting_id from disclosure_findings"
        )


def test_withdrawn_event_needs_a_reason(conn: psycopg.Connection) -> None:
    finding = _finding(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "insert into disclosure_finding_events (finding_id, status, actor) "
            "values (%s, 'withdrawn', 'quinn')",
            (finding,),
        )


def test_dispute_outcome_and_close_go_together(conn: psycopg.Connection) -> None:
    finding = _finding(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "insert into disclosure_disputes (finding_id, raised_by, summary, outcome) "
            "values (%s, 'company', 'the vote standard is on page 90', 'upheld')",
            (finding,),
        )


@pytest.mark.parametrize(
    "table",
    ["disclosure_findings", "disclosure_finding_events", "disclosure_disputes",
     "disclosure_reports", "disclosure_check_definitions"],
)  # fmt: skip
def test_web_ro_reads_no_finding_table(role_urls: dict[str, str], table: str) -> None:
    with (
        psycopg.connect(role_urls["web_ro"]) as web,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        web.execute(sql.SQL("select count(*) from {}").format(sql.Identifier(table)))
