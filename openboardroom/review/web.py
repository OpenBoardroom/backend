"""The review dashboard's request handler (BR-71).

`handle` turns one request into one response. Tests call it directly, and
`serve.py` adapts it to `http.server`. The guard runs before any routing, so
a request that fails it never reaches the database. Decisions go through
`review/store.py`; this module holds no review rule of its own beyond which
texts the page offers to act on.
"""

import hmac
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from urllib.parse import parse_qs, urlencode, urlsplit

import psycopg

from openboardroom.pipeline.regenerate import RegenerateResult
from openboardroom.review import pages, store, walk
from openboardroom.review.pages import Frame, esc
from openboardroom.review.walk import Position

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; form-action 'self'; "
    "frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}
EMPTY = "The queue is empty."


@dataclass(frozen=True)
class Request:
    """One HTTP request.

    Attributes:
        method: ``GET`` or ``POST``.
        path: The path, with its query string.
        headers: Header values by lowercased name.
        form: The parsed urlencoded body; empty for a GET.
    """

    method: str
    path: str
    headers: Mapping[str, str]
    form: Mapping[str, list[str]]


@dataclass(frozen=True)
class Response:
    """One HTTP response."""

    status: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class App:
    """The server's fixed settings.

    Attributes:
        reviewer: Who every decision is recorded as (``OBR_REVIEWER``).
        port: The port served on, for the Host and Origin checks.
        token: The form token made when the server started.
        regenerate: Runs regenerate on at most N filings; None without an API key.
        now: The clock, for publish.
    """

    reviewer: str
    port: int
    token: str
    regenerate: Callable[[psycopg.Connection, int], RegenerateResult] | None
    now: Callable[[], datetime]

    def origins(self) -> tuple[str, str]:
        """The two origins the dashboard is served from."""
        return (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}")


def _respond(status: int, body: str, content_type: str = "text/html; charset=utf-8") -> Response:
    return Response(
        status, {**SECURITY_HEADERS, "Content-Type": content_type}, body.encode("utf-8")
    )


def _redirect(to: str) -> Response:
    return Response(303, {**SECURITY_HEADERS, "Location": to}, b"")


def _forbidden() -> Response:
    return _respond(403, "Forbidden", "text/plain; charset=utf-8")


def _host_ok(app: App, request: Request) -> bool:
    host = request.headers.get("host", "")
    return host in (f"127.0.0.1:{app.port}", f"localhost:{app.port}")


def _post_ok(app: App, request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is not None:
        same = origin in app.origins()
    else:
        referer = request.headers.get("referer", "")
        same = any(referer.startswith(o + "/") for o in app.origins())
    sent = request.form.get("token", [""])
    return same and len(sent) == 1 and hmac.compare_digest(sent[0], app.token)


def _field(form: Mapping[str, list[str]], name: str) -> str:
    values = form.get(name, [])
    return values[0] if values else ""


class _NotFound(Exception):
    """The page names something that doesn't exist."""


def handle(conn: psycopg.Connection, app: App, request: Request) -> Response:
    """Answer one request.

    Args:
        conn: Database connection, in autocommit mode outside tests.
        app: The server's settings.
        request: The request.

    Returns:
        The response: 403 for a request that fails the guard, without
        touching the database.
    """
    if not _host_ok(app, request):
        return _forbidden()
    if request.method == "POST" and not _post_ok(app, request):
        return _forbidden()
    url = urlsplit(request.path)
    query = parse_qs(url.query)
    try:
        if request.method == "GET":
            return _get(conn, app, url.path, query)
        if request.method == "POST":
            return _post(conn, app, url.path, request.form)
        return _respond(405, "Method not allowed", "text/plain; charset=utf-8")
    except _NotFound as missing:
        frame = Frame(store.queue(conn), app.token)
        return _respond(404, pages.message_page("Not found", str(missing), frame))


def _asset(name: str, content_type: str) -> Response:
    body = resources.files("openboardroom.review").joinpath(name).read_text("utf-8")
    return _respond(200, body, content_type)


def _get(conn: psycopg.Connection, app: App, path: str, query: Mapping[str, list[str]]) -> Response:
    if path == "/review.css":
        return _asset("review.css", "text/css; charset=utf-8")
    if path == "/":
        return _go(conn, app, walk.next_after(conn, None))
    if path == "/next":
        return _go(conn, app, walk.next_after(conn, walk.parse(_field(query, "after"))))
    if path.startswith("/filing/") and path.count("/") == 2:
        accession = path.removeprefix("/filing/")
        if store.load(conn, accession) is None:
            raise _NotFound(f"No filing {accession}.")
        return _redirect(walk.first(conn, accession).path())
    at = walk.parse(path)
    if at is None:
        raise _NotFound(f"No page at {path}.")
    return _respond(200, _position_page(conn, app, at, _field(query, "error") or None))


def _go(conn: psycopg.Connection, app: App, to: Position | None) -> Response:
    if to is None:
        frame = Frame(store.queue(conn), app.token)
        return _respond(200, pages.message_page("Review", EMPTY, frame))
    return _redirect(to.path())


def _load(conn: psycopg.Connection, accession: str) -> store.FilingView:
    view = store.load(conn, accession)
    if view is None:
        raise _NotFound(f"No filing {accession}.")
    return view


def _nav(view: store.FilingView, at: Position) -> str:
    links: list[str] = []
    previous = walk.previous_item(view, at)
    if previous is not None:
        links.append(f'<a rel=prev data-key=prev href="{esc(previous.path())}">← Previous</a>')
    links.append(
        f'<a rel=next data-key=skip href="/next?{esc(urlencode({"after": at.path()}))}">Skip →</a>'
    )
    return f'<p class="nav">{" · ".join(links)}</p>'


def _position_page(conn: psycopg.Connection, app: App, at: Position, error: str | None) -> str:
    view = _load(conn, at.accession)
    frame = Frame(store.queue(conn), app.token, at, error)
    if at.step == "item":
        item = next((i for i in view.items if i.id == at.item_id), None)
        if item is None:
            raise _NotFound(f"No item {at.item_id} in filing {at.accession}.")
        texts = [pages.text_block(t, n, "") for n, t in enumerate(item.texts, start=1)]
        return pages.item_page(view, item, frame, texts=texts, nav=_nav(view, at))
    if at.step == "changes":
        blocks = [pages.change_block(c, "") for c in view.changes]
        return pages.changes_page(view, frame, blocks, _nav(view, at))
    return pages.decide_page(view, frame, "", _nav(view, at))


def _post(conn: psycopg.Connection, app: App, path: str, form: Mapping[str, list[str]]) -> Response:
    del conn, app, form
    raise _NotFound(f"No action at {path}.")
