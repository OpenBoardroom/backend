"""Tests for reviewing 8-K results: show, clear, and requeue (spec §6.5)."""

import json
from typing import Any

import psycopg
import pytest
from results_fixtures import ACCESSION, apple, seed_apple
from review_seed import add_8k

from openboardroom.review import render, store
from openboardroom.review.store import ReviewError


def _eight_k_in_review(
    conn: psycopg.Connection,
    failed: tuple[str, str] = ("consistency", "item 1: x"),
    read: dict[str, Any] | None = None,
) -> int:
    seed_apple(conn)
    filing_id = add_8k(conn, ACCESSION, "2026-02-24", stage="in_review")
    run = conn.execute(
        "insert into extraction_runs (filing_id, kind, status, output, prompt_version) "
        "values (%s, 'reconcile', 'succeeded', %s, '1') returning id",
        (filing_id, json.dumps(read or apple())),
    ).fetchone()
    assert run is not None
    conn.execute(
        "insert into check_results (extraction_run_id, check_name, passed, detail) "
        "values (%s, %s, false, %s)",
        (run[0], *failed),
    )
    return filing_id


def _results(conn: psycopg.Connection) -> int:
    row = conn.execute("select count(*) from vote_results").fetchone()
    assert row is not None
    return row[0]


def test_queue_and_show_an_8k_in_review(conn: psycopg.Connection) -> None:
    _eight_k_in_review(conn)

    assert ACCESSION in [q.accession for q in store.queue(conn)]
    view = store.load(conn, ACCESSION)
    assert view is not None
    assert view.failed_checks == [("consistency", "item 1: x")]
    text = render.filing(view)
    assert "Results read from the 8-K (meeting 2026-02-24):" in text
    assert "item 2: passed · for 11794611709, against 202435745, abstain 28621018" in text
    assert "item 1, Wanda Austin: elected · for 9077916399" in text


def test_clear_8k_writes_its_matched_results(conn: psycopg.Connection) -> None:
    _eight_k_in_review(conn, ("consistency", "item 1: nominee Art Levinson isn't one we stored"))
    conn.execute("update nominees set name = 'Arthur D. Levinson' where name = 'Art Levinson'")

    review_id = store.clear(conn, ACCESSION, "quinn", "Art is Arthur D. Levinson")

    assert conn.execute(
        "select stage from filings where accession = %s", (ACCESSION,)
    ).fetchone() == ("reconciled",)
    assert _results(conn) == 12  # 5 items and 7 of 8 nominees
    after = conn.execute("select after from reviews where id = %s", (review_id,)).fetchone()
    assert after is not None
    assert "item 1: nominee Art Levinson isn't one we stored" in after[0]["left_out"]


def test_clear_refuses_8k_whose_read_failed_its_checks(conn: psycopg.Connection) -> None:
    _eight_k_in_review(conn, ("count", "item 2: against 1 is not in the 8-K"))

    with pytest.raises(ReviewError, match="requeue it"):
        store.clear(conn, ACCESSION, "quinn", "looks fine")
    assert _results(conn) == 0


def test_clear_refuses_8k_for_no_stored_meeting(conn: psycopg.Connection) -> None:
    read = apple()
    read["meeting_date"] = "2026-02-25"
    _eight_k_in_review(conn, read=read)

    with pytest.raises(ReviewError, match="no stored meeting"):
        store.clear(conn, ACCESSION, "quinn", "r")


def test_requeue_8k_removes_unpublished_results(conn: psycopg.Connection) -> None:
    _eight_k_in_review(conn)
    store.clear(conn, ACCESSION, "quinn", "fine")
    assert _results(conn) == 13

    store.requeue(conn, ACCESSION, "quinn", "read it again")

    assert _results(conn) == 0
    assert conn.execute(
        "select stage from filings where accession = %s", (ACCESSION,)
    ).fetchone() == ("fetched",)


def test_requeue_refuses_8k_with_published_results(conn: psycopg.Connection) -> None:
    _eight_k_in_review(conn)
    store.clear(conn, ACCESSION, "quinn", "fine")
    conn.execute("update vote_results set published_at = now()")

    with pytest.raises(ReviewError, match="published results"):
        store.requeue(conn, ACCESSION, "quinn", "r")
    assert _results(conn) == 13


def test_clear_refuses_refused_8k(conn: psycopg.Connection) -> None:
    filing_id = _eight_k_in_review(conn)
    conn.execute("update extraction_runs set output = null, status = 'refused' "
                 "where filing_id = %s", (filing_id,))  # fmt: skip

    with pytest.raises(ReviewError, match="no results read"):
        store.clear(conn, ACCESSION, "quinn", "r")
