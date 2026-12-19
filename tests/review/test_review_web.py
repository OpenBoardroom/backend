"""Tests for the dashboard's request guard and read-only pages (BR-71)."""

import psycopg
import pytest
from review_seed import seed_filing
from review_web_client import HOST, app, get, location, post, text
from review_web_seed import approve_all

from openboardroom.review.web import Request, handle

ACC = "0000320193-26-000001"
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; form-action 'self'; "
    "frame-ancestors 'none'"
)


def _pending_text(conn: psycopg.Connection, item_id: int) -> int:
    row = conn.execute(
        "select id from item_texts where ballot_item_id = %s and review_status = 'pending' "
        "order by id limit 1",
        (item_id,),
    ).fetchone()
    assert row is not None
    return row[0]


def _status(conn: psycopg.Connection, text_id: int) -> str:
    row = conn.execute("select review_status from item_texts where id = %s", (text_id,)).fetchone()
    assert row is not None
    return row[0]


@pytest.mark.parametrize("host", ["evil.test:8790", "127.0.0.1:9999", "", "localhost"])
def test_wrong_host_is_403(conn: psycopg.Connection, host: str) -> None:
    seed_filing(conn, ACC)
    assert get(conn, "/", host=host).status == 403


def test_localhost_name_is_accepted(conn: psycopg.Connection) -> None:
    seed_filing(conn, ACC)
    assert get(conn, "/", host="localhost:8790").status == 303


@pytest.mark.parametrize(
    ("headers", "token"),
    [
        ({"host": HOST, "origin": "http://evil.test"}, "test-token"),
        ({"host": HOST}, "test-token"),
        ({"host": HOST, "referer": "http://127.0.0.1:8790.evil.test/x"}, "test-token"),
        ({"host": HOST, "origin": "http://127.0.0.1:8790"}, "wrong"),
        ({"host": HOST, "origin": "http://127.0.0.1:8790"}, None),
    ],
)
def test_post_without_matching_origin_or_token_is_403_and_writes_nothing(
    conn: psycopg.Connection, headers: dict[str, str], token: str | None
) -> None:
    seeded = seed_filing(conn, ACC)
    text_id = _pending_text(conn, seeded.item_ids[0])
    at = f"/filing/{ACC}/item/{seeded.item_ids[0]}"

    response = post(conn, f"/text/{text_id}/approve", {"at": at}, headers=headers, token=token)

    assert response.status == 403
    assert _status(conn, text_id) == "pending"


def test_post_with_same_origin_referer_and_no_origin_passes_the_guard(
    conn: psycopg.Connection,
) -> None:
    seed_filing(conn, ACC)
    response = post(conn, "/nowhere", headers={"host": HOST, "referer": "http://127.0.0.1:8790/"})
    assert response.status == 404


def test_security_headers_on_every_response(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    responses = [
        get(conn, f"/filing/{ACC}/item/{seeded.item_ids[0]}"),
        get(conn, "/", host="evil.test"),
        get(conn, "/nowhere"),
    ]
    assert [r.status for r in responses] == [200, 403, 404]
    for response in responses:
        assert response.headers["Content-Security-Policy"] == CSP
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Referrer-Policy"] == "same-origin"


def test_item_page_escapes_text_and_quotes(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    item_id = seeded.item_ids[1]
    conn.execute(
        "update item_texts set body = '<script>alert(1)</script>' where ballot_item_id = %s",
        (item_id,),
    )
    conn.execute(
        "update ballot_items set source_quote = 'x\"><b>bold</b>', title = '<i>T</i>' "
        "where id = %s",
        (item_id,),
    )

    page = text(get(conn, f"/filing/{ACC}/item/{item_id}"))

    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>alert" not in page
    assert '"><b>' not in page
    assert "<i>T</i>" not in page


def test_error_message_is_escaped(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    page = text(get(conn, f"/filing/{ACC}/item/{seeded.item_ids[0]}?error=%3Cb%3Eno%3C%2Fb%3E"))
    assert "&lt;b&gt;no&lt;/b&gt;" in page
    assert "<b>no</b>" not in page


def test_item_page_shows_facts_texts_and_position(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    texts = conn.execute(
        "select id from item_texts where ballot_item_id = %s", (seeded.item_ids[0],)
    ).fetchall()

    page = text(get(conn, f"/filing/{ACC}/item/{seeded.item_ids[0]}"))

    assert "Election of Directors" in page
    assert "Proposal 1 of 2" in page
    assert "Ann Lee" in page
    assert "AAPL" in page
    for (text_id,) in texts:
        assert f"#{text_id}" in page
    assert "https://www.sec.gov/Archives/x.htm#:~:text=" in page
    assert ACC in page  # the queue sidebar


def test_root_redirects_to_first_open_item(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    # Shareholder items come first: item 2 is the shareholder proposal.
    assert location(get(conn, "/")) == f"/filing/{ACC}/item/{seeded.item_ids[1]}"


def test_root_empty_queue_says_so(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    for item_id in seeded.item_ids:
        approve_all(conn, item_id)
    response = get(conn, "/")
    assert response.status == 200
    assert "The queue is empty." in text(response)


def test_next_skips_to_the_following_position(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    election, proposal = seeded.item_ids
    # The shareholder proposal comes first, then the election.
    response = get(conn, f"/next?after=/filing/{ACC}/item/{proposal}")
    assert location(response) == f"/filing/{ACC}/item/{election}"


def test_filing_link_opens_its_first_position(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    assert location(get(conn, f"/filing/{ACC}")) == f"/filing/{ACC}/item/{seeded.item_ids[1]}"


def test_changes_and_decide_pages_render(conn: psycopg.Connection) -> None:
    seed_filing(conn, ACC, stage="in_review")
    assert get(conn, f"/filing/{ACC}/changes").status == 200
    decide = text(get(conn, f"/filing/{ACC}/decide"))
    assert "Election of Directors" in decide
    assert "Report on Water Use" in decide


def test_unknown_path_and_accession_are_404(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    assert get(conn, "/nowhere").status == 404
    missing = get(conn, "/filing/0000000000-00-000000/decide")
    assert missing.status == 404
    assert "0000000000-00-000000" in text(missing)
    assert get(conn, "/filing/0000000000-00-000000").status == 404
    assert get(conn, f"/filing/{ACC}/item/{seeded.item_ids[0] + 999}").status == 404


def test_stylesheet_is_served(conn: psycopg.Connection) -> None:
    response = get(conn, "/review.css")
    assert response.status == 200
    assert response.headers["Content-Type"].startswith("text/css")


def test_other_methods_are_405(conn: psycopg.Connection) -> None:
    response = handle(conn, app(), Request("PUT", "/", {"host": HOST}, {}))
    assert response.status == 405


def test_item_page_lists_co_filers(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    conn.execute(
        "update ballot_items set co_filers = array['B Trust', 'C Plan'] where id = %s", (item,)
    )
    assert "B Trust; C Plan" in text(get(conn, f"/filing/{ACC}/item/{item}"))
