"""Storing check results (versioned) and their reviews (only ever added) (BR-35).

A result row is never edited: a changed result gets a new row and the old one
is marked superseded, keeping its reviews. A row's review state is derived:
``not_needed`` for ``meets`` and ``not_applicable``, otherwise the latest
review's decision, or ``pending``.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

import psycopg
from psycopg import sql

from openboardroom.quality import findings
from openboardroom.quality.checks import Check, CheckResult

SubjectColumn = Literal["meeting_id", "ballot_item_id", "filing_id"]
Recorded = Literal["new", "unchanged", "changed"]


def record(
    conn: psycopg.Connection,
    check: Check,
    season: int,
    company_id: int,
    subject_column: SubjectColumn,
    subject_id: int,
    result: CheckResult,
) -> Recorded:
    """Store one check's result for one subject, unless it's unchanged.

    Args:
        conn: Connection with write access, inside the caller's transaction.
        check: The check.
        season: The meeting's year.
        company_id: The company.
        subject_column: Which subject column identifies the subject.
        subject_id: The subject.
        result: The result.

    Returns:
        ``new`` for a first result, ``unchanged`` when the live row matches,
        ``changed`` when a new row superseded it.
    """
    column = sql.Identifier(subject_column)
    live = conn.execute(
        sql.SQL(
            "select id, outcome, evidence, source_url from disclosure_checks "
            "where check_id = %s and {} = %s and superseded_at is null"
        ).format(column),
        (check.id, subject_id),
    ).fetchone()
    if live is not None and tuple(live[1:]) == (result.outcome, result.evidence, result.source_url):
        return "unchanged"
    if live is not None:
        conn.execute("update disclosure_checks set superseded_at = now() where id = %s", (live[0],))
    conn.execute(
        sql.SQL(
            "insert into disclosure_checks (check_id, tier, season, company_id, {}, outcome, "
            "evidence, source_url) values (%s, %s, %s, %s, %s, %s, %s, %s)"
        ).format(column),
        (
            check.id,
            check.tier,
            season,
            company_id,
            subject_id,
            result.outcome,
            result.evidence,
            result.source_url,
        ),  # fmt: skip
    )
    return "new" if live is None else "changed"


class QualityError(ValueError):
    """Raised when a review decision can't be recorded."""


Decision = Literal["confirmed", "dismissed"]


@dataclass(frozen=True)
class PendingCheck:
    """A result waiting for a person: a miss or an unclear result with no review yet."""

    id: int
    check_id: str
    tier: str
    ticker: str
    subject_label: str
    outcome: str
    evidence: str
    source_url: str | None
    meeting_id: int | None
    meeting_date: date | None = None


# The meeting a result belongs to, whatever its subject (an item's meeting, or a
# proxy's or results filing's meeting).
_MEETING = """
    coalesce(dc.meeting_id, bi.meeting_id, pm.id, (
        select m.id from meetings m
        where m.company_id = dc.company_id and f.filed_at::date
              between m.meeting_date and m.meeting_date + 30
        order by m.meeting_date desc limit 1))
"""
_JOINS = """
    from disclosure_checks dc
    join companies c on c.id = dc.company_id
    left join ballot_items bi on bi.id = dc.ballot_item_id
    left join meetings dm on dm.id = dc.meeting_id
    left join filings f on f.id = dc.filing_id
    left join meetings pm on pm.proxy_filing_id = dc.filing_id
"""
_LATEST = """
    (select r.decision from disclosure_check_reviews r
     where r.disclosure_check_id = dc.id order by r.id desc limit 1)
"""


def review_state(conn: psycopg.Connection, check_row_id: int) -> str:
    """A result row's review state.

    Args:
        conn: Database connection.
        check_row_id: The result row.

    Returns:
        ``not_needed``, ``pending``, ``confirmed``, or ``dismissed``.
    """
    row = conn.execute(
        f"select dc.outcome, {_LATEST} from disclosure_checks dc where dc.id = %s",  # noqa: S608
        (check_row_id,),
    ).fetchone()
    if row is None:
        raise QualityError(f"no check result {check_row_id}")
    outcome, latest = row
    if outcome in ("meets", "not_applicable"):
        return "not_needed"
    return latest or "pending"


def pending(conn: psycopg.Connection, season: int | None = None) -> list[PendingCheck]:
    """Live misses and unclear results with no review, upcoming meetings first.

    Upcoming meetings come soonest first; the rest follow, oldest first.

    Args:
        conn: Database connection.
        season: Only this season, when given.

    Returns:
        What a reviewer needs for each.
    """
    rows = conn.execute(
        f"""
        select dc.id, dc.check_id, dc.tier, c.ticker,
               case when dc.ballot_item_id is not null then 'item ' || bi.number
                    when dc.meeting_id is not null then 'meeting ' || dm.meeting_date
                    else f.accession end,
               dc.outcome, dc.evidence, dc.source_url, mm.id, mm.meeting_date
        {_JOINS}
        left join meetings mm on mm.id = {_MEETING}
        where dc.superseded_at is null and dc.outcome in ('misses', 'unclear')
          and {_LATEST} is null and (%(season)s::int is null or dc.season = %(season)s)
        order by dc.measured_at, dc.id
        """,  # noqa: S608 - fixed fragments
        {"season": season},
    ).fetchall()
    found = [PendingCheck(*row) for row in rows]
    # Upcoming meetings first, soonest first: their findings are time-sensitive.
    today = datetime.now(UTC).date()
    return sorted(
        found,
        key=lambda p: (
            (0, p.meeting_date) if p.meeting_date and p.meeting_date >= today else (1, date.min)
        ),
    )


def decide(
    conn: psycopg.Connection, check_row_id: int, decision: Decision, reviewer: str, reason: str
) -> int:
    """Record a person's decision on a miss or an unclear result.

    Args:
        conn: Connection with write access.
        check_row_id: The live result row.
        decision: ``confirmed`` (the finding stands) or ``dismissed`` (the check was wrong).
        reviewer: Who decided.
        reason: Why; required.

    Returns:
        The review's id.

    Raises:
        QualityError: For a blank reason, a superseded row, or a pass.
    """
    if not reason.strip():
        raise QualityError("a reason is required")
    row = conn.execute(
        "select outcome, superseded_at is not null from disclosure_checks where id = %s",
        (check_row_id,),
    ).fetchone()
    if row is None:
        raise QualityError(f"no check result {check_row_id}")
    if row[1]:
        raise QualityError(f"check result {check_row_id} is superseded; review the live one")
    if row[0] in ("meets", "not_applicable"):
        raise QualityError(f"check result {check_row_id} is {row[0]} and needs no review")
    if row[0] == "unclear" and decision == "confirmed":
        # Unclear evidence states no shortfall, only what couldn't be decided; fix
        # the data and re-run, or dismiss it (spec: unclear never counts as a miss).
        raise QualityError(
            f"check result {check_row_id} is unclear: dismiss it, or fix the data and re-run"
        )
    with conn.transaction():
        review = conn.execute(
            "insert into disclosure_check_reviews (disclosure_check_id, decision, reviewer, "
            "reason) values (%s, %s, %s, %s) returning id",
            (check_row_id, decision, reviewer, reason.strip()),
        ).fetchone()
        assert review is not None
        # Keep the public finding's status in step (part C; ADR-0004).
        findings.on_decision(conn, check_row_id, decision, reviewer, reason.strip())
    return review[0]


def pending_for_meeting(
    conn: psycopg.Connection, meeting_id: int, check_id: str, outcome: str
) -> list[PendingCheck]:
    """The pending results a batch decision would cover, for the reviewer to see first.

    Args:
        conn: Database connection.
        meeting_id: The meeting.
        check_id: The check.
        outcome: The outcome.

    Returns:
        The results.
    """
    return [p for p in pending(conn) if p.meeting_id == meeting_id and p.check_id == check_id
            and p.outcome == outcome]  # fmt: skip


def decide_meeting(
    conn: psycopg.Connection,
    meeting_id: int,
    check_id: str,
    outcome: str,
    decision: Decision,
    reviewer: str,
    reason: str,
) -> int:
    """Decide every pending result of one check and outcome at one meeting, with one reason.

    One extraction gap shouldn't mean a dozen identical reviews; each row still
    gets its own review record.

    Args:
        conn: Connection with write access.
        meeting_id: The meeting.
        check_id: The check.
        outcome: Only results with this outcome (the one the reviewer saw).
        decision: As for ``decide``.
        reviewer: Who decided.
        reason: Why; required.

    Returns:
        How many results were decided.
    """
    ids = [p.id for p in pending_for_meeting(conn, meeting_id, check_id, outcome)]
    for check_row_id in ids:
        decide(conn, check_row_id, decision, reviewer, reason)
    return len(ids)
