"""Tests for the review queue and the filing view, against real Postgres."""

from datetime import date

import psycopg
import pytest
from review_seed import PASSED, seed_filing

from openboardroom.extract.checks import CheckResult
from openboardroom.review import store


def _approve_all(conn: psycopg.Connection, filing_id: int) -> None:
    conn.execute(
        "update item_texts set review_status = 'approved' where ballot_item_id in "
        "(select bi.id from ballot_items bi join meetings m on m.id = bi.meeting_id "
        "where m.proxy_filing_id = %s)",
        (filing_id,),
    )


def test_queue_holds_in_review_and_pending_texts(conn: psycopg.Connection) -> None:
    seed_filing(conn, "0000000001-26-000001", stage="in_review", cik="0000000001", ticker="A")
    seed_filing(conn, "0000000002-26-000001", stage="checked", cik="0000000002", ticker="B")
    done = seed_filing(conn, "0000000003-26-000001", stage="checked", cik="0000000003")
    _approve_all(conn, done.filing_id)
    seed_filing(conn, "0000000004-26-000001", stage="fetched", cik="0000000004", ticker="D")

    queued = store.queue(conn)

    assert [(q.accession, q.stage, q.pending_texts) for q in queued] == [
        ("0000000001-26-000001", "in_review", 6),
        ("0000000002-26-000001", "checked", 6),
    ]
    assert queued[0].ticker == "A"


def test_queue_within_a_tier_is_oldest_first(conn: psycopg.Connection) -> None:
    # Same tier and the same (held) meeting date: filed_at breaks the tie.
    seed_filing(conn, "0000000001-26-000001", filed_at="2026-03-01", cik="0000000001")
    seed_filing(conn, "0000000002-26-000001", filed_at="2026-01-01", cik="0000000002")

    queued = store.queue(conn, date(2027, 1, 15))

    assert [(q.accession, q.tier) for q in queued] == [
        ("0000000002-26-000001", 4),
        ("0000000001-26-000001", 4),
    ]


def test_load_returns_latest_text_versions_and_failed_checks(conn: psycopg.Connection) -> None:
    checks = [*PASSED[:3], CheckResult("consistency", False, "item 2: request is required")]
    seeded = seed_filing(conn, stage="in_review", checks=checks)
    item_id = seeded.item_ids[1]
    conn.execute(
        "insert into item_texts (ballot_item_id, kind, version, body, origin) "
        "values (%s, 'summary', 2, 'Second.', 'model')",
        (item_id,),
    )

    view = store.load(conn, "0000320193-26-000001")

    assert view is not None
    assert (view.stage, view.ticker, view.source_url) == (
        "in_review", "AAPL", "https://www.sec.gov/Archives/x.htm",
    )  # fmt: skip
    assert view.failed_checks == [("consistency", "item 2: request is required")]
    assert view.meeting is not None and view.meeting["shares_outstanding"] == 1000
    election, proposal = view.items
    assert (election.number, election.nominees, election.published) == (
        "1", ["Ann Lee", "Bo Chen"], False,
    )  # fmt: skip
    assert proposal.fields["lead_filer"] == "A Fund"
    summary = next(t for t in proposal.texts if t.kind == "summary")
    assert (summary.version, summary.body, summary.origin) == (2, "Second.", "model")
    assert [t.kind for t in proposal.texts] == ["summary", "proponent_argument", "board_argument"]


def test_load_unknown_accession_is_none(conn: psycopg.Connection) -> None:
    assert store.load(conn, "0000000000-00-000000") is None


def test_load_filing_without_meeting(conn: psycopg.Connection) -> None:
    # A refused extraction goes to review with no meeting or items.
    seeded = seed_filing(conn, stage="in_review", item_list=[])
    conn.execute("delete from meetings where proxy_filing_id = %s", (seeded.filing_id,))

    view = store.load(conn, "0000320193-26-000001")

    assert view is not None and (view.meeting, view.items) == (None, [])
    assert [q.accession for q in store.queue(conn)] == ["0000320193-26-000001"]


def test_queue_keeps_texts_that_need_manual_writing(conn: psycopg.Connection) -> None:
    # Final review #3: after two rejections a text needs a person; it must stay visible.
    seeded = seed_filing(conn)
    _approve_all(conn, seeded.filing_id)
    conn.execute(
        "update item_texts set review_status = 'needs_manual' "
        "where ballot_item_id = %s and kind = 'summary'",
        (seeded.item_ids[1],),
    )

    queued = store.queue(conn)

    assert [(q.pending_texts, q.needs_manual) for q in queued] == [(0, 1)]


def _report(
    admin_conn: psycopg.Connection, item_id: int, received_at: str, part: str = "summary"
) -> int:
    row = admin_conn.execute(
        "insert into reader_reports (ballot_item_id, part, body, received_at) "
        "values (%s, %s, 'The summary misstates the vote.', %s) returning id",
        (item_id, part, received_at),
    ).fetchone()
    assert row is not None
    return row[0]


def test_queue_puts_reported_filings_first(admin_conn: psycopg.Connection) -> None:
    seed_filing(admin_conn, "0000000001-26-000001", filed_at="2026-01-01", cik="0000000001")
    seed_filing(admin_conn, "0000000002-26-000001", filed_at="2026-01-02", cik="0000000002")
    done = seed_filing(admin_conn, "0000000003-26-000001", stage="published", filed_at="2026-02-01",
                       cik="0000000003")  # fmt: skip
    _approve_all(admin_conn, done.filing_id)
    _report(admin_conn, done.item_ids[0], "2026-03-01")

    queued = store.queue(admin_conn)

    assert [q.accession for q in queued] == [
        "0000000003-26-000001",
        "0000000001-26-000001",
        "0000000002-26-000001",
    ]
    assert [q.open_reports for q in queued] == [1, 0, 0]


def test_queue_orders_reported_by_oldest_open_report(admin_conn: psycopg.Connection) -> None:
    a = seed_filing(admin_conn, "0000000001-26-000001", filed_at="2026-01-01", cik="0000000001")
    b = seed_filing(admin_conn, "0000000002-26-000001", filed_at="2026-01-02", cik="0000000002")
    _report(admin_conn, a.item_ids[0], "2026-03-05")
    _report(admin_conn, a.item_ids[1], "2026-03-09")
    _report(admin_conn, b.item_ids[0], "2026-03-02")

    queued = store.queue(admin_conn)

    assert [(q.accession, q.open_reports) for q in queued] == [
        ("0000000002-26-000001", 1),
        ("0000000001-26-000001", 2),
    ]


def test_resolved_reports_leave_the_queue(admin_conn: psycopg.Connection) -> None:
    done = seed_filing(admin_conn, stage="published")
    _approve_all(admin_conn, done.filing_id)
    report = _report(admin_conn, done.item_ids[0], "2026-03-01")
    assert len(store.queue(admin_conn)) == 1

    store.resolve_report(admin_conn, report, "no_change", "quinn", None)

    assert store.queue(admin_conn) == []


def test_load_lists_open_reports_on_items(admin_conn: psycopg.Connection) -> None:
    seeded = seed_filing(admin_conn)
    late = _report(admin_conn, seeded.item_ids[0], "2026-03-09", "facts")
    early = _report(admin_conn, seeded.item_ids[0], "2026-03-02")
    closed = _report(admin_conn, seeded.item_ids[0], "2026-03-01")
    store.resolve_report(admin_conn, closed, "spam", "quinn", None)

    view = store.load(admin_conn, "0000320193-26-000001")

    assert view is not None
    assert [(r.id, r.part) for r in view.items[0].reports] == [(early, "summary"), (late, "facts")]
    assert view.items[0].reports[0].source_url is None
    assert view.items[1].reports == []


def test_resolve_report(admin_conn: psycopg.Connection) -> None:
    seeded = seed_filing(admin_conn)
    report = _report(admin_conn, seeded.item_ids[0], "2026-03-01")

    store.resolve_report(admin_conn, report, "fixed", "quinn", "Corrected the vote standard.")

    row = admin_conn.execute(
        "select status, resolved_by, resolved_at is not null, note from reader_reports "
        "where id = %s",
        (report,),
    ).fetchone()
    assert row == ("fixed", "quinn", True, "Corrected the vote standard.")
    with pytest.raises(store.ReviewError):
        store.resolve_report(admin_conn, report, "spam", "quinn", None)
    other = _report(admin_conn, seeded.item_ids[0], "2026-03-02")
    for status in ("open", "bogus"):
        with pytest.raises(store.ReviewError):
            store.resolve_report(admin_conn, other, status, "quinn", None)
    with pytest.raises(store.ReviewError):
        store.resolve_report(admin_conn, 999999, "fixed", "quinn", None)


def test_resolve_item_reports_returns_count(admin_conn: psycopg.Connection) -> None:
    seeded = seed_filing(admin_conn)
    first, second = seeded.item_ids
    _report(admin_conn, first, "2026-03-01")
    _report(admin_conn, first, "2026-03-02")
    kept = _report(admin_conn, second, "2026-03-03")

    assert store.resolve_item_reports(admin_conn, first, "spam", "quinn", None) == 2
    assert store.resolve_item_reports(admin_conn, first, "spam", "quinn", None) == 0
    with pytest.raises(store.ReviewError):
        store.resolve_item_reports(admin_conn, second, "open", "quinn", None)

    row = admin_conn.execute("select status from reader_reports where id = %s", (kept,)).fetchone()
    assert row == ("open",)
