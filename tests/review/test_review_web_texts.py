"""Tests for text decisions from the dashboard (BR-71)."""

import psycopg
from review_seed import seed_filing
from review_web_client import REVIEWER, error_of, get, location, post, text

ACC = "0000320193-26-000001"


def _texts(conn: psycopg.Connection, item_id: int) -> dict[str, tuple[int, str]]:
    """The latest version of each kind: ``kind -> (id, status)``."""
    rows = conn.execute(
        "select distinct on (kind) kind, id, review_status from item_texts "
        "where ballot_item_id = %s order by kind, version desc",
        (item_id,),
    ).fetchall()
    return {kind: (text_id, status) for kind, text_id, status in rows}


def _at(item_id: int) -> str:
    return f"/filing/{ACC}/item/{item_id}"


def _reviews(conn: psycopg.Connection) -> list[tuple[str, str]]:
    return conn.execute("select decision, reviewer from reviews order by id").fetchall()


def test_approve_text_records_reviewer_and_redirects_to_same_item_while_open(
    conn: psycopg.Connection,
) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    summary, _ = _texts(conn, item)["summary"]

    response = post(conn, f"/text/{summary}/approve", {"at": _at(item)})

    assert location(response) == _at(item)
    assert _texts(conn, item)["summary"][1] == "approved"
    assert _reviews(conn) == [("approve", REVIEWER)]


def test_last_decision_on_item_redirects_to_next_position(conn: psycopg.Connection) -> None:
    first, second = seed_filing(conn, ACC).item_ids
    ids = [text_id for text_id, _ in _texts(conn, first).values()]

    responses = [post(conn, f"/text/{i}/approve", {"at": _at(first)}) for i in ids]

    assert location(responses[-1]) == _at(second)


def test_last_decision_in_queue_redirects_home(conn: psycopg.Connection) -> None:
    first, item = seed_filing(conn, ACC).item_ids
    conn.execute(
        "update item_texts set review_status = 'approved' where ballot_item_id = %s", (first,)
    )
    ids = [text_id for text_id, _ in _texts(conn, item).values()]

    responses = [post(conn, f"/text/{i}/approve", {"at": _at(item)}) for i in ids]

    assert location(responses[-1]) == "/"


def test_reject_needs_reason(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    board, _ = _texts(conn, item)["board_argument"]

    response = post(conn, f"/text/{board}/reject", {"at": _at(item), "reason": "  "})

    assert location(response).startswith(_at(item) + "?")
    assert "reason" in (error_of(response) or "")
    assert _texts(conn, item)["board_argument"][1] == "pending"


def test_reject_with_reason_records_it(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    board, _ = _texts(conn, item)["board_argument"]

    post(conn, f"/text/{board}/reject", {"at": _at(item), "reason": "one-sided"})

    assert _texts(conn, item)["board_argument"][1] == "rejected"
    row = conn.execute("select reason from reviews where item_text_id = %s", (board,)).fetchone()
    assert row == ("one-sided",)


def test_edit_of_pending_text_approves_new_body(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    summary, _ = _texts(conn, item)["summary"]

    post(conn, f"/text/{summary}/edit", {"at": _at(item), "body": "New.", "reason": "tighter"})

    new_id, status = _texts(conn, item)["summary"]
    assert new_id != summary and status == "approved"


def test_edit_of_approved_text_is_refused_and_writes_nothing(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    conn.execute("update ballot_items set published_at = now() where id = %s", (item,))
    summary, _ = _texts(conn, item)["summary"]
    post(conn, f"/text/{summary}/approve", {"at": _at(item)})
    versions = conn.execute("select count(*) from item_texts").fetchone()

    response = post(
        conn, f"/text/{summary}/edit", {"at": _at(item), "body": "Changed.", "reason": "x"}
    )

    assert "not open" in (error_of(response) or "")
    assert conn.execute("select count(*) from item_texts").fetchone() == versions
    assert conn.execute("select count(*) from corrections").fetchone() == (0,)


def test_edit_of_needs_manual_text_is_allowed(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    board, _ = _texts(conn, item)["board_argument"]
    conn.execute("update item_texts set review_status = 'needs_manual' where id = %s", (board,))

    response = post(
        conn, f"/text/{board}/edit", {"at": _at(item), "body": "Written.", "reason": "by hand"}
    )

    assert error_of(response) is None
    assert _texts(conn, item)["board_argument"][1] == "approved"


def test_item_page_offers_actions_by_status(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    texts = _texts(conn, item)
    summary, board = texts["summary"][0], texts["board_argument"][0]
    conn.execute("update item_texts set review_status = 'approved' where id = %s", (summary,))
    conn.execute("update item_texts set review_status = 'needs_manual' where id = %s", (board,))
    proponent = texts["proponent_argument"][0]

    page = text(get(conn, _at(item)))

    assert f'action="/text/{proponent}/approve"' in page
    assert f'action="/text/{proponent}/reject"' in page
    assert f'action="/text/{proponent}/edit"' in page
    assert f'action="/text/{board}/edit"' in page
    assert f'action="/text/{board}/approve"' not in page
    assert f"/text/{summary}/" not in page
    assert f'name=texts value="{proponent}"' in page
    assert f'name=texts value="{board}"' not in page


def test_approve_item_approves_only_displayed_ids(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    texts = _texts(conn, item)
    shown = [texts["summary"][0], texts["proponent_argument"][0]]

    response = post(
        conn, f"/item/{item}/approve", {"at": _at(item), "texts": [str(i) for i in shown]}
    )

    assert error_of(response) is None
    after = _texts(conn, item)
    assert after["summary"][1] == after["proponent_argument"][1] == "approved"
    assert after["board_argument"][1] == "pending"


def test_approve_item_with_stale_ids_writes_nothing(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    texts = _texts(conn, item)
    shown = [str(texts[k][0]) for k in ("summary", "proponent_argument", "board_argument")]
    # After the page loaded: the board argument is rejected and regenerated.
    board = texts["board_argument"][0]
    conn.execute("update item_texts set review_status = 'rejected' where id = %s", (board,))
    conn.execute(
        "insert into item_texts (ballot_item_id, kind, version, body, origin) "
        "select ballot_item_id, kind, version + 1, 'Regenerated.', origin "
        "from item_texts where id = %s",
        (board,),
    )

    response = post(conn, f"/item/{item}/approve", {"at": _at(item), "texts": shown})

    assert error_of(response)
    after = _texts(conn, item)
    assert after["summary"][1] == "pending"
    assert after["board_argument"][1] == "pending"


def test_approve_item_refuses_a_text_of_another_item(conn: psycopg.Connection) -> None:
    first, second = seed_filing(conn, ACC).item_ids
    other = _texts(conn, second)["summary"][0]

    response = post(conn, f"/item/{first}/approve", {"at": _at(first), "texts": [str(other)]})

    assert error_of(response)
    assert _texts(conn, second)["summary"][1] == "pending"


def test_reviewer_form_field_is_ignored(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    summary, _ = _texts(conn, item)["summary"]

    post(conn, f"/text/{summary}/approve", {"at": _at(item), "reviewer": "mallory"})

    assert _reviews(conn) == [("approve", REVIEWER)]


def test_approve_item_with_no_texts_says_so(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    response = post(conn, f"/item/{item}/approve", {"at": _at(item)})
    assert error_of(response) == "no texts to approve"


def test_decision_without_a_position_returns_home(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    summary, _ = _texts(conn, item)["summary"]
    assert location(post(conn, f"/text/{summary}/approve")) == "/"


def test_approve_item_ignores_non_ascii_digits(conn: psycopg.Connection) -> None:
    item = seed_filing(conn, ACC).item_ids[1]
    response = post(conn, f"/item/{item}/approve", {"at": _at(item), "texts": ["²"]})
    assert error_of(response) == "no texts to approve"
