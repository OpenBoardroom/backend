"""Tests for `obr review serve` and the dashboard's shortcuts script (BR-71)."""

import http.client
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from review_seed import seed_filing
from review_web_client import app, get, text

from openboardroom.cli import main
from openboardroom.config import ConfigError
from openboardroom.pipeline.regenerate import RegenerateResult
from openboardroom.review import serve

ACC = "0000320193-26-000001"


@pytest.fixture
def running(conn: psycopg.Connection) -> Iterator[serve.Server]:
    server = serve.make_server(conn, app(port=0))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def test_serve_binds_loopback_only(running: serve.Server) -> None:
    server = running
    assert server.server_address[0] == "127.0.0.1"
    # Port 0 picks a free port; the guard then checks that real port.
    assert server.app.port == server.server_address[1] != 0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def test_serve_round_trip_over_socket(conn: psycopg.Connection, running: serve.Server) -> None:
    seeded = seed_filing(conn, ACC)
    server = running
    port = server.server_address[1]
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(f"http://127.0.0.1:{port}/")
    with pytest.raises(urllib.error.HTTPError) as redirect:
        opener.open(request)
    assert redirect.value.code == 303
    # The shareholder proposal (item 2) comes before the election (BR-76).
    assert redirect.value.headers["Location"] == f"/filing/{ACC}/item/{seeded.item_ids[1]}"

    page = opener.open(f"http://127.0.0.1:{port}/filing/{ACC}/item/{seeded.item_ids[0]}")
    assert page.status == 200
    assert "Election of Directors" in page.read().decode()

    evil = urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"Host": "evil.test"})
    with pytest.raises(urllib.error.HTTPError) as forbidden:
        opener.open(evil)
    assert forbidden.value.code == 403


def test_serve_post_over_socket_decides(conn: psycopg.Connection, running: serve.Server) -> None:
    seeded = seed_filing(conn, ACC)
    item = seeded.item_ids[0]
    row = conn.execute(
        "select id from item_texts where ballot_item_id = %s limit 1", (item,)
    ).fetchone()
    assert row is not None
    server = running
    port = server.server_address[1]
    body = f"token=test-token&at=/filing/{ACC}/item/{item}".encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/text/{row[0]}/approve",
        data=body,
        headers={"Origin": f"http://127.0.0.1:{port}"},
    )
    with pytest.raises(urllib.error.HTTPError) as redirect:
        urllib.request.build_opener(_NoRedirect).open(request)
    assert redirect.value.code == 303
    status = conn.execute("select review_status from item_texts where id = %s", row).fetchone()
    assert status == ("approved",)


def test_cli_serve_needs_reviewer(
    monkeypatch: pytest.MonkeyPatch, role_urls: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OBR_DATABASE_URL", role_urls["pipeline_rw"])
    monkeypatch.delenv("OBR_REVIEWER", raising=False)
    assert main(["review", "serve"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("review:") and "OBR_REVIEWER" in err


def test_regenerate_runner_needs_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert serve.regenerate_runner() is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "  ")
    assert serve.regenerate_runner() is None


def test_shortcuts_js_is_served_and_pages_mark_targets(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn, ACC)
    script = get(conn, "/shortcuts.js")
    assert script.status == 200
    assert script.headers["Content-Type"].startswith("text/javascript")

    # The election (item 1) is shown second, after the shareholder proposal, so it has Previous.
    page = text(get(conn, f"/filing/{ACC}/item/{seeded.item_ids[0]}"))
    assert '<script src="/shortcuts.js" defer></script>' in page
    for key in ("approve-item", "approve", "reject", "edit", "fix", "skip", "prev"):
        assert f"data-key={key}" in page or f'data-key="{key}"' in page
    assert 'id="keys"' in page


def test_serve_refuses_an_oversized_body_without_reading_it(running: serve.Server) -> None:
    port = running.server_address[1]
    client = http.client.HTTPConnection("127.0.0.1", port)
    client.putrequest("POST", "/text/1/approve")
    client.putheader("Origin", f"http://127.0.0.1:{port}")
    client.putheader("Content-Length", "1000001")
    client.endheaders()  # the body is never sent: the server must not wait for it
    assert client.getresponse().status == 413
    client.close()


def test_serve_answers_500_when_the_database_fails(role_urls: dict[str, str]) -> None:
    closed = psycopg.connect(role_urls["pipeline_rw"])
    closed.close()
    server = serve.make_server(closed, app(port=0))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        with pytest.raises(urllib.error.HTTPError) as failed:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/")
        assert failed.value.code == 500
    finally:
        server.shutdown()
        server.server_close()


def test_regenerate_runner_with_a_key_calls_regenerate(
    monkeypatch: pytest.MonkeyPatch, conn: psycopg.Connection
) -> None:
    seen: list[int | None] = []

    def fake(
        c: object, client: object, settings: object, text_dir: object, limit: int | None
    ) -> RegenerateResult:
        seen.append(limit)
        return RegenerateResult(0, 0, [])

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(serve.regenerate_stage, "regenerate", fake)
    monkeypatch.setattr(serve, "extract_settings_from_env", lambda: None)
    monkeypatch.setattr(serve, "cache_dir_from_env", lambda: Path("/nonexistent"))

    runner = serve.regenerate_runner()

    assert runner is not None
    assert runner(conn, 2) == RegenerateResult(0, 0, [])
    assert seen == [2]


def test_cli_serve_prints_its_address_and_stops_on_ctrl_c(
    monkeypatch: pytest.MonkeyPatch, role_urls: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OBR_DATABASE_URL", role_urls["pipeline_rw"])
    monkeypatch.setenv("OBR_REVIEWER", "quinn")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def interrupted(self: serve.Server) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(serve.Server, "serve_forever", interrupted)

    assert main(["review", "serve", "--port", "0"]) == 0
    assert "Reviewing as quinn at http://127.0.0.1:" in capsys.readouterr().out


def test_an_idle_connection_does_not_block_other_requests(running: serve.Server) -> None:
    port = running.server_address[1]
    # Browsers open connections ahead of time and may send nothing on them.
    idle = socket.create_connection(("127.0.0.1", port))
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/review.css", timeout=3) as css:
            assert css.status == 200
    finally:
        idle.close()


@pytest.mark.parametrize("length", ["-1", "x"])
def test_a_bad_content_length_is_400(running: serve.Server, length: str) -> None:
    port = running.server_address[1]
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    client.putrequest("POST", "/publish")
    client.putheader("Origin", f"http://127.0.0.1:{port}")
    client.putheader("Content-Length", length)
    client.endheaders()
    assert client.getresponse().status == 400
    client.close()


def test_an_unexpected_error_is_a_500_page_not_an_empty_response(
    conn: psycopg.Connection,
) -> None:
    def broken(c: psycopg.Connection, limit: int) -> RegenerateResult:
        raise ConfigError("OBR_EXTRACT_EFFORT must be one of low, medium, high")

    server = serve.make_server(conn, app(port=0, regenerate=broken))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/regenerate",
            data=b"token=test-token&limit=1",
            headers={"Origin": f"http://127.0.0.1:{port}"},
        )
        with pytest.raises(urllib.error.HTTPError) as failed:
            urllib.request.urlopen(request, timeout=3)
        assert failed.value.code == 500
        assert "OBR_EXTRACT_EFFORT" in failed.value.read().decode()
        assert failed.value.headers["X-Frame-Options"] == "DENY"
    finally:
        server.shutdown()
        server.server_close()
