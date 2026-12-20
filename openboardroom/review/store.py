"""Review queries and decisions (spec §7.2, §7.3).

Every decision runs in its own transaction, so a reviewer who quits halfway
keeps what they decided.
"""

import copy
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from openboardroom.extract.checks import iso_date
from openboardroom.extract.store import covered_by_index, set_stage
from openboardroom.reconcile import store as rstore

ITEM_COLUMNS = (
    "title", "type", "category", "effect", "lead_filer", "representative", "co_filers",
    "board_recommendation", "recommendation_quote", "vote_base", "vote_threshold_pct",
    "abstentions_count_against", "vote_standard_text", "vote_standard_quote", "request",
    "status", "source_quote",
)  # fmt: skip
MEETING_COLUMNS = (
    "kind", "meeting_date", "meeting_time", "format", "record_date", "shares_outstanding",
    "date_quote",
)  # fmt: skip

FIXABLE_ITEM_FIELDS = (
    "title", "type", "category", "effect", "lead_filer", "representative", "co_filers",
    "board_recommendation", "vote_base", "vote_threshold_pct", "abstentions_count_against",
    "vote_standard_text", "request", "status",
)  # fmt: skip
FIXABLE_MEETING_FIELDS = (
    "kind", "meeting_date", "meeting_time", "format", "record_date", "shares_outstanding",
)  # fmt: skip

# The latest version of each text kind per item.
_LATEST_TEXTS = """
    select distinct on (t.ballot_item_id, t.kind) t.*
    from item_texts t
    order by t.ballot_item_id, t.kind, t.version desc
"""
_KIND_ORDER = {"summary": 0, "proponent_argument": 1, "board_argument": 2}
# Pending changes on the meeting of filing ``f`` (spec §7.1).
_PENDING_CHANGES = """
    select count(*) from pending_changes pc join meetings pm on pm.id = pc.meeting_id
    where pm.proxy_filing_id = f.id and pc.status = 'pending'
"""
# Open reader reports on the items of filing ``f``.
_OPEN_REPORTS = """
    from reader_reports rr
    join ballot_items rb on rb.id = rr.ballot_item_id
    join meetings rm on rm.id = rb.meeting_id
    where rm.proxy_filing_id = f.id and rr.status = 'open'
"""
# The oldest report on filing %s that was open when its newest report came in.
_ARRIVAL_REPORT = """
    with r as (
        select rr.received_at, rr.status, rr.resolved_at
        from reader_reports rr
        join ballot_items rb on rb.id = rr.ballot_item_id
        join meetings rm on rm.id = rb.meeting_id
        where rm.proxy_filing_id = %s
    )
    select min(received_at) as at from r
    where status = 'open' or resolved_at >= (select max(received_at) from r)
"""
RESOLVE_STATUSES = ("fixed", "no_change", "spam")


class ReviewError(Exception):
    """A decision that can't be made as asked; nothing was written."""


@dataclass(frozen=True)
class QueuedFiling:
    """A filing waiting for review.

    Attributes:
        filing_id: The filing.
        accession: Its accession number.
        ticker: The company's ticker.
        stage: ``in_review``, ``checked``, or ``published``.
        pending_texts: Latest-version texts still pending.
        needs_manual: Latest-version texts rejected twice, waiting to be written by hand.
        pending_changes: Changes from supplements waiting for a decision.
        open_reports: Reader reports on the filing's items, not yet resolved.
        tier: Its triage tier, 1 to 4 (see ``queue``).
        meeting_date: Its meeting's date, or None.
        key: Its ``order_key`` in its tier; the queue is sorted by it.
    """

    filing_id: int
    accession: str
    ticker: str
    stage: str
    pending_texts: int
    needs_manual: int
    pending_changes: int = 0
    open_reports: int = 0
    tier: int = 4
    meeting_date: date | None = None
    key: tuple[Any, ...] = field(default=(), repr=False, compare=False)


@dataclass(frozen=True)
class TextView:
    """The latest version of one item text."""

    id: int
    kind: str
    version: int
    body: str | None
    origin: str
    review_status: str


@dataclass(frozen=True)
class Report:
    """A reader's report that something on an item is wrong.

    Attributes:
        id: The report.
        part: ``summary``, ``proponent_argument``, ``board_argument``, or ``facts``.
        body: What the reader wrote. Untrusted text.
        source_url: A link the reader gave, or None. Untrusted; never render it as a link.
        received_at: When it arrived.
    """

    id: int
    part: str
    body: str
    source_url: str | None
    received_at: datetime


@dataclass(frozen=True)
class ItemView:
    """One ballot item as a reviewer sees it.

    Attributes:
        id: The item.
        number: The number as printed (``"2a"`` for a lettered vote).
        fields: The item's columns named in ``ITEM_COLUMNS``.
        nominees: Director nominees, in order.
        texts: The latest version of each text kind, summary first.
        published: True when its facts are public.
        reports: Its open reader reports, oldest first.
    """

    id: int
    number: str
    fields: dict[str, Any]
    nominees: list[str]
    texts: list[TextView]
    published: bool
    reports: list[Report] = field(default_factory=lambda: [])


@dataclass(frozen=True)
class ChangeView:
    """A pending change to a meeting's ballot, from a supplement.

    Attributes:
        id: The pending change.
        item_id: The item it changes; None for an added item.
        item_number: That item's number as printed; None for an added item.
        field: ``status``, ``board_recommendation``, ``nominees``, an amended
            field, or ``item`` for an added item.
        proposed: The proposed value: a nominee list, a value, or the added item.
        source_quote: The supplement's words stating the change.
        supplement_accession: The supplement.
        supplement_url: Its EDGAR document, for quote links.
        status: ``pending``, ``applied``, or ``rejected``.
    """

    id: int
    item_id: int | None
    item_number: str | None
    field: str
    proposed: Any
    source_quote: str | None
    supplement_accession: str
    supplement_url: str
    status: str


@dataclass(frozen=True)
class FilingView:
    """A filing with everything a reviewer needs.

    Attributes:
        filing_id: The filing.
        accession: Its accession number.
        ticker: The company's ticker.
        stage: Its pipeline stage.
        source_url: The EDGAR document.
        meeting: The meeting's columns named in ``MEETING_COLUMNS``, or None.
        items: Its ballot items, in id order (the ballot's order).
        failed_checks: ``(check, detail)`` for each check the latest llm or
            supplement run failed, and ``("run failed", detail)`` (or
            ``"run refused"``) when that run itself failed or was refused.
        changes: Pending changes to the meeting's ballot, oldest first.
        results: For an 8-K, its latest reconcile run's read (meeting date and
            per-item counts and outcomes); None otherwise.
    """

    filing_id: int
    accession: str
    ticker: str
    stage: str
    source_url: str
    meeting: dict[str, Any] | None
    items: list[ItemView]
    failed_checks: list[tuple[str, str]]
    changes: list[ChangeView] = field(default_factory=lambda: [])
    results: dict[str, Any] | None = None


# Per filing: what each tier test needs, and the fields ``order_key`` sorts on.
_TIER_FIELDS = f"""
    select f.id, f.accession, c.ticker, f.stage,
           count(t.id) filter (where t.review_status = 'pending') as pending,
           count(t.id) filter (where t.review_status = 'needs_manual') as manual,
           ({_PENDING_CHANGES}) as changes,
           (select count(*) {_OPEN_REPORTS}) as reports,
           count(t.id) filter (where t.review_status in ('pending', 'needs_manual')
                               and bi.type = 'shareholder') as shareholder_open,
           (select min(rr.received_at) {_OPEN_REPORTS}) as oldest_report,
           m.meeting_date, f.filed_at
    from filings f
    join companies c on c.id = f.company_id
    left join meetings m on m.proxy_filing_id = f.id
    left join ballot_items bi on bi.meeting_id = m.id
    left join ({_LATEST_TEXTS}) t on t.ballot_item_id = bi.id
"""
# The earliest time, so a tier-1 filing with no open report left sorts first.
_EARLIEST = datetime.min.replace(tzinfo=UTC)


def new_york_today() -> date:
    """Today's date in New York, where the meetings' dates are stated."""
    return datetime.now(ZoneInfo("America/New_York")).date()


def _tier(row: dict[str, Any], today: date) -> int:
    if row["reports"]:
        return 1
    if row["stage"] == "in_review" or row["changes"]:
        return 2
    held = row["meeting_date"] is None or row["meeting_date"] < today
    return 3 if row["shareholder_open"] and not held else 4


def order_key(
    tier: int,
    oldest_report: datetime | None,
    meeting_date: date | None,
    filed_at: datetime,
    filing_id: int,
    today: date,
) -> tuple[Any, ...]:
    """The queue's sort key for a filing in ``tier`` (spec goal 4).

    Tier 1 sorts by oldest open report, tier 2 by filing, and tier 3 by soonest
    meeting. Tier 4 puts upcoming meetings soonest first, then held meetings
    most recent first, then filings with no meeting. Ties break on
    ``filed_at``, then id. Keys of different tiers differ in their first
    element, so their other elements are never compared.

    Args:
        tier: The tier to sort the filing in.
        oldest_report: Its oldest open report's arrival; None for none.
        meeting_date: Its meeting's date, or None.
        filed_at: When it was filed.
        filing_id: The filing.
        today: Today, for which meetings are held.

    Returns:
        A tuple; a smaller tuple comes first.
    """
    tail = (filed_at, filing_id)
    if tier == 1:
        return (1, oldest_report or _EARLIEST, *tail)
    if tier == 2:
        return (2, *tail)
    if tier == 3:
        return (3, meeting_date or date.max, *tail)
    if meeting_date is None:
        return (4, 2, 0, *tail)
    if meeting_date >= today:
        return (4, 0, meeting_date.toordinal(), *tail)
    return (4, 1, -meeting_date.toordinal(), *tail)


def _row_key(row: dict[str, Any], tier: int, today: date) -> tuple[Any, ...]:
    return order_key(tier, row["oldest_report"], row["meeting_date"], row["filed_at"], row["id"],
                     today)  # fmt: skip


def queue(conn: psycopg.Connection, today: date | None = None) -> list[QueuedFiling]:
    """List filings waiting for review, in triage order.

    A filing waits when it is ``in_review``, when it is ``checked`` or
    ``published`` and a latest-version text is pending or needs manual writing,
    or when one of its items has an open reader report. It takes the first tier
    it matches:

    1. an open reader report;
    2. ``in_review``, or pending supplement changes;
    3. a pending or needs-manual text on a shareholder item, meeting not yet held;
    4. the rest.

    Args:
        conn: Database connection.
        today: Today, for which meetings are held; defaults to New York's date.

    Returns:
        The queue, by tier and then ``order_key``.
    """
    today = today or new_york_today()
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            f"""
            {_TIER_FIELDS}
            where f.stage in ('in_review', 'checked', 'published')
            group by f.id, c.ticker, m.meeting_date
            having f.stage = 'in_review'
                or count(t.id) filter (where t.review_status in ('pending', 'needs_manual')) > 0
                or ({_PENDING_CHANGES}) > 0
                or (select count(*) {_OPEN_REPORTS}) > 0
            """
        ).fetchall()
    queued: list[QueuedFiling] = []
    for row in rows:
        tier = _tier(row, today)
        queued.append(QueuedFiling(
            row["id"], row["accession"], row["ticker"], row["stage"], row["pending"],
            row["manual"], row["changes"], row["reports"], tier, row["meeting_date"],
            _row_key(row, tier, today),
        ))  # fmt: skip
    return sorted(queued, key=lambda q: q.key)


@dataclass(frozen=True)
class QueueCounts:
    """How much review is left.

    Attributes:
        in_review: Filings of any form at ``in_review``.
        shareholder_soon: Unchecked texts on shareholder items whose meeting is
            today or within the next 29 days (day 30 excluded).
        unchecked: All unchecked texts (``pending`` or ``needs_manual``, latest
            version) on ``checked`` and ``published`` filings.
    """

    in_review: int
    shareholder_soon: int
    unchecked: int


def queue_counts(conn: psycopg.Connection, today: date) -> QueueCounts:
    """Count what the queue still holds, for its progress line.

    Args:
        conn: Database connection.
        today: Today, from which the next 30 days run.

    Returns:
        The counts.
    """
    row = conn.execute(
        f"""
        select (select count(*) from filings where stage = 'in_review'),
               count(*) filter (where bi.type = 'shareholder'
                                and m.meeting_date >= %(today)s
                                and m.meeting_date < %(today)s + 30),
               count(*)
        from filings f
        join meetings m on m.proxy_filing_id = f.id
        join ballot_items bi on bi.meeting_id = m.id
        join ({_LATEST_TEXTS}) t on t.ballot_item_id = bi.id
        where f.stage in ('checked', 'published')
          and t.review_status in ('pending', 'needs_manual')
        """,
        {"today": today},
    ).fetchone()
    assert row is not None
    return QueueCounts(*row)


def arrival_key(
    conn: psycopg.Connection, accession: str, tier: int, today: date
) -> tuple[Any, ...] | None:
    """``order_key`` for a filing's stored fields under ``tier``, queued or not.

    The walk uses it to keep the place a filing had when the reviewer arrived,
    after a decision moved it to another tier or out of the queue.

    Tier 1 sorts on the oldest open report, which resolving a report changes,
    so for tier 1 the key is rebuilt from the database rather than carried in
    the dashboard's URLs (which carry only ``tier``): it takes the oldest of the
    reports that were open when the filing's newest report came in. Those are
    the open reports plus any resolved since, so a report resolved during the
    visit keeps its place, and one dealt with before the newest arrived
    doesn't count. One case still differs from the queue's key: a report
    resolved on an earlier visit, after a later report arrived that is still
    open. Its filing then sorts a little early, and the walk may revisit the
    tier-1 filings in between.

    Args:
        conn: Database connection.
        accession: The filing.
        tier: The tier it had on arrival.
        today: Today, for which meetings are held.

    Returns:
        The key, or None when no filing has that accession.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            f"{_TIER_FIELDS} where f.accession = %s group by f.id, c.ticker, m.meeting_date",
            (accession,),
        ).fetchone()
        if row is None:
            return None
        if tier == 1:
            report = cursor.execute(_ARRIVAL_REPORT, (row["id"],)).fetchone()
            assert report is not None  # an aggregate always returns a row
            row["oldest_report"] = report["at"]
    return _row_key(row, tier, today)


def load(conn: psycopg.Connection, accession: str) -> FilingView | None:
    """Load one filing for review.

    Args:
        conn: Database connection.
        accession: The filing's accession number.

    Returns:
        The filing, or None when no filing has that accession.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        filing = cursor.execute(
            "select f.id, f.accession, c.ticker, f.stage, f.source_url from filings f "
            "join companies c on c.id = f.company_id where f.accession = %s",
            (accession,),
        ).fetchone()
        if filing is None:
            return None
        meeting = cursor.execute(
            f"select id, {', '.join(MEETING_COLUMNS)} from meetings where proxy_filing_id = %s",
            (filing["id"],),
        ).fetchone()
        items = (
            cursor.execute(
                f"select id, number, published_at, {', '.join(ITEM_COLUMNS)} "
                "from ballot_items where meeting_id = %s order by id",
                (meeting["id"],),
            ).fetchall()
            if meeting
            else []
        )
        failed = cursor.execute(
            """
            select cr.check_name, cr.detail from check_results cr
            where cr.extraction_run_id = (
                select max(id) from extraction_runs
                where filing_id = %s and kind in ('llm', 'supplement', 'reconcile')
            ) and not cr.passed
            order by cr.id
            """,
            (filing["id"],),
        ).fetchall()
        # A failed run has no checks: its detail says why the filing is here,
        # such as a proxy too long to extract (BR-82). A refusal stored as a
        # failed check already says so.
        run = cursor.execute(
            "select status, detail from extraction_runs where filing_id = %s "
            "and kind in ('llm', 'supplement', 'reconcile') order by id desc limit 1",
            (filing["id"],),
        ).fetchone()
        views = [_item_view(cursor, row) for row in items]
        changes = (
            cursor.execute(
                """
                select pc.id, pc.ballot_item_id, bi.number, pc.field, pc.proposed,
                       pc.source_quote, s.accession, s.source_url, pc.status
                from pending_changes pc
                left join ballot_items bi on bi.id = pc.ballot_item_id
                join extraction_runs r on r.id = pc.extraction_run_id
                join filings s on s.id = r.filing_id
                where pc.meeting_id = %s and pc.status = 'pending'
                order by pc.id
                """,
                (meeting["id"],),
            ).fetchall()
            if meeting
            else []
        )
    if meeting is not None:
        del meeting["id"]
    return FilingView(
        filing["id"],
        filing["accession"],
        filing["ticker"],
        filing["stage"],
        filing["source_url"],
        meeting,
        views,
        [(row["check_name"], row["detail"] or "") for row in failed]
        + (
            [(f"run {run['status']}", run["detail"])]
            if not failed and run and run["status"] in ("failed", "refused") and run["detail"]
            else []
        ),
        [ChangeView(*row.values()) for row in changes],
        _latest_read(conn, filing["id"]),
    )


def _latest_read(conn: psycopg.Connection, filing_id: int) -> dict[str, Any] | None:
    """An 8-K's latest reconcile run output, with the match shown beside it, or None.

    Each read item gains ``stored_title`` (the stored item it matched) and each
    item and nominee ``computed_outcome``, when the stated date links a meeting.
    """
    row = conn.execute(
        "select r.output, f.company_id from extraction_runs r join filings f on f.id = r.filing_id "
        "where r.filing_id = %s and r.kind = 'reconcile' and r.output is not null "
        "order by r.id desc limit 1",
        (filing_id,),
    ).fetchone()
    if row is None:
        return None
    read = copy.deepcopy(cast(dict[str, Any], row[0]))
    day = iso_date(str(read.get("meeting_date")))
    meeting_id = rstore.meeting_for(conn, row[1], day) if day else None
    if meeting_id is None:
        return read
    meeting = rstore.items_for(conn, meeting_id)
    titles = {item.id: item.title for item in meeting.items}
    by_number = {item.number: item for item in meeting.items}
    computed = {(r.ballot_item_id, r.nominee_id): r.computed_outcome
                for r in rstore.match(read, meeting).rows}  # fmt: skip
    for entry in read.get("items", []):
        item = by_number.get(f"{entry['number']}{entry['part']}")
        if item is None:
            continue
        entry["stored_title"] = titles[item.id]
        entry["computed_outcome"] = computed.get((item.id, None))
        read_nominees = entry.get("nominees", [])
        pairs, _ = rstore.pair_nominees(item.nominees, [n["name"] for n in read_nominees], "")
        for index, nominee in enumerate(read_nominees):
            nid = pairs.get(index)
            nominee["computed_outcome"] = computed.get((item.id, nid)) if nid else None
    return read


def _item_view(cursor: psycopg.Cursor[dict[str, Any]], row: dict[str, Any]) -> ItemView:
    nominees = cursor.execute(
        "select name from nominees where ballot_item_id = %s order by position", (row["id"],)
    ).fetchall()
    texts = cursor.execute(
        f"select * from ({_LATEST_TEXTS}) t where t.ballot_item_id = %s", (row["id"],)
    ).fetchall()
    reports = cursor.execute(
        "select id, part, body, source_url, received_at from reader_reports "
        "where ballot_item_id = %s and status = 'open' order by received_at, id",
        (row["id"],),
    ).fetchall()
    return ItemView(
        row["id"],
        row["number"],
        {column: row[column] for column in ITEM_COLUMNS},
        [n["name"] for n in nominees],
        [
            TextView(t["id"], t["kind"], t["version"], t["body"], t["origin"], t["review_status"])
            for t in sorted(texts, key=lambda t: _KIND_ORDER[t["kind"]])
        ],
        row["published_at"] is not None,
        [Report(*r.values()) for r in reports],
    )


@dataclass(frozen=True)
class _Text:
    id: int
    item_id: int
    filing_id: int
    kind: str
    version: int
    body: str | None
    review_status: str
    latest: bool
    published: bool


def _text(conn: psycopg.Connection, text_id: int) -> _Text:
    row = conn.execute(
        """
        select t.id, t.ballot_item_id, m.proxy_filing_id, t.kind, t.version, t.body,
               t.review_status,
               t.version = (select max(version) from item_texts
                            where ballot_item_id = t.ballot_item_id and kind = t.kind),
               bi.published_at is not null
        from item_texts t
        join ballot_items bi on bi.id = t.ballot_item_id
        join meetings m on m.id = bi.meeting_id
        where t.id = %s
        for update of t
        """,
        (text_id,),
    ).fetchone()
    if row is None:
        raise ReviewError(f"no text with id {text_id}")
    return _Text(*row)


def _pending(text: _Text) -> None:
    if not text.latest:
        raise ReviewError(f"text {text.id} is not the latest version of its {text.kind}")
    if text.review_status != "pending":
        raise ReviewError(f"text {text.id} is not pending ({text.review_status})")


def _required_text(value: str, what: str) -> str:
    if not value.strip():
        raise ReviewError(f"a {what} is required")
    return value.strip()


def _record(
    conn: psycopg.Connection,
    filing_id: int,
    decision: str,
    reviewer: str,
    *,
    item_id: int | None = None,
    text_id: int | None = None,
    reason: str | None = None,
    before: object = None,
    after: object = None,
) -> int:
    row = conn.execute(
        """
        insert into reviews (filing_id, ballot_item_id, item_text_id, decision, reason,
                             reviewer, before, after)
        values (%s, %s, %s, %s, %s, %s, %s, %s)
        returning id
        """,
        (
            filing_id,
            item_id,
            text_id,
            decision,
            reason,
            reviewer,
            None if before is None else Jsonb(before),
            None if after is None else Jsonb(after),
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def _correct(
    conn: psycopg.Connection,
    item_id: int,
    field: str,
    before: object,
    after: object,
    reason: str,
    review_id: int,
) -> None:
    conn.execute(
        "insert into corrections (ballot_item_id, field, before, after, reason, review_id) "
        "values (%s, %s, %s, %s, %s, %s)",
        (item_id, field, Jsonb(before), Jsonb(after), reason, review_id),
    )


def approve_text(conn: psycopg.Connection, text_id: int, reviewer: str) -> int:
    """Approve the latest, pending version of a text.

    Args:
        conn: Database connection.
        text_id: The text.
        reviewer: Who decided.

    Returns:
        The review id.

    Raises:
        ReviewError: If there is no such text, or it isn't the latest pending version.
    """
    with conn.transaction():
        text = _text(conn, text_id)
        _pending(text)
        conn.execute("update item_texts set review_status = 'approved' where id = %s", (text_id,))
        review_id = _record(conn, text.filing_id, "approve", reviewer, item_id=text.item_id,
                            text_id=text_id)  # fmt: skip
        public = conn.execute(
            "select body from item_texts where ballot_item_id = %s and kind = %s "
            "and version < %s and review_status = 'approved' order by version desc limit 1",
            (text.item_id, text.kind, text.version),
        ).fetchone()
        if text.published and public is not None:
            # This version replaces a public text: that is a correction (spec §7.3).
            _correct(conn, text.item_id, text.kind, public[0], text.body, "approved a new version",
                     review_id)  # fmt: skip
        return review_id


def approve_item(conn: psycopg.Connection, item_id: int, reviewer: str) -> list[int]:
    """Approve every pending latest-version text of an item, empty ones included.

    Args:
        conn: Database connection.
        item_id: The ballot item.
        reviewer: Who decided.

    Returns:
        One review id per text approved, in kind order (summary first).
    """
    rows = conn.execute(
        f"select id, kind from ({_LATEST_TEXTS}) t "
        "where t.ballot_item_id = %s and t.review_status = 'pending'",
        (item_id,),
    ).fetchall()
    ordered = sorted(rows, key=lambda row: _KIND_ORDER[row[1]])
    with conn.transaction():
        return [approve_text(conn, text_id, reviewer) for text_id, _ in ordered]


def edit_text(conn: psycopg.Connection, text_id: int, body: str, reviewer: str, reason: str) -> int:
    """Replace the latest version of a text with the reviewer's own, which is approved.

    The model's text is kept. A pending one becomes ``rejected``; an approved
    one stays approved as history. When the item is public and an approved
    text changes, a correction is recorded.

    Args:
        conn: Database connection.
        text_id: The latest version of the text.
        body: The new text.
        reviewer: Who decided.
        reason: Why it changed.

    Returns:
        The review id.

    Raises:
        ReviewError: If the text isn't the latest version, or the body or reason is blank.
    """
    body, reason = _required_text(body, "body"), _required_text(reason, "reason")
    with conn.transaction():
        text = _text(conn, text_id)
        if not text.latest:
            raise ReviewError(f"text {text.id} is not the latest version of its {text.kind}")
        if text.review_status != "approved":
            conn.execute(
                "update item_texts set review_status = 'rejected' where id = %s", (text_id,)
            )
        row = conn.execute(
            "insert into item_texts (ballot_item_id, kind, version, body, origin, review_status) "
            "values (%s, %s, %s, %s, 'reviewer', 'approved') returning id",
            (text.item_id, text.kind, text.version + 1, body),
        ).fetchone()
        assert row is not None
        review_id = _record(
            conn, text.filing_id, "edit", reviewer, item_id=text.item_id, text_id=row[0],
            reason=reason, before={"body": text.body}, after={"body": body},
        )  # fmt: skip
        if text.published and text.review_status == "approved":
            _correct(conn, text.item_id, text.kind, text.body, body, reason, review_id)
        return review_id


def reject_text(conn: psycopg.Connection, text_id: int, reviewer: str, reason: str) -> int:
    """Reject the latest, pending version of a text, so it is regenerated.

    A text whose previous version was also rejected becomes ``needs_manual``
    instead: two rejections in a row mean a person writes it (spec §7.2).

    Args:
        conn: Database connection.
        text_id: The text.
        reviewer: Who decided.
        reason: What is wrong; the regeneration call is given it.

    Returns:
        The review id.

    Raises:
        ReviewError: If the text isn't the latest pending version, or the reason is blank.
    """
    reason = _required_text(reason, "reason")
    with conn.transaction():
        text = _text(conn, text_id)
        _pending(text)
        previous = conn.execute(
            "select review_status from item_texts "
            "where ballot_item_id = %s and kind = %s and version = %s",
            (text.item_id, text.kind, text.version - 1),
        ).fetchone()
        status = "needs_manual" if previous == ("rejected",) else "rejected"
        conn.execute("update item_texts set review_status = %s where id = %s", (status, text_id))
        return _record(conn, text.filing_id, "reject", reviewer, item_id=text.item_id,
                       text_id=text_id, reason=reason)  # fmt: skip


def _parse(field: str, value: str) -> object:
    """Parse a reviewer's value for ``field``; ``""`` means null (an empty list for co-filers)."""
    value = value.strip()
    if field == "co_filers":
        return [name.strip() for name in value.split(";") if name.strip()]
    if not value:
        return None
    if field == "vote_threshold_pct":
        try:
            return Decimal(value)
        except InvalidOperation:
            raise ReviewError(f"{field}: {value!r} is not a number") from None
    if field == "abstentions_count_against":
        if value.lower() not in ("true", "false"):
            raise ReviewError(f"{field}: give true or false, not {value!r}")
        return value.lower() == "true"
    if field in ("meeting_date", "record_date"):
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ReviewError(f"{field}: {value!r} is not a date (YYYY-MM-DD)") from None
    if field == "shares_outstanding":
        if not value.isdigit():
            raise ReviewError(f"{field}: {value!r} is not a whole number")
        return int(value)
    return value


def _json(value: object) -> object:
    """A column value as JSON: dates as ISO strings, decimals as numbers."""
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def _update(conn: psycopg.Connection, table: str, field: str, value: object, row_id: int) -> None:
    query = sql.SQL("update {} set {} = %s where id = %s").format(
        sql.Identifier(table), sql.Identifier(field)
    )
    try:
        with conn.transaction():
            conn.execute(query, (value, row_id))
    except (psycopg.errors.IntegrityError, psycopg.errors.DataError):
        raise ReviewError(f"{field}: {value!r} is not allowed") from None


def fix_item(
    conn: psycopg.Connection, item_id: int, field: str, value: str, reviewer: str, reason: str
) -> int:
    """Change one fact of a ballot item.

    Args:
        conn: Database connection.
        item_id: The ballot item.
        field: One of ``FIXABLE_ITEM_FIELDS``.
        value: The new value as typed: ``""`` for null, ``;`` between co-filers,
            ``true`` or ``false`` for abstentions.
        reviewer: Who decided.
        reason: Why.

    Returns:
        The review id. A correction is also written when the item is public.

    Raises:
        ReviewError: For an unknown item or field, a value the column rejects,
            or a blank reason. Nothing is written.
    """
    if field not in FIXABLE_ITEM_FIELDS:
        raise ReviewError(f"{field} can't be fixed; fixable: {', '.join(FIXABLE_ITEM_FIELDS)}")
    reason, parsed = _required_text(reason, "reason"), _parse(field, value)
    with conn.transaction():
        row = conn.execute(
            f"select m.proxy_filing_id, bi.published_at is not null, bi.{field} "
            "from ballot_items bi join meetings m on m.id = bi.meeting_id where bi.id = %s "
            "for update of bi",
            (item_id,),
        ).fetchone()
        if row is None:
            raise ReviewError(f"no item with id {item_id}")
        filing_id, published, old = row
        _update(conn, "ballot_items", field, parsed, item_id)
        before, after = _json(old), _json(parsed)
        review_id = _record(
            conn, filing_id, "fix", reviewer, item_id=item_id, reason=reason,
            before={"field": field, "value": before}, after={"field": field, "value": after},
        )  # fmt: skip
        if published:
            _correct(conn, item_id, field, before, after, reason, review_id)
        return review_id


def fix_meeting(
    conn: psycopg.Connection, accession: str, field: str, value: str, reviewer: str, reason: str
) -> int:
    """Change one fact of a filing's meeting.

    A public meeting fact belongs to every public item of the meeting, so a
    correction is written for each one, with field ``meeting.<field>``.

    Args:
        conn: Database connection.
        accession: The proxy filing.
        field: One of ``FIXABLE_MEETING_FIELDS``.
        value: The new value as typed: ``""`` for null, dates as ``YYYY-MM-DD``.
        reviewer: Who decided.
        reason: Why.

    Returns:
        The review id.

    Raises:
        ReviewError: For an unknown filing or field, a bad value, or a blank reason.
    """
    if field not in FIXABLE_MEETING_FIELDS:
        raise ReviewError(f"{field} can't be fixed; fixable: {', '.join(FIXABLE_MEETING_FIELDS)}")
    reason, parsed = _required_text(reason, "reason"), _parse(field, value)
    with conn.transaction():
        row = conn.execute(
            f"select m.id, f.id, m.{field} from meetings m "
            "join filings f on f.id = m.proxy_filing_id where f.accession = %s for update of m",
            (accession,),
        ).fetchone()
        if row is None:
            raise ReviewError(f"no meeting for filing {accession}")
        meeting_id, filing_id, old = row
        _update(conn, "meetings", field, parsed, meeting_id)
        before, after = _json(old), _json(parsed)
        review_id = _record(
            conn, filing_id, "fix", reviewer, reason=reason,
            before={"field": f"meeting.{field}", "value": before},
            after={"field": f"meeting.{field}", "value": after},
        )  # fmt: skip
        published = conn.execute(
            "select id from ballot_items where meeting_id = %s and published_at is not null "
            "order by id",
            (meeting_id,),
        ).fetchall()
        for (item_id,) in published:
            _correct(conn, item_id, f"meeting.{field}", before, after, reason, review_id)
        return review_id


def _filing(conn: psycopg.Connection, accession: str) -> tuple[int, str]:
    row = conn.execute(
        "select id, stage from filings where accession = %s for update", (accession,)
    ).fetchone()
    if row is None:
        raise ReviewError(f"no filing {accession}")
    return row[0], row[1]


def _form(conn: psycopg.Connection, filing_id: int) -> str:
    row = conn.execute("select form from filings where id = %s", (filing_id,)).fetchone()
    assert row is not None
    return row[0]


def _item_count(conn: psycopg.Connection, filing_id: int, published_only: bool = False) -> int:
    row = conn.execute(
        "select count(*) from ballot_items bi join meetings m on m.id = bi.meeting_id "
        "where m.proxy_filing_id = %s and (not %s or bi.published_at is not null)",
        (filing_id, published_only),
    ).fetchone()
    assert row is not None
    return row[0]


def clear(conn: psycopg.Connection, accession: str, reviewer: str, reason: str) -> int:
    """Clear a filing from review once its facts are right, moving it to ``checked``.

    Args:
        conn: Database connection.
        accession: The filing, at ``in_review``.
        reviewer: Who decided.
        reason: What the reviewer confirmed.

    Returns:
        The review id.

    Raises:
        ReviewError: For an unknown filing, one not in review, one with no
            items (requeue it instead), or a blank reason.
    """
    reason = _required_text(reason, "reason")
    with conn.transaction():
        filing_id, stage = _filing(conn, accession)
        if stage != "in_review":
            raise ReviewError(f"{accession} is {stage}, not in_review")
        form = _form(conn, filing_id)
        if form in ("8-K", "8-K/A"):
            return _clear_results(conn, accession, filing_id, reviewer, reason)
        # A supplement has no items of its own; a proxy without items needs requeueing.
        if form == "DEF 14A" and _item_count(conn, filing_id) == 0:
            raise ReviewError(f"{accession} has no items; requeue it to extract again")
        set_stage(conn, filing_id, "checked")
        return _record(conn, filing_id, "clear", reviewer, reason=reason)


def _clear_results(
    conn: psycopg.Connection, accession: str, filing_id: int, reviewer: str, reason: str
) -> int:
    """Clear an 8-K: write the results that match, list the rest, and mark it reconciled.

    A reviewer clears an 8-K when its read is right and a mismatch is ours (a
    nickname, say). A read whose counts or quotes failed is re-read instead.
    """
    run = conn.execute(
        "select id, output from extraction_runs where filing_id = %s and kind = 'reconcile' "
        "and output is not null order by id desc limit 1",
        (filing_id,),
    ).fetchone()
    if run is None:
        raise ReviewError(f"{accession} has no results read; requeue it to read again")
    run_id, read = run
    failed = conn.execute(
        "select check_name from check_results where extraction_run_id = %s and not passed "
        "and check_name <> 'consistency'",
        (run_id,),
    ).fetchall()
    if failed:
        raise ReviewError(f"{accession}'s read failed its {failed[0][0]} check; requeue it")
    company = conn.execute("select company_id from filings where id = %s", (filing_id,)).fetchone()
    day = iso_date(read["meeting_date"])
    meeting_id = rstore.meeting_for(conn, company[0], day) if company and day else None
    if meeting_id is None:
        raise ReviewError(
            f"no stored meeting on {read['meeting_date']}; leave {accession} in review"
        )
    matched = rstore.match(read, rstore.items_for(conn, meeting_id))
    elsewhere = rstore.stored_elsewhere(conn, filing_id, matched.rows)
    if elsewhere:
        raise ReviewError(f"{elsewhere[0]}; decide between the 8-Ks before clearing {accession}")
    review_id = _record(
        conn, filing_id, "clear", reviewer, reason=reason, after={"left_out": matched.problems}
    )
    # A row whose stated and computed outcomes differ is listed, not written.
    rstore.write_results(conn, filing_id, run_id, [r for r in matched.rows if not r.disagrees])
    set_stage(conn, filing_id, "reconciled")
    return review_id


_REQUEUE_STAGES = ("in_review", "checked", "out_of_scope", "reconciled")
# Child rows first; the 2026-11-24 reset deleted in this order.
_REQUEUE_DELETES = (
    "delete from item_texts where ballot_item_id in (select id from _items) "
    "or extraction_run_id in (select id from _runs)",
    "delete from nominees where ballot_item_id in (select id from _items)",
    "delete from ballot_items where id in (select id from _items)",
    "delete from meetings where proxy_filing_id = %(filing)s",
    "delete from check_results where extraction_run_id in (select id from _runs)",
    # An 8-K's unpublished results (published ones block the requeue).
    "delete from vote_results where source_filing_id = %(filing)s",
    "delete from extraction_runs where id in (select id from _runs)",
)


def requeue(conn: psycopg.Connection, accession: str, reviewer: str, reason: str) -> int:
    """Send a filing back to extraction: delete its extraction rows and set it to ``fetched``.

    Reviews are kept; their links to deleted texts and items become null.

    Args:
        conn: Database connection.
        accession: The filing.
        reviewer: Who decided.
        reason: Why it must be extracted again.

    Returns:
        The review id.

    Raises:
        ReviewError: For an unknown filing, a blank reason, or a filing with a
            published item, vote results, or pending changes. Nothing is deleted.
    """
    reason = _required_text(reason, "reason")
    with conn.transaction():
        filing_id, stage = _filing(conn, accession)
        # A fetched filing may be waiting on a batch: requeueing it would bill it twice.
        if stage not in _REQUEUE_STAGES:
            raise ReviewError(
                f"{accession} is {stage}; only {', '.join(_REQUEUE_STAGES)} filings can be requeued"
            )
        if _item_count(conn, filing_id, published_only=True):
            raise ReviewError(f"{accession} has published items; it can't be requeued")
        params = {"filing": filing_id}
        conn.execute(
            "create temp table _items on commit drop as select bi.id from ballot_items bi "
            "join meetings m on m.id = bi.meeting_id where m.proxy_filing_id = %(filing)s",
            params,
        )
        conn.execute(
            "create temp table _runs on commit drop as "
            "select id from extraction_runs where filing_id = %(filing)s",
            params,
        )
        blockers = (
            # Results arrive after the meeting (Plan 4).
            ("select exists (select 1 from vote_results "
             "where ballot_item_id in (select id from _items))", "has vote results"),
            # Changes from supplements on this proxy's meeting, added items included.
            ("select exists (select 1 from pending_changes pc join meetings m "
             "on m.id = pc.meeting_id where m.proxy_filing_id = %(filing)s)",
             "has changes from supplements"),
            # An 8-K whose results are public.
            ("select exists (select 1 from vote_results where source_filing_id = %(filing)s "
             "and published_at is not null)", "has published results"),
            # A supplement whose runs recorded changes: re-reading it would orphan them.
            ("select exists (select 1 from pending_changes "
             "where extraction_run_id in (select id from _runs))",
             "recorded changes from supplements"),
        )  # fmt: skip
        for query, what in blockers:
            row = conn.execute(query, params).fetchone()  # pyright: ignore[reportArgumentType]
            if row is not None and row[0]:
                raise ReviewError(f"{accession} {what}; it can't be requeued")
        review_id = _record(conn, filing_id, "requeue", reviewer, reason=reason)
        for statement in _REQUEUE_DELETES:
            conn.execute(statement, params)  # pyright: ignore[reportArgumentType]
        conn.execute("drop table _items, _runs")
        set_stage(conn, filing_id, "fetched")
        return review_id


def set_aside(
    conn: psycopg.Connection, accession: str, reviewer: str, meeting_date: str, reason: str
) -> int:
    """Set aside a proxy in review whose meeting, read by hand, no index covers.

    For a proxy with no extracted facts, such as one too long to extract
    (BR-82). The date is checked by the same rule extraction uses, so a
    filing in coverage can't be dropped by mistake.

    Args:
        conn: Database connection.
        accession: The filing, an ``in_review`` DEF 14A with no items.
        reviewer: Who decided.
        meeting_date: The meeting date the reviewer read, as YYYY-MM-DD.
        reason: What the reviewer read, such as where the date is stated.

    Returns:
        The review id.

    Raises:
        ReviewError: For an unknown filing, one not in review, one that isn't a
            proxy or has items, a date that isn't YYYY-MM-DD, a date an index
            membership covers, or a blank reason. Nothing changes.
    """
    reason = _required_text(reason, "reason")
    day = iso_date(meeting_date)
    if day is None:
        raise ReviewError(f"meeting date {meeting_date!r} isn't a date (YYYY-MM-DD)")
    with conn.transaction():
        filing_id, stage = _filing(conn, accession)
        if stage != "in_review":
            raise ReviewError(f"{accession} is {stage}, not in_review")
        if _form(conn, filing_id) != "DEF 14A":
            raise ReviewError(f"{accession} isn't a proxy; only a proxy can be set aside")
        if _item_count(conn, filing_id):
            raise ReviewError(
                f"{accession} has items; fix its meeting date instead (obr review fix-meeting)"
            )
        # A meeting left in place would still be matched by reconcile and the
        # missing-results check, which don't look at the proxy's stage.
        if conn.execute(
            "select 1 from meetings where proxy_filing_id = %s", (filing_id,)
        ).fetchone():
            raise ReviewError(
                f"{accession} has a meeting; fix its date and requeue it, so extraction sets "
                "it aside"
            )
        row = conn.execute("select company_id from filings where id = %s", (filing_id,)).fetchone()
        assert row is not None
        if covered_by_index(conn, row[0], day):
            raise ReviewError(
                f"{accession}: a meeting on {day} is covered by an index membership; "
                "it can't be set aside"
            )
        review_id = _record(
            conn, filing_id, "set_aside", reviewer, reason=reason,
            after={"meeting_date": day.isoformat()},
        )  # fmt: skip
        set_stage(conn, filing_id, "out_of_scope")
        return review_id


@dataclass(frozen=True)
class _Change:
    id: int
    meeting_id: int
    item_id: int | None
    field: str
    proposed: Any
    status: str
    run_id: int
    filing_id: int
    filing_stage: str
    source_quote: str | None
    supplement: str


def _change(conn: psycopg.Connection, change_id: int) -> _Change:
    row = conn.execute(
        """
        select pc.id, pc.meeting_id, pc.ballot_item_id, pc.field, pc.proposed, pc.status,
               pc.extraction_run_id, f.id, f.stage, pc.source_quote, s.accession
        from pending_changes pc
        join meetings m on m.id = pc.meeting_id
        join filings f on f.id = m.proxy_filing_id
        join extraction_runs r on r.id = pc.extraction_run_id
        join filings s on s.id = r.filing_id
        where pc.id = %s
        for update of pc
        """,
        (change_id,),
    ).fetchone()
    if row is None:
        raise ReviewError(f"no change with id {change_id}")
    change = _Change(*row)
    if change.status != "pending":
        raise ReviewError(f"change {change_id} is not pending ({change.status})")
    return change


def _decide(conn: psycopg.Connection, change: _Change, status: str, review_id: int) -> None:
    conn.execute(
        "update pending_changes set status = %s, decided_at = now(), review_id = %s where id = %s",
        (status, review_id, change.id),
    )


def _apply_nominees(conn: psycopg.Connection, item_id: int, names: list[str]) -> list[str]:
    before = [n for (n,) in conn.execute(
        "select name from nominees where ballot_item_id = %s order by position", (item_id,)
    ).fetchall()]  # fmt: skip
    conn.execute("delete from nominees where ballot_item_id = %s", (item_id,))
    with conn.cursor() as cursor:
        cursor.executemany(
            "insert into nominees (ballot_item_id, name, position) values (%s, %s, %s)",
            [(item_id, name, position) for position, name in enumerate(names, 1)],
        )
    return before


def _add_item(conn: psycopg.Connection, change: _Change) -> int:
    item: dict[str, Any] = change.proposed
    number = f"{item['number']}{item['part']}"
    taken = conn.execute(
        "select 1 from ballot_items where meeting_id = %s and number = %s",
        (change.meeting_id, number),
    ).fetchone()
    if taken:
        raise ReviewError(f"item {number} already exists; reject this change")
    columns = ("title", "type", "category", "effect", "board_recommendation", "lead_filer",
               "representative", "request")  # fmt: skip
    values = [item[c] if item[c] != "" else None for c in columns]
    row = conn.execute(
        """
        insert into ballot_items (meeting_id, number, title, type, category, effect,
                                  board_recommendation, lead_filer, representative, request,
                                  source_quote, extraction_run_id)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        returning id
        """,
        (change.meeting_id, number, *values, change.source_quote, change.run_id),
    ).fetchone()
    assert row is not None
    conn.execute(
        "insert into item_texts (ballot_item_id, kind, version, body, origin, extraction_run_id) "
        "values (%s, 'summary', 1, %s, 'model', %s)",
        (row[0], item["summary"].strip() or None, change.run_id),
    )
    if change.filing_stage == "published":
        # Publish only takes checked filings: this lets it publish the new item.
        set_stage(conn, change.filing_id, "checked")
    return row[0]


def apply_change(conn: psycopg.Connection, change_id: int, reviewer: str, reason: str) -> int:
    """Apply a pending change from a supplement.

    Nominee changes replace the item's nominees. An amended field goes through
    the same parsing and checks as ``fix_item``. An added item is created
    unpublished with a pending summary, and its filing returns to ``checked``
    so ``obr publish`` publishes it. A change to a public item writes a correction.

    Args:
        conn: Database connection.
        change_id: The pending change.
        reviewer: Who decided.
        reason: Why it is right.

    Returns:
        The review id.

    Raises:
        ReviewError: For an unknown or decided change, a value the item rejects,
            or a blank reason. Nothing is written.
    """
    reason = _required_text(reason, "reason")
    with conn.transaction():
        change = _change(conn, change_id)
        published = False
        if change.item_id is not None:
            row = conn.execute(
                "select published_at is not null from ballot_items where id = %s",
                (change.item_id,),
            ).fetchone()
            published = bool(row and row[0])
        if change.field == "item":
            item_id = _add_item(conn, change)
            before, after = None, change.proposed
        elif change.field == "nominees":
            item_id = change.item_id
            assert item_id is not None
            before = _apply_nominees(conn, item_id, change.proposed)
            after = change.proposed
        else:
            item_id = change.item_id
            assert item_id is not None
            old = conn.execute(
                sql.SQL("select {} from ballot_items where id = %s").format(
                    sql.Identifier(change.field)
                ),
                (item_id,),
            ).fetchone()
            assert old is not None
            proposed: object = change.proposed
            text = (
                "; ".join(str(name) for name in cast(list[object], proposed))
                if isinstance(proposed, list)
                else str(proposed)
            )
            parsed = _parse(change.field, text)
            _update(conn, "ballot_items", change.field, parsed, item_id)
            before, after = _json(old[0]), _json(parsed)
        review_id = _record(
            conn, change.filing_id, "apply_change", reviewer, item_id=item_id, reason=reason,
            before={"field": change.field, "value": before},
            after={"field": change.field, "value": after},
        )  # fmt: skip
        if published:
            # The public correction log names the supplement behind the change.
            _correct(conn, item_id, change.field, before, after,
                     f"supplement {change.supplement}: {reason}", review_id)  # fmt: skip
        _decide(conn, change, "applied", review_id)
        return review_id


def reject_change(conn: psycopg.Connection, change_id: int, reviewer: str, reason: str) -> int:
    """Reject a pending change from a supplement; nothing on the ballot changes.

    Args:
        conn: Database connection.
        change_id: The pending change.
        reviewer: Who decided.
        reason: Why it is wrong.

    Returns:
        The review id.

    Raises:
        ReviewError: For an unknown or decided change, or a blank reason.
    """
    reason = _required_text(reason, "reason")
    with conn.transaction():
        change = _change(conn, change_id)
        review_id = _record(
            conn, change.filing_id, "reject_change", reviewer, item_id=change.item_id,
            reason=reason, before={"field": change.field, "value": change.proposed},
        )  # fmt: skip
        _decide(conn, change, "rejected", review_id)
        return review_id


def _resolution(status: str, note: str | None) -> str | None:
    if status not in RESOLVE_STATUSES:
        raise ReviewError(
            f"a report resolves to one of {', '.join(RESOLVE_STATUSES)}, not {status!r}"
        )
    return note.strip() or None if note else None


def resolve_report(
    conn: psycopg.Connection, report_id: int, status: str, reviewer: str, note: str | None
) -> None:
    """Resolve one open reader report.

    Reports are not written to ``reviews`` (its decisions are a closed list tied
    to a filing); the report row keeps who resolved it and when.

    Args:
        conn: Database connection.
        report_id: The report.
        status: ``fixed``, ``no_change``, or ``spam``.
        reviewer: Who decided.
        note: An optional note on the decision.

    Raises:
        ReviewError: For an unknown or already resolved report, or a status that
            isn't one of the three. Nothing is written.
    """
    note = _resolution(status, note)
    with conn.transaction():
        row = conn.execute(
            "select status from reader_reports where id = %s for update", (report_id,)
        ).fetchone()
        if row is None:
            raise ReviewError(f"no report with id {report_id}")
        if row[0] != "open":
            raise ReviewError(f"report {report_id} is already resolved ({row[0]})")
        conn.execute(
            "update reader_reports set status = %s, resolved_by = %s, resolved_at = now(), "
            "note = %s where id = %s",
            (status, reviewer, note, report_id),
        )


def resolve_item_reports(
    conn: psycopg.Connection, item_id: int, status: str, reviewer: str, note: str | None
) -> int:
    """Resolve every open reader report on an item the same way.

    Args:
        conn: Database connection.
        item_id: The ballot item.
        status: ``fixed``, ``no_change``, or ``spam``.
        reviewer: Who decided.
        note: An optional note on the decision.

    Returns:
        How many reports it resolved; zero when none were open.

    Raises:
        ReviewError: For a status that isn't one of the three.
    """
    note = _resolution(status, note)
    with conn.transaction():
        cursor = conn.execute(
            "update reader_reports set status = %s, resolved_by = %s, resolved_at = now(), "
            "note = %s where ballot_item_id = %s and status = 'open'",
            (status, reviewer, note, item_id),
        )
        return cursor.rowcount
