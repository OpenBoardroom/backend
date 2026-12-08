"""`obr review serve`: the review dashboard on this machine only (BR-71).

It binds 127.0.0.1 and nothing else, and has no option to change that. The
request guard in `web.py` also rejects other Host names and cross-site
posts, which binding alone doesn't stop. Hosting it for other reviewers is
a separate decision (spec: local review dashboard, Non-goals).
"""

import argparse
import os
import secrets
import sys
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from urllib.parse import parse_qs

import anthropic
import psycopg

from openboardroom.config import (
    ConfigError,
    cache_dir_from_env,
    extract_settings_from_env,
    review_settings_from_env,
)
from openboardroom.pipeline import regenerate as regenerate_stage
from openboardroom.pipeline.regenerate import RegenerateResult
from openboardroom.review.web import SECURITY_HEADERS, App, Request, Response, handle

DEFAULT_PORT = 8790
_MAX_BODY = 1_000_000  # bytes; an edited text is far smaller


class Server(ThreadingHTTPServer):
    """An HTTP server holding the dashboard's connection and settings.

    Each connection gets a thread, so a connection a browser opens ahead of
    time and leaves idle can't block the page. Requests still use the one
    database connection one at a time, under ``lock``.
    """

    daemon_threads = True

    def __init__(self, conn: psycopg.Connection, app: App) -> None:
        """Bind 127.0.0.1 on ``app.port``; the connection serves every request."""
        super().__init__(("127.0.0.1", app.port), _Handler)
        self.conn = conn
        self.lock = threading.Lock()
        # Port 0 asks for a free port; the guard must check the one we got.
        self.app = replace(app, port=self.server_address[1])


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 (http.server's naming)
        self._answer("GET", {})

    def do_POST(self) -> None:  # noqa: N802
        raw = self.headers.get("Content-Length") or "0"
        length = int(raw) if raw.isascii() and raw.isdecimal() else -1
        if length < 0:
            self._send(_plain(400, "Bad Content-Length"))
            return
        if length > _MAX_BODY:
            self._send(_plain(413, "Too large"))
            return
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        self._answer("POST", parse_qs(body, keep_blank_values=True))

    def _answer(self, method: str, form: dict[str, list[str]]) -> None:
        headers = {name.lower(): value for name, value in self.headers.items()}
        request = Request(method, self.path, headers, form)
        server = cast(Server, self.server)
        try:
            with server.lock:
                response = handle(server.conn, server.app, request)
        except Exception as error:  # noqa: BLE001 - show the reviewer what failed, never a blank page
            response = _plain(500, f"Error: {type(error).__name__}: {error}")
        self._send(response)

    def _send(self, response: Response) -> None:
        self.send_response(response.status)
        for name, value in response.headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        self.wfile.write(response.body)


def _plain(status: int, message: str) -> Response:
    headers = {**SECURITY_HEADERS, "Content-Type": "text/plain; charset=utf-8"}
    return Response(status, headers, message.encode("utf-8"))


def make_server(conn: psycopg.Connection, app: App) -> Server:
    """Bind the dashboard to 127.0.0.1 on ``app.port`` (0 for any free port)."""
    return Server(conn, app)


def regenerate_runner() -> Callable[[psycopg.Connection, int], RegenerateResult] | None:
    """Regenerate with the configured model, or None when ``ANTHROPIC_API_KEY`` isn't set."""
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return None

    def run(conn: psycopg.Connection, limit: int) -> RegenerateResult:
        # The SDK reads ANTHROPIC_API_KEY itself; this costs money (one call per filing).
        return regenerate_stage.regenerate(
            conn,
            anthropic.Anthropic(),
            extract_settings_from_env(),
            cache_dir_from_env() / "text",
            limit=limit,
        )

    return run


def run(args: argparse.Namespace) -> int:
    """Serve the dashboard until Ctrl-C.

    Args:
        args: Parsed arguments; ``args.port`` is the port.

    Returns:
        0 on Ctrl-C, 1 when the settings are missing.
    """
    try:
        settings = review_settings_from_env()
    except ConfigError as error:
        print(f"review: {error}", file=sys.stderr)
        return 1
    app = App(
        reviewer=settings.reviewer,
        port=args.port,
        token=secrets.token_urlsafe(32),
        regenerate=regenerate_runner(),
        now=lambda: datetime.now(UTC),
    )
    # Autocommit: each decision commits on its own, as in `obr review next`.
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        server = make_server(conn, app)
        print(f"Reviewing as {settings.reviewer} at http://127.0.0.1:{server.app.port}/")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    return 0
