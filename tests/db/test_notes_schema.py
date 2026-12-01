"""Tests for the 8-K/A form and the internal data-quality notes table (BR-34)."""

import psycopg
import pytest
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


def _insert_filing(conn: psycopg.Connection, form: str) -> None:
    company = conn.execute("select id from companies limit 1").fetchone()
    assert company is not None
    conn.execute(
        "insert into filings (accession, company_id, cik, form, filed_at, source_url) "
        "values ('0001193125-26-161599', %s, '0000320193', %s, '2026-04-17', 'https://x')",
        (company[0], form),
    )


def test_filings_accept_8k_amendment(conn: psycopg.Connection) -> None:
    seed_filing(conn)
    _insert_filing(conn, "8-K/A")
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_filing(conn, "S-1")  # 10-Q and 10-K are allowed since BR-45


def test_notes_unique_per_kind_and_subject(conn: psycopg.Connection) -> None:
    company_id, filing_id, _ = _ids(conn)
    insert = (
        "insert into data_quality_notes (kind, company_id, filing_id, evidence) "
        "values ('results_untagged', %s, %s, 'tag 5.02')"
    )
    conn.execute(insert, (company_id, filing_id))
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(insert, (company_id, filing_id))


def test_missing_note_needs_a_meeting_not_a_filing(conn: psycopg.Connection) -> None:
    company_id, filing_id, meeting_id = _ids(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "insert into data_quality_notes (kind, company_id, filing_id, meeting_id, evidence) "
            "values ('results_missing', %s, %s, %s, 'searched')",
            (company_id, filing_id, meeting_id),
        )


def test_web_ro_cannot_read_notes(role_urls: dict[str, str]) -> None:
    with (
        psycopg.connect(role_urls["web_ro"]) as web,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        web.execute("select count(*) from data_quality_notes")
