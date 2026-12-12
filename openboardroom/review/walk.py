"""The review dashboard's walk order (BR-71).

The walk visits the same things as `obr review next` (`session.run`), in the
same order. The queue's filings come oldest first. Within a filing, its items
with an open text come first, then its pending supplement changes, then the
decision on a filing in review. The reviewer's place is a `Position`, carried
in the URL, so skipping writes nothing and a restart loses nothing.
"""

import re
from dataclasses import dataclass
from typing import Literal

import psycopg

from openboardroom.review import store

Step = Literal["item", "changes", "decide"]

OPEN = ("pending", "needs_manual")

_PATH = re.compile(r"/filing/([0-9A-Za-z-]+)/(?:item/([0-9]+)|(changes)|(decide))")


@dataclass(frozen=True)
class Position:
    """One place in the walk.

    Attributes:
        accession: The filing.
        step: An item, the filing's pending changes, or the filing decision.
        item_id: The item, for ``step == "item"`` only.
    """

    accession: str
    step: Step
    item_id: int | None = None

    def path(self) -> str:
        """The dashboard URL path of this position."""
        if self.step == "item":
            return f"/filing/{self.accession}/item/{self.item_id}"
        return f"/filing/{self.accession}/{self.step}"


def parse(path: str) -> Position | None:
    """Read a position from a URL path; None for anything that isn't one."""
    match = _PATH.fullmatch(path)
    if match is None:
        return None
    accession, item_id, changes, _decide = match.groups()
    if item_id is not None:
        return Position(accession, "item", int(item_id))
    return Position(accession, "changes" if changes else "decide")


def is_open(item: store.ItemView) -> bool:
    """True when one of the item's texts needs a decision, or a reader has reported it."""
    return bool(item.reports) or any(text.review_status in OPEN for text in item.texts)


def positions(view: store.FilingView) -> list[Position]:
    """The filing's open positions, in walk order."""
    found = [Position(view.accession, "item", item.id) for item in view.items if is_open(item)]
    if view.changes:
        found.append(Position(view.accession, "changes"))
    if view.stage == "in_review":
        found.append(Position(view.accession, "decide"))
    return found


def first(conn: psycopg.Connection, accession: str) -> Position:
    """The filing's first open position, or its decision page when nothing is open."""
    view = store.load(conn, accession)
    found = positions(view) if view is not None else []
    return found[0] if found else Position(accession, "decide")


def _key(view: store.FilingView, at: Position) -> tuple[int, int]:
    """Order positions within a filing: items by ballot order, then changes, then decide."""
    if at.step == "item":
        ids = [item.id for item in view.items]
        return (0, ids.index(at.item_id) if at.item_id in ids else len(ids))
    return (1, 0) if at.step == "changes" else (2, 0)


def _queue_order(conn: psycopg.Connection, at: str) -> tuple[list[str], list[str]]:
    """Split the queue's accessions into those after ``at`` and those before it.

    ``at`` itself is in neither list. A filing that has left the queue (cleared,
    say) keeps its place by ``filed_at``, as the queue orders it; filings with open
    reports come first, as the queue puts them first.
    """
    queued = store.queue(conn)
    accessions = [q.accession for q in queued]
    if at in accessions:
        index = accessions.index(at)
        return accessions[index + 1 :], accessions[:index]
    rows = conn.execute(
        "select accession from filings where (filed_at, id) > "
        "(select filed_at, id from filings where accession = %s) and accession = any(%s)",
        (at, accessions),
    ).fetchall()
    later = {accession for (accession,) in rows}
    # Reported filings lead the queue whatever their filed_at, so they always come next.
    reported = [q.accession for q in queued if q.open_reports]
    rest = [q.accession for q in queued if not q.open_reports]
    return (
        reported + [a for a in rest if a in later],
        [a for a in rest if a not in later],
    )


def next_after(conn: psycopg.Connection, at: Position | None) -> Position | None:
    """The next open position after ``at``, wrapping round to the start of the queue.

    Args:
        conn: Database connection.
        at: Where the reviewer is; None to start at the beginning.

    Returns:
        The next open position. That is ``at`` itself only when nothing else
        is open, and None when nothing at all is open.
    """
    if at is None:
        for queued in store.queue(conn):
            view = store.load(conn, queued.accession)
            found = positions(view) if view is not None else []
            if found:
                return found[0]
        return None
    here = store.load(conn, at.accession)
    own = positions(here) if here is not None else []
    if here is not None:
        key = _key(here, at)
        after = [p for p in own if _key(here, p) > key]
        if after:
            return after[0]
    later, earlier = _queue_order(conn, at.accession)
    for accession in later + earlier:
        view = store.load(conn, accession)
        found = positions(view) if view is not None else []
        if found:
            return found[0]
    return own[0] if own else None


def previous_item(view: store.FilingView, at: Position) -> Position | None:
    """The item before ``at`` in the filing, open or not; None at the first item."""
    ids = [item.id for item in view.items]
    if at.step != "item":
        return Position(view.accession, "item", ids[-1]) if ids else None
    index = ids.index(at.item_id) if at.item_id in ids else 0
    return Position(view.accession, "item", ids[index - 1]) if index > 0 else None
