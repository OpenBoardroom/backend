"""What a season's vote-disclosure checks cover, and which filing holds a meeting's results.

Spec 2026-11-30-vote-disclosure-checks-design.md, "Scope" and "Which meeting a
results filing belongs to". A season is the meetings' calendar year; only
meetings already held count, special meetings included, with their published
items. A covered company with no such meeting is listed as not checked.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import psycopg

from openboardroom.companies import COVERED_INDEXES, covered_companies

# A proxy whose meeting falls in another season isn't this season's (a fall
# proxy for a December meeting belongs to that year, not the next).
_NOT_ANOTHER_SEASON = """
    and not exists (select 1 from meetings m where m.proxy_filing_id = f.id
                    and (m.meeting_date < %(first)s or m.meeting_date >= %(after)s))
"""
# A results filing this soon after a meeting is taken as that meeting's (BR-34).
LINK_DAYS = 30


@dataclass(frozen=True)
class Meeting:
    """A held meeting in the season."""

    meeting_id: int
    company_id: int
    ticker: str
    meeting_date: date
    kind: str | None
    proxy_filing_id: int
    proxy_accession: str


@dataclass(frozen=True)
class Item:
    """A published ballot item at a held meeting."""

    ballot_item_id: int
    meeting_id: int
    company_id: int
    number: str
    title: str | None
    category: str | None
    status: str
    vote_base: str | None
    vote_threshold_pct: Decimal | None
    abstentions_count_against: bool | None
    vote_standard_text: str | None
    source_url: str


@dataclass(frozen=True)
class ResultsFiling:
    """A meeting's results filing (8-K or 8-K/A).

    Attributes:
        competing: Linked by date and also inside another meeting's window, so
            which meeting it reports on is unclear.
    """

    filing_id: int
    company_id: int
    accession: str
    form: str
    filed_at: date
    stage: str
    edgar_items: str | None
    source_url: str
    meeting_id: int
    competing: bool


def _bounds(season: int) -> tuple[date, date]:
    return date(season, 1, 1), date(season + 1, 1, 1)


def meetings(
    conn: psycopg.Connection, season: int, today: date, *, held_only: bool = True
) -> list[Meeting]:
    """The season's meetings, by date: held before ``today``, or all of them.

    Args:
        conn: Database connection.
        season: The meetings' year.
        today: The day of the run.
        held_only: Only meetings already held (for results checks); all of the
            season's meetings for proxy checks.

    Returns:
        The meetings.
    """
    first, after = _bounds(season)
    rows = conn.execute(
        """
        select m.id, m.company_id, c.ticker, m.meeting_date, m.kind, f.id, f.accession
        from meetings m
        join companies c on c.id = m.company_id
        join filings f on f.id = m.proxy_filing_id
        where m.meeting_date >= %s and m.meeting_date < %s
          and (not %s or m.meeting_date < %s)
        order by m.meeting_date, m.id
        """,
        (first, after, held_only, today),
    ).fetchall()
    return [Meeting(*row) for row in rows]


def items(
    conn: psycopg.Connection, season: int, today: date, *, held_only: bool = True
) -> list[Item]:
    """The published items of the season's meetings, in ballot order.

    Args:
        conn: Database connection.
        season: The meetings' year.
        today: The day of the run.
        held_only: Only items at meetings already held.

    Returns:
        The items, withdrawn ones included (their checks are not applicable).
    """
    first, after = _bounds(season)
    rows = conn.execute(
        """
        select bi.id, bi.meeting_id, m.company_id, bi.number, bi.title, bi.category, bi.status,
               bi.vote_base, bi.vote_threshold_pct, bi.abstentions_count_against,
               bi.vote_standard_text, f.source_url
        from ballot_items bi
        join meetings m on m.id = bi.meeting_id
        join filings f on f.id = m.proxy_filing_id
        where bi.published_at is not null
          and m.meeting_date >= %s and m.meeting_date < %s
          and (not %s or m.meeting_date < %s)
        order by m.meeting_date, m.id, bi.id
        """,
        (first, after, held_only, today),
    ).fetchall()
    return [Item(*row) for row in rows]


_FILING = """
    select f.id, f.company_id, f.accession, f.form, f.filed_at::date, f.stage, f.edgar_items,
           f.source_url
    from filings f
"""


def first_results_filing(conn: psycopg.Connection, meeting: Meeting) -> ResultsFiling | None:
    """The filing holding a meeting's results, or None.

    The 8-K whose vote results are for the meeting's items comes first;
    otherwise the first 8-K or 8-K/A filed within 30 days after the meeting.

    Args:
        conn: Database connection.
        meeting: The meeting.

    Returns:
        The filing, or None when none is stored.
    """
    row = conn.execute(
        _FILING
        + """
        where f.form in ('8-K', '8-K/A') and exists (
            select 1 from vote_results vr join ballot_items bi on bi.id = vr.ballot_item_id
            where vr.source_filing_id = f.id and bi.meeting_id = %s
        )
        order by f.filed_at, f.id limit 1
        """,
        (meeting.meeting_id,),
    ).fetchone()
    if row is not None:
        return ResultsFiling(*row, meeting_id=meeting.meeting_id, competing=False)
    last = meeting.meeting_date + timedelta(days=LINK_DAYS)
    row = conn.execute(
        _FILING
        + """
        where f.form in ('8-K', '8-K/A') and f.company_id = %s
          and f.filed_at::date between %s and %s
        order by f.filed_at, f.id limit 1
        """,
        (meeting.company_id, meeting.meeting_date, last),
    ).fetchone()
    if row is None:
        return None
    other = conn.execute(
        "select 1 from meetings where company_id = %s and id <> %s "
        "and %s between meeting_date and meeting_date + %s",
        (meeting.company_id, meeting.meeting_id, row[4], LINK_DAYS),
    ).fetchone()
    return ResultsFiling(*row, meeting_id=meeting.meeting_id, competing=other is not None)


def results_filings(conn: psycopg.Connection, season: int, today: date) -> list[ResultsFiling]:
    """Each held meeting's results filing, once per filing.

    Args:
        conn: Database connection.
        season: The meetings' year.
        today: The day of the run.

    Returns:
        The filings.
    """
    found: dict[int, ResultsFiling] = {}
    for meeting in meetings(conn, season, today):
        filing = first_results_filing(conn, meeting)
        if filing is not None and filing.filing_id not in found:
            found[filing.filing_id] = filing
    return list(found.values())


def not_checked(conn: psycopg.Connection, season: int, today: date) -> list[tuple[str, str]]:
    """Covered companies with no meeting in the season to check, and why.

    A company whose meeting is still to come is checked on its proxy, so it
    isn't listed (spec update 2026-11-30).

    Args:
        conn: Database connection.
        season: The meetings' year.
        today: The day of the run.

    Returns:
        ``(ticker, reason)`` by ticker. The reason is "proxy out of scope",
        "proxy not extracted", or "no proxy discovered" ("... yet" while the
        season is still open).
    """
    first, after = _bounds(season)
    last = min(date(season, 12, 31), today)
    held = {m.company_id for m in meetings(conn, season, today, held_only=False)}
    out: list[tuple[str, str]] = []
    for company in covered_companies(conn, COVERED_INDEXES, first, last):
        if company.company_id in held:
            continue
        row = conn.execute(
            """
            select
              exists (select 1 from filings f where f.company_id = %(c)s and f.form = 'DEF 14A'
                      and f.stage = 'out_of_scope' and f.filed_at >= %(from)s
                      and f.filed_at < %(after)s {elsewhere}),
              exists (select 1 from filings f where f.company_id = %(c)s and f.form = 'DEF 14A'
                      and f.filed_at >= %(from)s and f.filed_at < %(after)s {elsewhere})
            """.replace("{elsewhere}", _NOT_ANOTHER_SEASON),
            {
                "c": company.company_id,
                "first": first,
                "after": after,
                "from": date(season - 1, 7, 1),
            },  # fmt: skip
        ).fetchone()
        out_of_scope, proxy = row if row else (False, False)
        reason = (
            "proxy out of scope" if out_of_scope
            else "proxy not extracted" if proxy
            else "no proxy discovered yet" if today <= date(season, 12, 31)
            else "no proxy discovered"
        )  # fmt: skip
        out.append((company.ticker, reason))
    return sorted(out)
