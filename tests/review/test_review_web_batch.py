"""Tests for regenerate and publish from the dashboard (BR-71). No live model calls."""

import json
from pathlib import Path
from typing import Any

import psycopg
from llm_replay import Recorder, mock_client, stream_response
from review_seed import SETTINGS, seed_filing
from review_web_client import app, get, location, post, text

from openboardroom.pipeline.regenerate import RegenerateResult, regenerate
from openboardroom.review import store

ACC = "0000320193-26-000001"
OTHER = "0000320193-26-000002"


def _reject_proponent(conn: psycopg.Connection, item_id: int) -> None:
    row = conn.execute(
        "select id from item_texts where ballot_item_id = %s and kind = 'proponent_argument'",
        (item_id,),
    ).fetchone()
    assert row is not None
    store.reject_text(conn, row[0], "quinn", "leaves out the 12% figure")


def _message(output: object) -> dict[str, Any]:
    return {
        "id": "msg_fixture_texts", "type": "message", "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": json.dumps(output)}],
        "stop_reason": "end_turn", "stop_sequence": None, "stop_details": None,
        "usage": {"input_tokens": 5000, "output_tokens": 300,
                  "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
    }  # fmt: skip


GOOD = {
    "items": [
        {
            "number": 2,
            "part": "",
            "summary": "Unchanged summary.",
            "discussion": {
                "proponent": "The proponent argues that water risk rose 12% since 2020.",
                "board": "The board argues that current reporting covers it.",
            },
        }
    ]
}


def test_regenerate_page_states_paid_calls(conn: psycopg.Connection) -> None:
    for accession in (ACC, OTHER):
        _reject_proponent(conn, seed_filing(conn, accession).item_ids[1])

    def runner(c: psycopg.Connection, limit: int) -> RegenerateResult:
        return RegenerateResult(0, 0, [])

    page = text(get(conn, "/regenerate", application=app(regenerate=runner)))

    assert "This makes up to 2 paid model calls, one per filing." in page
    assert 'name=limit type=number min=1 value="5"' in page


def test_regenerate_post_runs_with_limit(conn: psycopg.Connection, tmp_path: Path) -> None:
    _reject_proponent(conn, seed_filing(conn, ACC, stage="published").item_ids[1])
    (tmp_path / f"{ACC}.txt").write_text("Proposal 2 water text", encoding="utf-8")
    recorder = Recorder(stream_response(_message(GOOD)))
    seen: list[int] = []

    def runner(c: psycopg.Connection, limit: int) -> RegenerateResult:
        seen.append(limit)
        return regenerate(c, mock_client(recorder), SETTINGS, tmp_path, limit=limit)

    response = post(conn, "/regenerate", {"limit": "3"}, application=app(regenerate=runner))

    assert seen == [3]
    # Redirected, so reloading the result can't run (and pay for) the batch again.
    page = text(get(conn, location(response), application=app(regenerate=runner)))
    assert "1 filings, 1 texts, 0 failed" in page
    assert seen == [3]


def test_regenerate_without_key_says_so_and_post_is_refused(conn: psycopg.Connection) -> None:
    _reject_proponent(conn, seed_filing(conn, ACC).item_ids[1])

    page = text(get(conn, "/regenerate"))
    refused = post(conn, "/regenerate", {"limit": "1"})

    assert "ANTHROPIC_API_KEY is not set; regenerate is unavailable." in page
    assert 'action="/regenerate"' not in page
    assert refused.status == 400


def test_regenerate_rejects_a_bad_limit(conn: psycopg.Connection) -> None:
    calls: list[int] = []

    def runner(c: psycopg.Connection, limit: int) -> RegenerateResult:
        calls.append(limit)
        return RegenerateResult(0, 0, [])

    for bad in ("0", "-1", "x", "", "²"):
        response = post(conn, "/regenerate", {"limit": bad}, application=app(regenerate=runner))
        assert response.status == 400
    assert calls == []


def test_publish_page_counts_checked_proxies_and_post_publishes(conn: psycopg.Connection) -> None:
    seed_filing(conn, ACC, stage="checked")
    seed_filing(conn, OTHER, stage="in_review")

    page = text(get(conn, "/publish"))
    assert "1 checked proxy filing" in page
    assert "Publishes facts only. Texts go live when they're approved." in page

    response = post(conn, "/publish", {})

    assert "1 filings, 2 items, 0 results" in text(get(conn, location(response)))
    stages = conn.execute("select accession, stage from filings order by accession").fetchall()
    assert stages == [(ACC, "published"), (OTHER, "in_review")]


def test_get_of_regenerate_or_publish_writes_nothing(conn: psycopg.Connection) -> None:
    seed_filing(conn, ACC, stage="checked")
    calls: list[int] = []

    def runner(c: psycopg.Connection, limit: int) -> RegenerateResult:
        calls.append(limit)
        return RegenerateResult(0, 0, [])

    get(conn, "/regenerate", application=app(regenerate=runner))
    get(conn, "/publish")

    assert calls == []
    assert conn.execute("select stage from filings").fetchone() == ("checked",)


def test_regenerate_result_lists_failures(conn: psycopg.Connection) -> None:
    def runner(c: psycopg.Connection, limit: int) -> RegenerateResult:
        return RegenerateResult(1, 0, ["0000320193-26-000001: <refused>"])

    response = post(conn, "/regenerate", {"limit": "1"}, application=app(regenerate=runner))
    page = text(get(conn, location(response), application=app(regenerate=runner)))

    assert "1 filings, 0 texts, 1 failed" in page
    assert "0000320193-26-000001: &lt;refused&gt;" in page
