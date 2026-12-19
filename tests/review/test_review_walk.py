"""Tests for the dashboard's walk order (BR-71)."""

import psycopg
from review_seed import items, seed_filing
from review_web_seed import add_nominee_change, approve_all

from openboardroom.review import store, walk
from openboardroom.review.walk import Position

OLD = "0000320193-26-000001"
NEW = "0000320193-26-000002"


def _load(conn: psycopg.Connection, accession: str) -> store.FilingView:
    view = store.load(conn, accession)
    assert view is not None
    return view


def test_positions_follow_items_then_changes_then_decide(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, OLD, stage="in_review")
    approve_all(conn, seeded.item_ids[1])
    add_nominee_change(conn, seeded.filing_id, "0000320193-26-000101")

    assert walk.positions(_load(conn, OLD)) == [
        Position(OLD, "item", seeded.item_ids[0]),
        Position(OLD, "changes"),
        Position(OLD, "decide"),
    ]


def test_next_after_moves_to_next_filing_in_queue_order(conn: psycopg.Connection) -> None:
    old = seed_filing(conn, OLD, filed_at="2026-01-10")
    new = seed_filing(conn, NEW, filed_at="2026-01-11")

    # Within a filing the shareholder proposal (item 2) comes before the election.
    assert walk.next_after(conn, None) == Position(OLD, "item", old.item_ids[1])
    assert walk.next_after(conn, Position(OLD, "item", old.item_ids[0])) == Position(
        NEW, "item", new.item_ids[1]
    )


def test_next_after_wraps_to_skipped_work(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, OLD)
    first, second = seeded.item_ids

    assert walk.next_after(conn, Position(OLD, "item", first)) == Position(OLD, "item", second)
    assert walk.next_after(conn, Position(OLD, "item", second)) == Position(OLD, "item", first)


def test_next_after_returns_the_position_itself_when_it_is_the_only_open_one(
    conn: psycopg.Connection,
) -> None:
    seeded = seed_filing(conn, OLD)
    approve_all(conn, seeded.item_ids[1])
    only = Position(OLD, "item", seeded.item_ids[0])

    assert walk.next_after(conn, only) == only


def test_next_after_returns_none_when_nothing_is_open(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, OLD)
    for item_id in seeded.item_ids:
        approve_all(conn, item_id)

    assert walk.next_after(conn, None) is None
    assert walk.next_after(conn, Position(OLD, "item", seeded.item_ids[0])) is None


def test_first_is_decide_when_filing_has_nothing_open(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, OLD, stage="in_review")
    for item_id in seeded.item_ids:
        approve_all(conn, item_id)

    assert walk.first(conn, OLD) == Position(OLD, "decide")


def test_previous_item_stays_in_filing_in_the_order_shown(conn: psycopg.Connection) -> None:
    # Shareholder item 4 is shown before management item 1, so Previous steps back that way.
    management, shareholder = items()
    shareholder["number"] = 4
    seeded = seed_filing(conn, OLD, stage="in_review", item_list=[management, shareholder])
    view = _load(conn, OLD)
    item1, item4 = seeded.item_ids

    assert walk.previous_item(view, Position(OLD, "item", item4)) is None
    assert walk.previous_item(view, Position(OLD, "item", item1)) == Position(OLD, "item", item4)
    assert walk.previous_item(view, Position(OLD, "changes")) == Position(OLD, "item", item1)
    assert walk.previous_item(view, Position(OLD, "decide")) == Position(OLD, "item", item1)


def test_parse_round_trips_and_rejects_junk() -> None:
    for position in (Position(OLD, "item", 7), Position(OLD, "changes"), Position(OLD, "decide")):
        assert walk.parse(position.path()) == position
    for junk in ("/filing/x/item/abc", "/etc", "/filing//changes", "/filing/a/b/c/d", ""):
        assert walk.parse(junk) is None


def test_next_after_an_unknown_filing_starts_at_the_queue(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, OLD)
    unknown = Position("0000000000-00-000000", "decide")
    assert walk.next_after(conn, unknown) == Position(OLD, "item", seeded.item_ids[1])


def test_walk_visits_reported_item_of_reviewed_filing(admin_conn: psycopg.Connection) -> None:
    seeded = seed_filing(admin_conn, OLD, stage="published")
    other = seed_filing(admin_conn, NEW, stage="published", filed_at="2026-01-11", cik="0000000002")
    for filing in (seeded, other):
        for item_id in filing.item_ids:
            approve_all(admin_conn, item_id)
    report = admin_conn.execute(
        "insert into reader_reports (ballot_item_id, part, body) "
        "values (%s, 'summary', 'The summary misstates the vote.') returning id",
        (seeded.item_ids[1],),
    ).fetchone()
    assert report is not None
    target = Position(OLD, "item", seeded.item_ids[1])

    assert walk.first(admin_conn, OLD) == target
    assert walk.next_after(admin_conn, None) == target
    assert walk.next_after(admin_conn, Position(NEW, "decide")) == target

    store.resolve_report(admin_conn, report[0], "fixed", "quinn", None)

    assert walk.first(admin_conn, OLD) == Position(OLD, "decide")
    assert walk.next_after(admin_conn, None) is None


def test_next_after_resolving_a_report_keeps_other_reported_filings_first(
    admin_conn: psycopg.Connection,
) -> None:
    a_acc, b_acc, c_acc = "0000000001-26-000001", "0000000002-26-000001", "0000000003-26-000001"
    a = seed_filing(admin_conn, a_acc, stage="published", filed_at="2026-01-05", cik="0000000001")
    b = seed_filing(admin_conn, b_acc, stage="published", filed_at="2026-01-10", cik="0000000002")
    seed_filing(admin_conn, c_acc, filed_at="2026-01-20", cik="0000000003")
    for filing in (a, b):
        for item_id in filing.item_ids:
            approve_all(admin_conn, item_id)
    reports = [
        admin_conn.execute(
            "insert into reader_reports (ballot_item_id, part, body, received_at) "
            "values (%s, 'summary', 'The summary misstates the vote.', %s) returning id",
            (filing.item_ids[0], received),
        ).fetchone()
        for filing, received in ((b, "2026-02-01"), (a, "2026-02-02"))
    ]
    assert all(row is not None for row in reports)
    assert [q.accession for q in store.queue(admin_conn)][:3] == [b_acc, a_acc, c_acc]
    b_item = Position(b_acc, "item", b.item_ids[0])

    assert reports[0] is not None
    store.resolve_report(admin_conn, reports[0][0], "fixed", "quinn", None)

    assert [q.accession for q in store.queue(admin_conn)] == [a_acc, c_acc]
    assert walk.next_after(admin_conn, b_item) == Position(a_acc, "item", a.item_ids[0])
