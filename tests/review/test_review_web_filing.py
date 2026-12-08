"""Tests for fact fixes, supplement changes and filing decisions from the dashboard (BR-71)."""

import psycopg
from review_seed import seed_filing
from review_web_client import REVIEWER, error_of, get, location, post, text
from review_web_seed import add_nominee_change, approve_all

ACC = "0000320193-26-000001"
NEXT = "0000320193-26-000002"
SUPP = "0000320193-26-000101"


def _title(conn: psycopg.Connection, item_id: int) -> str:
    row = conn.execute("select title from ballot_items where id = %s", (item_id,)).fetchone()
    assert row is not None
    return row[0]


def _stage(conn: psycopg.Connection, accession: str) -> str:
    row = conn.execute("select stage from filings where accession = %s", (accession,)).fetchone()
    assert row is not None
    return row[0]


def test_fix_item_changes_field_and_stays_on_item(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    at = f"/filing/{ACC}/item/{item}"

    response = post(
        conn,
        f"/item/{item}/fix",
        {"at": at, "field": "title", "value": "Report on Water Risk", "reason": "typo"},
    )

    assert location(response) == at
    assert _title(conn, item) == "Report on Water Risk"


def test_fix_rejects_unknown_field(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    at = f"/filing/{ACC}/item/{item}"

    response = post(
        conn, f"/item/{item}/fix", {"at": at, "field": "id", "value": "1", "reason": "x"}
    )

    assert "can't be fixed" in (error_of(response) or "")
    assert _title(conn, item) == "Report on Water Use"


def test_fix_meeting_changes_field(conn: psycopg.Connection) -> None:
    seed_filing(conn, ACC, stage="in_review")
    at = f"/filing/{ACC}/decide"

    response = post(
        conn,
        f"/filing/{ACC}/fix-meeting",
        {"at": at, "field": "format", "value": "hybrid", "reason": "proxy p. 2"},
    )

    assert error_of(response) is None
    row = conn.execute("select format from meetings").fetchone()
    assert row == ("hybrid",)


def test_apply_and_reject_change_then_walk_moves_on(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    for item_id in seeded.item_ids:
        approve_all(conn, item_id)
    applied = add_nominee_change(conn, seeded.filing_id, SUPP)
    rejected = add_nominee_change(
        conn, seeded.filing_id, "0000320193-26-000102", ("Ann Lee", "Di Ng")
    )
    later = seed_filing(conn, NEXT, filed_at="2026-01-11").item_ids[0]
    at = f"/filing/{ACC}/changes"

    page = text(get(conn, at))
    assert f'action="/change/{applied}/apply"' in page
    assert f'action="/change/{rejected}/reject"' in page

    first = post(conn, f"/change/{applied}/apply", {"at": at, "reason": "supplement p. 1"})
    second = post(conn, f"/change/{rejected}/reject", {"at": at, "reason": "duplicate"})

    assert location(first) == at
    assert location(second) == f"/filing/{NEXT}/item/{later}"
    statuses = conn.execute("select status from pending_changes order by id").fetchall()
    assert statuses == [("applied",), ("rejected",)]


def test_decide_page_lists_every_items_facts_even_when_all_texts_approved(
    conn: psycopg.Connection,
) -> None:
    seeded = seed_filing(conn, ACC, stage="in_review")
    for item_id in seeded.item_ids:
        approve_all(conn, item_id)

    page = text(get(conn, f"/filing/{ACC}/decide"))

    assert "Election of Directors" in page and "Report on Water Use" in page
    assert "A Fund" in page
    for item_id in seeded.item_ids:
        assert f'action="/item/{item_id}/fix"' in page
    assert f'action="/filing/{ACC}/fix-meeting"' in page
    assert f'action="/filing/{ACC}/clear"' in page
    assert f'action="/filing/{ACC}/requeue"' in page
    assert "Keep in review" in page


def test_clear_moves_filing_out_of_review_and_redirects_to_next_filing(
    conn: psycopg.Connection,
) -> None:
    seeded = seed_filing(conn, ACC, stage="in_review")
    for item_id in seeded.item_ids:
        approve_all(conn, item_id)
    later = seed_filing(conn, NEXT, filed_at="2026-01-11").item_ids[0]

    response = post(conn, f"/filing/{ACC}/clear", {"at": f"/filing/{ACC}/decide", "reason": "ok"})

    assert location(response) == f"/filing/{NEXT}/item/{later}"
    assert _stage(conn, ACC) == "checked"


def test_requeue_records_reason(conn: psycopg.Connection) -> None:
    seed_filing(conn, ACC, stage="in_review")

    response = post(
        conn, f"/filing/{ACC}/requeue", {"at": f"/filing/{ACC}/decide", "reason": "wrong ballot"}
    )

    assert error_of(response) is None
    assert _stage(conn, ACC) == "fetched"
    row = conn.execute("select decision, reason, reviewer from reviews").fetchone()
    assert row == ("requeue", "wrong ballot", REVIEWER)


def test_clear_needs_reason(conn: psycopg.Connection) -> None:
    seed_filing(conn, ACC, stage="in_review")

    response = post(conn, f"/filing/{ACC}/clear", {"at": f"/filing/{ACC}/decide", "reason": ""})

    assert error_of(response)
    assert _stage(conn, ACC) == "in_review"
