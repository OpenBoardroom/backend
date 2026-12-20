"""The review dashboard's request handler (BR-71).

`handle` turns one request into one response. Tests call it directly, and
`serve.py` adapts it to `http.server`. The guard runs before any routing, so
a request that fails it never reaches the database. Decisions go through
`review/store.py`; this module holds no review rule of its own beyond which
texts the page offers to act on.
"""

import hmac
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from urllib.parse import parse_qs, urlencode, urlsplit

import psycopg

from openboardroom.pipeline import publish as publish_stage
from openboardroom.pipeline import regenerate as regenerate_stage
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
    if path == "/shortcuts.js":
        return _asset("shortcuts.js", "text/javascript; charset=utf-8")
    if path == "/":
        return _go(conn, app, walk.next_after(conn, None))
    if path == "/regenerate":
        return _respond(200, _regenerate_page(conn, app))
    if path == "/publish":
        return _respond(200, _publish_page(conn, app))
    if path in ("/regenerate/done", "/publish/done"):
        title = "Regenerated" if path.startswith("/regenerate") else "Published"
        frame = Frame(store.queue(conn), app.token)
        page = pages.result_page(title, _field(query, "summary"), query.get("failed", []), frame)
        return _respond(200, page)
    if path == "/next":
        after, tier = walk.parse(_field(query, "after")), _tier(query)
        return _go(conn, app, walk.next_after(conn, after, tier), after, tier)
    if path.startswith("/filing/") and path.count("/") == 2:
        accession = path.removeprefix("/filing/")
        if store.load(conn, accession) is None:
            raise _NotFound(f"No filing {accession}.")
        return _redirect(walk.first(conn, accession).path())
    at = walk.parse(path)
    if at is None:
        raise _NotFound(f"No page at {path}.")
    page = _position_page(conn, app, at, _field(query, "error") or None, _tier(query))
    return _respond(200, page)


def _tier(values: Mapping[str, list[str]]) -> int | None:
    """The arrival tier a link or form carried, or None for none or junk."""
    raw = _field(values, "tier")
    return int(raw) if raw in ("1", "2", "3", "4") else None


def _href(to: Position, tier: int | None, **query: str) -> str:
    """A position's path, with the arrival tier and any other query values."""
    values = {**query, **({"tier": str(tier)} if tier is not None else {})}
    return f"{to.path()}?{urlencode(values)}" if values else to.path()


def _onward(to: Position, at: Position | None, tier: int | None) -> str:
    """Where the walk goes next: the arrival tier stays with its filing only."""
    return _href(to, tier if at is not None and to.accession == at.accession else None)


def _go(
    conn: psycopg.Connection,
    app: App,
    to: Position | None,
    at: Position | None = None,
    tier: int | None = None,
) -> Response:
    if to is None:
        frame = Frame(store.queue(conn), app.token)
        return _respond(200, pages.message_page("Review", EMPTY, frame))
    return _redirect(_onward(to, at, tier))


def _load(conn: psycopg.Connection, accession: str) -> store.FilingView:
    view = store.load(conn, accession)
    if view is None:
        raise _NotFound(f"No filing {accession}.")
    return view


def _next_href(at: Position, tier: int | None) -> str:
    """The Skip (or Keep) link: the walk after ``at``, in its arrival tier."""
    values = {"after": at.path(), **({"tier": str(tier)} if tier is not None else {})}
    return f"/next?{urlencode(values)}"


def _nav(view: store.FilingView, at: Position, tier: int | None) -> str:
    links: list[str] = []
    previous = walk.previous_item(view, at)
    if previous is not None:
        href = esc(_href(previous, tier))
        links.append(f'<a rel=prev data-key=prev href="{href}">← Previous</a>')
    links.append(f'<a rel=next data-key=skip href="{esc(_next_href(at, tier))}">Skip →</a>')
    return f'<p class="nav">{" · ".join(links)}</p>'


def _position_page(
    conn: psycopg.Connection, app: App, at: Position, error: str | None, tier: int | None
) -> str:
    view = _load(conn, at.accession)
    queued = store.queue(conn)
    if tier is None:
        # Arriving now: the filing's current tier becomes its arrival tier.
        tier = next((q.tier for q in queued if q.accession == at.accession), None)
    frame = Frame(queued, app.token, at, error, tier)
    if at.step == "item":
        item = next((i for i in view.items if i.id == at.item_id), None)
        if item is None:
            raise _NotFound(f"No item {at.item_id} in filing {at.accession}.")
        texts = [
            pages.text_block(t, n, pages.text_actions(t, frame, reported=bool(item.reports)))
            for n, t in enumerate(item.texts, start=1)
        ]
        actions = pages.approve_item_form(item, frame) + pages.fix_form(
            f"/item/{item.id}/fix", store.FIXABLE_ITEM_FIELDS, frame, key="fix"
        )
        nav = _nav(view, at, tier)
        return pages.item_page(view, item, frame, texts=texts, actions=actions, nav=nav)
    if at.step == "changes":
        blocks = [pages.change_block(c, pages.change_actions(c, frame)) for c in view.changes]
        return pages.changes_page(view, frame, blocks, _nav(view, at, tier))
    keep = _next_href(at, tier)
    actions = pages.filing_actions(view, frame, keep) if view.stage == "in_review" else ""
    return pages.decide_page(view, frame, "", actions + _nav(view, at, tier))


Form = Mapping[str, list[str]]
Action = Callable[[psycopg.Connection, App, re.Match[str], Form], object]


def _open_text(conn: psycopg.Connection, text_id: int) -> None:
    """Refuse a text that isn't the latest version of its kind, or isn't open.

    The dashboard edits only open texts (spec, Quinn 2026-12-07): a correction
    to an approved text stays a deliberate CLI act.
    """
    row = conn.execute(
        "select t.review_status, t.version = (select max(version) from item_texts "
        "where ballot_item_id = t.ballot_item_id and kind = t.kind) "
        "from item_texts t where t.id = %s",
        (text_id,),
    ).fetchone()
    if row is None or not row[1] or row[0] not in walk.OPEN:
        raise store.ReviewError(f"text {text_id} is not open")


def _edit(conn: psycopg.Connection, app: App, match: re.Match[str], form: Form) -> object:
    text_id = int(match[1])
    with conn.transaction():
        _open_text(conn, text_id)
        return store.edit_text(
            conn, text_id, _field(form, "body"), app.reviewer, _field(form, "reason")
        )


def _correct(conn: psycopg.Connection, app: App, match: re.Match[str], form: Form) -> object:
    """Correct an approved text, only while a reader's report on its item is open."""
    text_id = int(match[1])
    with conn.transaction():
        row = conn.execute(
            "select t.review_status, t.version = (select max(version) from item_texts "
            "where ballot_item_id = t.ballot_item_id and kind = t.kind), "
            "(select count(*) from reader_reports r where r.ballot_item_id = t.ballot_item_id "
            "and r.status = 'open') from item_texts t where t.id = %s",
            (text_id,),
        ).fetchone()
        if row is None or not row[1] or row[0] != "approved":
            raise store.ReviewError(f"text {text_id} is not an approved text to correct")
        if not row[2]:
            raise store.ReviewError(f"the item of text {text_id} has no open reports")
        return store.edit_text(
            conn, text_id, _field(form, "body"), app.reviewer, _field(form, "reason")
        )


def _approve_item(conn: psycopg.Connection, app: App, match: re.Match[str], form: Form) -> object:
    """Approve exactly the texts the page displayed, all or none."""
    item_id = int(match[1])
    ids = [int(v) for v in form.get("texts", []) if v.isascii() and v.isdecimal()]
    if not ids:
        raise store.ReviewError("no texts to approve")
    with conn.transaction():
        for text_id in ids:
            row = conn.execute(
                "select ballot_item_id from item_texts where id = %s", (text_id,)
            ).fetchone()
            if row is None or row[0] != item_id:
                raise store.ReviewError(f"text {text_id} is not a text of item {item_id}")
            store.approve_text(conn, text_id, app.reviewer)
    return ids


_ACTIONS: list[tuple[re.Pattern[str], Action]] = [
    (re.compile(r"/text/([0-9]+)/approve"),
     lambda c, a, m, f: store.approve_text(c, int(m[1]), a.reviewer)),
    (re.compile(r"/text/([0-9]+)/reject"),
     lambda c, a, m, f: store.reject_text(c, int(m[1]), a.reviewer, _field(f, "reason"))),
    (re.compile(r"/text/([0-9]+)/edit"), _edit),
    (re.compile(r"/text/([0-9]+)/correct"), _correct),
    (re.compile(r"/report/([0-9]+)/resolve"),
     lambda c, a, m, f: store.resolve_report(c, int(m[1]), _field(f, "status"), a.reviewer,
                                             _field(f, "note"))),
    (re.compile(r"/item/([0-9]+)/reports/resolve"),
     lambda c, a, m, f: store.resolve_item_reports(c, int(m[1]), _field(f, "status"), a.reviewer,
                                                   _field(f, "note"))),
    (re.compile(r"/item/([0-9]+)/approve"), _approve_item),
    (re.compile(r"/item/([0-9]+)/fix"),
     lambda c, a, m, f: store.fix_item(c, int(m[1]), _field(f, "field"), _field(f, "value"),
                                       a.reviewer, _field(f, "reason"))),
    (re.compile(r"/filing/([0-9A-Za-z-]+)/fix-meeting"),
     lambda c, a, m, f: store.fix_meeting(c, m[1], _field(f, "field"), _field(f, "value"),
                                          a.reviewer, _field(f, "reason"))),
    (re.compile(r"/change/([0-9]+)/apply"),
     lambda c, a, m, f: store.apply_change(c, int(m[1]), a.reviewer, _field(f, "reason"))),
    (re.compile(r"/change/([0-9]+)/reject"),
     lambda c, a, m, f: store.reject_change(c, int(m[1]), a.reviewer, _field(f, "reason"))),
    (re.compile(r"/filing/([0-9A-Za-z-]+)/clear"),
     lambda c, a, m, f: store.clear(c, m[1], a.reviewer, _field(f, "reason"))),
    (re.compile(r"/filing/([0-9A-Za-z-]+)/requeue"),
     lambda c, a, m, f: store.requeue(c, m[1], a.reviewer, _field(f, "reason"))),
    (re.compile(r"/filing/([0-9A-Za-z-]+)/set-aside"),
     lambda c, a, m, f: store.set_aside(c, m[1], a.reviewer, _field(f, "meeting_date"),
                                        _field(f, "reason"))),
]  # fmt: skip


_NO_KEY = "ANTHROPIC_API_KEY is not set; regenerate is unavailable."
REGENERATE_LIMIT = 5


def _regenerate_page(conn: psycopg.Connection, app: App) -> str:
    frame = Frame(store.queue(conn), app.token)
    if app.regenerate is None:
        return pages.message_page("Regenerate rejected texts", _NO_KEY, frame)
    count = len(regenerate_stage.filings_to_regenerate(conn, None))
    calls = min(REGENERATE_LIMIT, count)
    return pages.regenerate_page(frame, count, calls, REGENERATE_LIMIT)


def _publish_page(conn: psycopg.Connection, app: App) -> str:
    row = conn.execute(
        "select count(*) from filings where stage = 'checked' and form = 'DEF 14A'"
    ).fetchone()
    return pages.publish_page(Frame(store.queue(conn), app.token), row[0] if row else 0)


def _run_regenerate(conn: psycopg.Connection, app: App, form: Form) -> Response:
    raw = _field(form, "limit")
    if app.regenerate is None or not raw.isdecimal() or not raw.isascii() or int(raw) < 1:
        frame = Frame(store.queue(conn), app.token)
        message = _NO_KEY if app.regenerate is None else "The limit must be a whole number from 1."
        return _respond(400, pages.message_page("Regenerate rejected texts", message, frame))
    result = app.regenerate(conn, int(raw))
    summary = f"{result.filings} filings, {result.texts} texts, {len(result.failed)} failed"
    # Redirect to the result, so reloading it can't run (and pay for) the batch again.
    shown = [("summary", summary), *(("failed", f) for f in result.failed[:_FAILURES_SHOWN])]
    return _redirect(f"/regenerate/done?{urlencode(shown)}")


_FAILURES_SHOWN = 50


def _run_publish(conn: psycopg.Connection, app: App) -> Response:
    result = publish_stage.publish(conn, app.now())
    summary = f"{result.filings} filings, {result.items} items, {result.results} results"
    return _redirect(f"/publish/done?{urlencode({'summary': summary})}")


def _post(conn: psycopg.Connection, app: App, path: str, form: Form) -> Response:
    if path == "/regenerate":
        return _run_regenerate(conn, app, form)
    if path == "/publish":
        return _run_publish(conn, app)
    found = next(
        ((m, action) for pattern, action in _ACTIONS if (m := pattern.fullmatch(path))), None
    )
    if found is None:
        raise _NotFound(f"No action at {path}.")
    match, action = found
    at, tier = walk.parse(_field(form, "at")), _tier(form)
    try:
        action(conn, app, match, form)
    except store.ReviewError as error:
        if at is None:
            return _redirect(f"/?{urlencode({'error': str(error)})}")
        return _redirect(_href(at, tier, error=str(error)))
    return _redirect(_after(conn, at, tier))


def _after(conn: psycopg.Connection, at: Position | None, tier: int | None) -> str:
    """Where a decision leads: the same position while it is open, else the next one.

    The decision may have moved the filing to another tier; ``tier``, the one it
    had on arrival, keeps the walk going through the rest of that tier.
    """
    if at is None:
        return "/"
    view = store.load(conn, at.accession)
    if view is not None and at in walk.positions(view):
        return _href(at, tier)
    following = walk.next_after(conn, at, tier)
    return _onward(following, at, tier) if following is not None else "/"
