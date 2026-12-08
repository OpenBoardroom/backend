"""Call the review dashboard's request handler directly, as a browser on localhost would."""

from datetime import UTC, datetime
from urllib.parse import parse_qs

import psycopg

from openboardroom.review.web import App, Request, Response, handle

PORT = 8790
TOKEN = "test-token"
HOST = f"127.0.0.1:{PORT}"
ORIGIN = f"http://{HOST}"
REVIEWER = "quinn"


def app(**overrides: object) -> App:
    """An App for tests: fixed token, port and clock, and no regenerate unless given."""
    fields: dict[str, object] = {
        "reviewer": REVIEWER,
        "port": PORT,
        "token": TOKEN,
        "regenerate": None,
        "now": lambda: datetime(2026, 12, 7, tzinfo=UTC),
    }
    fields.update(overrides)
    return App(**fields)  # type: ignore[arg-type]


def get(
    conn: psycopg.Connection, path: str, *, host: str = HOST, application: App | None = None
) -> Response:
    """A GET with the given Host."""
    return handle(conn, application or app(), Request("GET", path, {"host": host}, {}))


def post(
    conn: psycopg.Connection,
    path: str,
    form: dict[str, str | list[str]] | None = None,
    *,
    headers: dict[str, str] | None = None,
    token: str | None = TOKEN,
    application: App | None = None,
) -> Response:
    """A POST from the dashboard's own page, unless ``headers`` or ``token`` say otherwise."""
    fields = {k: v if isinstance(v, list) else [v] for k, v in (form or {}).items()}
    if token is not None:
        fields["token"] = [token]
    sent = {"host": HOST, "origin": ORIGIN} if headers is None else headers
    return handle(conn, application or app(), Request("POST", path, sent, fields))


def text(response: Response) -> str:
    """The response body as text."""
    return response.body.decode()


def location(response: Response) -> str:
    """Where a redirect points."""
    assert response.status == 303, (response.status, text(response))
    return response.headers["Location"]


def error_of(response: Response) -> str | None:
    """The error message a redirect carries, if any."""
    query = location(response).partition("?")[2]
    return parse_qs(query).get("error", [None])[0]
