"""Tests for reader reports in the dashboard (BR-75)."""

import re

import psycopg
import pytest
from review_seed import seed_filing
from review_web_client import error_of, get, location, post, text
from review_web_seed import approve_all

ACC = "0000320193-26-000001"
OTHER = "0000320193-26-000002"


@pytest.fixture
def conn(admin_conn: psycopg.Connection) -> psycopg.Connection:
    """Reports are written by the web role in production; tests seed them as admin."""
    return admin_conn


def _at(item_id: int, accession: str = ACC) -> str:
    return f"/filing/{accession}/item/{item_id}"


def _report(
    conn: psycopg.Connection,
    item_id: int,
    body: str = "The summary misstates the vote.",
    url: str | None = None,
    part: str = "summary",
) -> int:
    row = conn.execute(
        "insert into reader_reports (ballot_item_id, part, body, source_url) "
        "values (%s, %s, %s, %s) returning id",
        (item_id, part, body, url),
    ).fetchone()
    assert row is not None
    return row[0]


def _status(conn: psycopg.Connection, report_id: int) -> tuple[str, str | None, str | None]:
    row = conn.execute(
        "select status, resolved_by, note from reader_reports where id = %s", (report_id,)
    ).fetchone()
    assert row is not None
    return row


def test_item_page_lists_open_reports(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    _report(conn, item, "The vote needs two thirds.", "https://sec.example/doc")

    page = text(get(conn, _at(item)))

    assert "Reader reports" in page
    assert "summary" in page
    assert "The vote needs two thirds." in page
    assert "https://sec.example/doc" in page
    assert page.index("Reader reports") < page.index('data-text="1"')


def test_report_text_is_escaped_and_never_linked(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    _report(conn, item, "<script>alert(1)</script>\"'", 'https://x.example/?a="><script>')

    page = text(get(conn, _at(item)))

    assert "<script>alert(1)" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;&quot;&#x27;" in page
    assert "https://x.example/?a=&quot;&gt;&lt;script&gt;" in page
    anchors = re.findall(r"<a\b[^>]*>", page)
    assert not [a for a in anchors if "x.example" in a or "javascript" in a]
    assert "<script>" not in page.replace('<script src="/shortcuts.js" defer>', "")


def test_resolve_report_route(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    first, second = seeded.item_ids
    approve_all(conn, first)
    approve_all(conn, second)
    report = _report(conn, second)
    later = seed_filing(conn, OTHER, filed_at="2026-01-11", cik="0000000002").item_ids[0]

    response = post(
        conn, f"/report/{report}/resolve", {"at": _at(second), "status": "fixed", "note": " ok "}
    )

    assert error_of(response) is None
    assert _status(conn, report) == ("fixed", "quinn", "ok")
    assert location(response) == _at(later, OTHER)


def test_resolve_report_without_token_changes_nothing(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    report = _report(conn, item)

    response = post(conn, f"/report/{report}/resolve", {"status": "fixed"}, token=None)

    assert response.status == 403
    assert _status(conn, report)[0] == "open"


def test_resolve_report_bad_status_or_twice_is_an_error(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    report = _report(conn, item)

    bad = post(conn, f"/report/{report}/resolve", {"at": _at(item), "status": "open"})
    assert error_of(bad)
    assert _status(conn, report)[0] == "open"

    post(conn, f"/report/{report}/resolve", {"at": _at(item), "status": "spam"})
    again = post(conn, f"/report/{report}/resolve", {"at": _at(item), "status": "fixed"})
    assert "already resolved" in (error_of(again) or "")
    assert _status(conn, report)[0] == "spam"


def test_resolve_all_route(conn: psycopg.Connection) -> None:
    first, second = seed_filing(conn, ACC).item_ids
    mine = [_report(conn, second), _report(conn, second, part="facts")]
    other = _report(conn, first)

    response = post(
        conn, f"/item/{second}/reports/resolve", {"at": _at(second), "status": "no_change"}
    )

    assert error_of(response) is None
    assert [_status(conn, r)[:2] for r in mine] == [("no_change", "quinn")] * 2
    assert _status(conn, other)[0] == "open"


def _approved_text(conn: psycopg.Connection, item_id: int, kind: str = "summary") -> int:
    row = conn.execute(
        "select id from item_texts where ballot_item_id = %s and kind = %s order by version desc",
        (item_id, kind),
    ).fetchone()
    assert row is not None
    return row[0]


def test_correct_offered_only_on_reported_approved_text(conn: psycopg.Connection) -> None:
    first, second = seed_filing(conn, ACC).item_ids
    for item in (first, second):
        approve_all(conn, item)
    conn.execute(
        "update item_texts set review_status = 'pending' where ballot_item_id = %s "
        "and kind = 'board_argument'",
        (second,),
    )
    summary = _approved_text(conn, second)
    pending = _approved_text(conn, second, "board_argument")
    unreported = _approved_text(conn, first)

    assert f"/text/{summary}/correct" not in text(get(conn, _at(second)))

    _report(conn, second)
    page = text(get(conn, _at(second)))
    assert f'action="/text/{summary}/correct"' in page
    assert f"/text/{pending}/correct" not in page
    assert f"/text/{unreported}/correct" not in text(get(conn, _at(first)))

    refused = post(
        conn, f"/text/{pending}/correct", {"at": _at(second), "body": "New.", "reason": "x"}
    )
    assert "not an approved text" in (error_of(refused) or "")
    elsewhere = post(
        conn, f"/text/{unreported}/correct", {"at": _at(first), "body": "New.", "reason": "x"}
    )
    assert "no open reports" in (error_of(elsewhere) or "")
    assert conn.execute("select count(*) from item_texts").fetchone() == (6,)


def test_correct_writes_correction_on_published_item(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    approve_all(conn, item)
    conn.execute("update ballot_items set published_at = now() where id = %s", (item,))
    _report(conn, item)
    summary = _approved_text(conn, item)

    response = post(
        conn,
        f"/text/{summary}/correct",
        {"at": _at(item), "body": "A corrected summary.", "reason": "reader report"},
    )

    assert error_of(response) is None
    assert location(response) == _at(item)  # the report is still open
    assert conn.execute("select count(*) from corrections").fetchone() == (1,)
    assert _approved_text(conn, item) != summary
    assert conn.execute(
        "select reviewer from reviews where decision = 'edit' order by id desc"
    ).fetchone() == ("quinn",)


def test_sidebar_shows_report_count(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    _report(conn, item)
    _report(conn, item)

    assert "2 reports" in text(get(conn, _at(item)))
