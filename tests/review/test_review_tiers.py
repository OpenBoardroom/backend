"""Tests for the review queue's triage tiers and the walk that follows them (BR-76)."""

import argparse
import io
from datetime import date, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from review_seed import add_8k, items, seed_filing
from review_web_client import get, location, post, text
from review_web_seed import add_nominee_change, approve_all

from openboardroom.review import cli, session, store, walk
from openboardroom.review.walk import Position

TODAY = date(2027, 1, 15)


def _acc(n: int) -> str:
    return f"00000000{n:02d}-26-000001"


def _proxy(conn: psycopg.Connection, n: int, **fields: Any) -> store.FilingView:
    """Seed proxy ``n`` (its own company) and return it loaded."""
    fields.setdefault("cik", f"00000000{n:02d}")
    fields.setdefault("ticker", f"T{n}")
    seed_filing(conn, _acc(n), **fields)
    view = store.load(conn, _acc(n))
    assert view is not None
    return view


def _approve_type(conn: psycopg.Connection, view: store.FilingView, kind: str) -> None:
    for item in view.items:
        if item.fields["type"] == kind:
            approve_all(conn, item.id)


def _report(conn: psycopg.Connection, item_id: int, received_at: str) -> int:
    row = conn.execute(
        "insert into reader_reports (ballot_item_id, part, body, received_at) "
        "values (%s, 'summary', 'The summary misstates the vote.', %s) returning id",
        (item_id, received_at),
    ).fetchone()
    assert row is not None
    return row[0]


def _reported(conn: psycopg.Connection, n: int, filed_at: str, received_at: str) -> tuple[Any, int]:
    """A published proxy with every text approved and one open report; (view, report id)."""
    view = _proxy(conn, n, stage="published", filed_at=filed_at)
    for item in view.items:
        approve_all(conn, item.id)
    return view, _report(conn, view.items[0].id, received_at)


def test_queue_tiers_in_order(admin_conn: psycopg.Connection) -> None:
    conn = admin_conn
    _reported(conn, 1, "2026-01-20", "2027-01-10")  # R
    add_8k(conn, "0000000001-27-000009", "2026-01-05", cik=f"00000000{1:02d}", stage="in_review")
    p = seed_filing(conn, "0000320193-26-000001", filed_at="2026-01-06")  # P
    add_nominee_change(conn, p.filing_id, "0000320193-26-000101")
    _proxy(conn, 3, meeting_date=date(2027, 5, 1), filed_at="2026-01-01")  # S1
    _proxy(conn, 4, meeting_date=date(2027, 3, 1), filed_at="2026-01-02")  # S2
    m1 = _proxy(conn, 5, meeting_date=date(2027, 4, 1), filed_at="2026-01-03")
    _approve_type(conn, m1, "shareholder")
    _proxy(conn, 6, meeting_date=date(2026, 12, 1), filed_at="2026-01-04")  # H

    queued = store.queue(conn, TODAY)

    assert [q.accession for q in queued] == [
        _acc(1), "0000000001-27-000009", "0000320193-26-000001", _acc(4), _acc(3), _acc(5),
        _acc(6),
    ]  # fmt: skip
    assert [q.tier for q in queued] == [1, 2, 2, 3, 3, 4, 4]
    assert queued[3].meeting_date == date(2027, 3, 1)


def test_tier4_held_meetings_most_recent_first(conn: psycopg.Connection) -> None:
    for n, day in ((1, date(2026, 11, 1)), (2, date(2026, 12, 1)), (3, date(2027, 6, 1))):
        _approve_type(conn, _proxy(conn, n, meeting_date=day), "shareholder")

    queued = store.queue(conn, TODAY)

    assert [(q.accession, q.tier) for q in queued] == [(_acc(3), 4), (_acc(2), 4), (_acc(1), 4)]


def test_tier4_filing_without_meeting_sorts_last(conn: psycopg.Connection) -> None:
    for n in (1, 2):
        _approve_type(conn, _proxy(conn, n, meeting_date=date(2026, 6, 1)), "shareholder")
    conn.execute(
        "update meetings set meeting_date = null where proxy_filing_id = "
        "(select id from filings where accession = %s)",
        (_acc(1),),
    )

    assert [q.accession for q in store.queue(conn, TODAY)] == [_acc(2), _acc(1)]


def test_needs_manual_counts_as_unchecked(conn: psycopg.Connection) -> None:
    view = _proxy(conn, 1, meeting_date=date(2027, 3, 1))
    for item in view.items:
        approve_all(conn, item.id)
    shareholder = next(i for i in view.items if i.fields["type"] == "shareholder")
    conn.execute(
        "update item_texts set review_status = 'needs_manual' "
        "where ballot_item_id = %s and kind = 'summary'",
        (shareholder.id,),
    )

    assert [q.tier for q in store.queue(conn, TODAY)] == [3]


def test_far_future_shareholder_meeting_is_tier3(conn: psycopg.Connection) -> None:
    _proxy(conn, 1, meeting_date=date(2027, 6, 30))

    assert [q.tier for q in store.queue(conn, TODAY)] == [3]


def test_next_keeps_arrival_tier_after_clear(conn: psycopg.Connection) -> None:
    _proxy(conn, 1, stage="in_review", filed_at="2026-01-01", meeting_date=date(2027, 2, 1))
    x2 = _proxy(conn, 2, stage="in_review", filed_at="2026-01-02", meeting_date=date(2027, 4, 1))
    _proxy(conn, 3, filed_at="2026-01-03", meeting_date=date(2027, 3, 1))  # S
    assert [q.tier for q in store.queue(conn, TODAY)] == [2, 2, 3]

    store.clear(conn, _acc(1), "quinn", "facts match the filing")
    assert store.queue(conn, TODAY)[1].accession == _acc(1)  # now tier 3, before S

    at = Position(_acc(1), "decide")
    assert walk.next_after(conn, at, tier=2, today=TODAY) == walk.positions(x2)[0]
    # Without the arrival tier the walk follows X1's new tier and passes X2 by.
    assert walk.next_after(conn, at, today=TODAY) == Position(
        _acc(3), "item", _shareholder(conn, 3)
    )


def _shareholder(conn: psycopg.Connection, n: int) -> int:
    view = store.load(conn, _acc(n))
    assert view is not None
    return next(i.id for i in view.items if i.fields["type"] == "shareholder")


def test_session_keeps_arrival_tier_after_clear(conn: psycopg.Connection) -> None:
    _proxy(conn, 1, stage="in_review", filed_at="2026-01-01", meeting_date=date(2099, 1, 1))
    _proxy(conn, 2, stage="in_review", filed_at="2026-01-02", meeting_date=date(2099, 3, 1))
    _proxy(conn, 3, filed_at="2026-01-03", meeting_date=date(2099, 2, 1))
    answers = iter(["s", "s", "c", "facts match", "q"])
    out = io.StringIO()

    session.run(conn, "quinn", lambda prompt: next(answers), out)

    # After clearing X1 (now tier 3, ahead of S) the session goes on to X2.
    shown = out.getvalue()
    assert _acc(2) in shown and _acc(3) not in shown


def test_next_after_resolved_report_goes_to_next_tier1_then_tier2(
    admin_conn: psycopg.Connection,
) -> None:
    conn = admin_conn
    r1, report1 = _reported(conn, 1, "2026-01-10", "2027-01-01")
    r2, report2 = _reported(conn, 2, "2026-01-05", "2027-01-02")
    x = _proxy(conn, 3, stage="in_review", filed_at="2026-01-01")
    assert [q.tier for q in store.queue(conn, TODAY)] == [1, 1, 2]

    store.resolve_report(conn, report1, "fixed", "quinn", None)
    at = Position(r1.accession, "item", r1.items[0].id)
    assert walk.next_after(conn, at, tier=1, today=TODAY) == Position(
        r2.accession, "item", r2.items[0].id
    )

    store.resolve_report(conn, report2, "fixed", "quinn", None)
    at = Position(r2.accession, "item", r2.items[0].id)
    assert walk.next_after(conn, at, tier=1, today=TODAY) == walk.positions(x)[0]


def test_resolving_after_a_skip_goes_on_past_the_skipped_filing(
    admin_conn: psycopg.Connection,
) -> None:
    # The reviewer skips R1, resolves R2 and then R3: the walk goes on in key order and
    # comes back to R1 only on the wrap, after the rest of the queue.
    # Reports are dated before now(), which stamps resolved_at.
    conn = admin_conn
    r1, _ = _reported(conn, 1, "2026-01-10", "2026-11-01")
    r2, report2 = _reported(conn, 2, "2026-01-10", "2026-11-02")
    r3, report3 = _reported(conn, 3, "2026-01-10", "2026-11-03")
    x = _proxy(conn, 4, stage="in_review", filed_at="2026-01-01")
    assert [q.accession for q in store.queue(conn, TODAY)] == [_acc(1), _acc(2), _acc(3), _acc(4)]
    at_r1 = Position(r1.accession, "item", r1.items[0].id)
    at_r2 = Position(r2.accession, "item", r2.items[0].id)
    at_r3 = Position(r3.accession, "item", r3.items[0].id)

    assert walk.next_after(conn, at_r1, tier=1, today=TODAY) == at_r2
    store.resolve_report(conn, report2, "fixed", "quinn", None)
    assert walk.next_after(conn, at_r2, tier=1, today=TODAY) == at_r3
    store.resolve_report(conn, report3, "fixed", "quinn", None)
    assert walk.next_after(conn, at_r3, tier=1, today=TODAY) == walk.positions(x)[0]
    assert walk.next_after(conn, walk.positions(x)[-1], tier=2, today=TODAY) == at_r1


def test_arrival_key_keeps_oldest_report_once_resolved(admin_conn: psycopg.Connection) -> None:
    # Resolving the older of two reports must not move the filing later in tier 1.
    conn = admin_conn
    view, older = _reported(conn, 1, "2026-01-10", "2026-11-01")
    _report(conn, view.items[1].id, "2026-11-05")
    before = store.arrival_key(conn, view.accession, 1, TODAY)

    store.resolve_report(conn, older, "fixed", "quinn", None)

    assert store.arrival_key(conn, view.accession, 1, TODAY) == before


def test_arrival_key_ignores_reports_resolved_before_the_newest_came_in(
    admin_conn: psycopg.Connection,
) -> None:
    # A report dealt with earlier in the season doesn't drag the filing's place back.
    conn = admin_conn
    view, old = _reported(conn, 1, "2026-01-10", "2026-10-01")
    store.resolve_report(conn, old, "fixed", "quinn", None)
    conn.execute("update reader_reports set resolved_at = '2026-10-02' where id = %s", (old,))
    _report(conn, view.items[1].id, "2026-11-05")

    assert store.arrival_key(conn, view.accession, 1, TODAY) == store.queue(conn, TODAY)[0].key


def test_skipping_reported_filings_does_not_loop(admin_conn: psycopg.Connection) -> None:
    # Skipping (deciding nothing) must reach every open filing, not bounce between reports.
    conn = admin_conn
    r1, _ = _reported(conn, 1, "2026-01-10", "2027-01-01")
    r2, _ = _reported(conn, 2, "2026-01-05", "2027-01-02")
    x = _proxy(conn, 3, stage="in_review", filed_at="2026-01-01")
    seen: list[str] = []
    at = walk.next_after(conn, None, today=TODAY)
    while at is not None and at.accession not in seen:
        seen.append(at.accession)
        tier = next(q.tier for q in store.queue(conn, TODAY) if q.accession == at.accession)
        last = walk.positions(store.load(conn, at.accession))[-1]  # pyright: ignore[reportArgumentType]
        at = walk.next_after(conn, last, tier=tier, today=TODAY)

    assert seen == [r1.accession, r2.accession, x.accession]


def test_shareholder_items_first_within_filing(conn: psycopg.Connection) -> None:
    management, shareholder = items()
    shareholder["number"] = 4
    view = _proxy(conn, 1, item_list=[management, shareholder])

    assert [p.item_id for p in walk.positions(view)] == [view.items[1].id, view.items[0].id]
    second = walk.positions(view)[1]
    # Skip from the shareholder item goes on to the management item of the same filing.
    assert walk.next_after(conn, walk.positions(view)[0], today=TODAY) == second


def _query(href: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(href.replace("&amp;", "&")).query)


def _skip_href(page: str) -> str:
    start = page.index('href="', page.index("data-key=skip")) + len('href="')
    return page[start : page.index('"', start)]


def test_dashboard_skip_link_carries_tier(conn: psycopg.Connection) -> None:
    view = _proxy(conn, 1, stage="in_review")
    at = walk.positions(view)[0]

    page = text(get(conn, at.path()))

    tier = store.queue(conn)[0].tier
    assert _query(_skip_href(page)) == {"after": [at.path()], "tier": [str(tier)]}
    assert f'<input type=hidden name=tier value="{tier}">' in page


def test_dashboard_keeps_arrival_tier_through_clear(conn: psycopg.Connection) -> None:
    far = date(2099, 1, 1)
    _proxy(conn, 1, stage="in_review", filed_at="2026-01-01", meeting_date=far)
    x2 = _proxy(conn, 2, stage="in_review", filed_at="2026-01-02", meeting_date=date(2099, 3, 1))
    _proxy(conn, 3, filed_at="2026-01-03", meeting_date=date(2099, 2, 1))
    decide = f"/filing/{_acc(1)}/decide"

    response = post(
        conn, f"/filing/{_acc(1)}/clear", {"at": decide, "tier": "2", "reason": "facts match"}
    )

    assert location(response) == walk.positions(x2)[0].path()


def test_dashboard_stays_on_item_with_arrival_tier(conn: psycopg.Connection) -> None:
    view = _proxy(conn, 1)
    item = view.items[1]
    text_id = item.texts[0].id

    response = post(conn, f"/text/{text_id}/approve", {"at": f"/filing/{_acc(1)}/item/{item.id}",
                                                       "tier": "3"})  # fmt: skip

    assert location(response) == f"/filing/{_acc(1)}/item/{item.id}?tier=3"
    page = text(get(conn, location(response)))
    assert _query(_skip_href(page))["tier"] == ["3"]


def _summary_only(kind: str, count: int) -> list[dict[str, Any]]:
    """``count`` items of ``kind``."""
    return [
        {
            "number": n, "part": "", "title": f"Item {n}", "type": kind,
            "category": "shareholder_proposal" if kind == "shareholder" else "other",
            "effect": "precatory" if kind == "shareholder" else "binding",
            "board_recommendation": "against" if kind == "shareholder" else "for",
            "summary": "A summary.", "discussion": None, "source_quote": f"quote {n}",
        }
        for n in range(1, count + 1)
    ]  # fmt: skip


def _seed_progress(conn: psycopg.Connection) -> None:
    for n, kind, count, day in (
        (2, "shareholder", 2, date(2027, 1, 20)),
        (3, "shareholder", 1, date(2027, 3, 1)),
        (4, "management", 3, date(2027, 1, 20)),
    ):
        seed_filing(
            conn, _acc(n), cik=f"00000000{n:02d}", ticker=f"T{n}", meeting_date=day,
            item_list=_summary_only(kind, count),
        )  # fmt: skip
    # Seeding writes a summary and both arguments per item; keep one text each.
    conn.execute("delete from item_texts where kind <> 'summary'")
    add_8k(conn, "0000000002-27-000009", "2026-01-05", cik="0000000002", stage="in_review")


def test_queue_counts(conn: psycopg.Connection) -> None:
    _seed_progress(conn)

    assert store.queue_counts(conn, TODAY) == store.QueueCounts(1, 2, 6)


def test_queue_cli_prints_progress_line(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_progress(conn)
    monkeypatch.setattr(store, "new_york_today", lambda: TODAY)

    assert cli._queue(conn, argparse.Namespace(), "quinn") == 0  # pyright: ignore[reportPrivateUsage]

    assert capsys.readouterr().out.splitlines()[-1] == (
        "4 filings in the queue: 1 in review, 2 unchecked shareholder-proposal texts with a "
        "meeting in the next 30 days, 6 unchecked texts in all"
    )


def test_queue_counts_shareholder_window_excludes_day_30(conn: psycopg.Connection) -> None:
    for n, day in ((1, TODAY), (2, TODAY + timedelta(days=29)), (3, TODAY + timedelta(days=30))):
        seed_filing(
            conn, _acc(n), cik=f"00000000{n:02d}", ticker=f"T{n}", meeting_date=day,
            item_list=_summary_only("shareholder", 1),
        )  # fmt: skip
    conn.execute("delete from item_texts where kind <> 'summary'")

    assert store.queue_counts(conn, TODAY).shareholder_soon == 2
