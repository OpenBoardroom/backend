"""Seed helpers shared by the review dashboard tests."""

from datetime import UTC, datetime

import psycopg
from review_seed import add_supplement

from openboardroom.extract.supplement import Supplement, write_changes

NOMINEE_QUOTE = "the board has nominated a new director in place of a nominee who withdrew"


def add_nominee_change(
    conn: psycopg.Connection,
    proxy_filing_id: int,
    supplement_accession: str,
    nominees: tuple[str, ...] = ("Ann Lee", "Cy Diaz"),
) -> int:
    """Give the proxy's meeting one pending nominee change from a new supplement; return its id.

    The same proposal twice is written once (spec §7.1), so give each change its own nominees.
    """
    supp_id = add_supplement(conn, supplement_accession, "2026-01-20")
    meeting = conn.execute(
        "select id from meetings where proxy_filing_id = %s", (proxy_filing_id,)
    ).fetchone()
    run = conn.execute(
        "insert into extraction_runs (filing_id, kind, status) "
        "values (%s, 'supplement', 'succeeded') returning id",
        (supp_id,),
    ).fetchone()
    assert meeting is not None and run is not None
    change = {
        "type": "change_nominees", "number": 1, "part": "", "recommendation": None,
        "nominees": list(nominees), "field": None, "value": "", "item": None,
        "source_quote": NOMINEE_QUOTE,
    }  # fmt: skip
    write_changes(
        conn,
        Supplement(supp_id, supplement_accession, meeting[0]),
        run[0],
        [change],
        datetime(2026, 11, 25, tzinfo=UTC),
    )
    row = conn.execute(
        "select max(id) from pending_changes where meeting_id = %s", (meeting[0],)
    ).fetchone()
    assert row is not None
    return row[0]


def approve_all(conn: psycopg.Connection, item_id: int) -> None:
    """Mark every text of an item approved, without recording reviews (test setup only)."""
    conn.execute(
        "update item_texts set review_status = 'approved' where ballot_item_id = %s", (item_id,)
    )
