"""Tests for recording and resolving data-quality notes (BR-34)."""

import psycopg
from review_seed import seed_filing

from openboardroom.quality.notes import open_missing, record_note, resolve_missing


def _ids(conn: psycopg.Connection) -> tuple[int, int, int]:
    seeded = seed_filing(conn)
    row = conn.execute(
        "select f.company_id, m.id from filings f join meetings m on m.proxy_filing_id = f.id "
        "where f.id = %s",
        (seeded.filing_id,),
    ).fetchone()
    assert row is not None
    return row[0], seeded.filing_id, row[1]


def test_record_note_is_idempotent(conn: psycopg.Connection) -> None:
    company_id, filing_id, _ = _ids(conn)

    first = record_note(conn, "results_untagged", company_id, "tag 5.02", filing_id=filing_id)
    second = record_note(conn, "results_untagged", company_id, "tag 5.02", filing_id=filing_id)

    assert (first, second) == (True, False)
    assert conn.execute("select count(*) from data_quality_notes").fetchone() == (1,)


def test_resolve_missing(conn: psycopg.Connection) -> None:
    company_id, _, meeting_id = _ids(conn)
    record_note(conn, "results_missing", company_id, "searched 2026-04-14..2026-04-28",
                meeting_id=meeting_id)  # fmt: skip
    assert open_missing(conn) == {meeting_id}

    assert resolve_missing(conn, meeting_id) == 1

    assert open_missing(conn) == set()
    assert conn.execute(
        "select resolved_at is not null from data_quality_notes where meeting_id = %s",
        (meeting_id,),
    ).fetchone() == (True,)
    assert resolve_missing(conn, meeting_id) == 0
