"""Public findings: confirmed misses with a stable id and a status history (BR-35 part C).

Spec 2026-11-30-vote-disclosure-findings-design.md; ADR-0004. A finding is the
check and subject a person first confirmed. Its status is its latest event:

- ``verified``: confirmed by a person.
- ``resolved``: a later result for the check and subject ``meets``.
- ``disputed``: a correction request is open.
- ``withdrawn``: a person dismissed it after confirming; it stays public.

A confirmation stands until a dismissal or a passing result. A replacement row
(changed wording, a re-extracted proxy) goes back into review and never changes
the public status or evidence on its own. Unconfirmed results never become
findings, so no company is named on an unchecked claim.
"""

from datetime import datetime
from typing import Literal, cast

import psycopg

FindingStatus = Literal["verified", "resolved", "disputed", "withdrawn"]
RaisedBy = Literal["company", "public", "reviewer"]
_RAISED_BY = ("company", "public", "reviewer")
_SUBJECT = """
    f.check_id = dc.check_id
    and f.meeting_id is not distinct from dc.meeting_id
    and f.ballot_item_id is not distinct from dc.ballot_item_id
    and f.filing_id is not distinct from dc.filing_id
"""


class FindingError(ValueError):
    """Raised when a finding or dispute change can't be made."""


def finding_for(conn: psycopg.Connection, check_row_id: int) -> int | None:
    """The finding for a result row's check and subject, if a person ever confirmed one.

    Args:
        conn: Database connection.
        check_row_id: A ``disclosure_checks`` row, live or superseded.

    Returns:
        The finding's id, or None.
    """
    row = conn.execute(
        f"select f.id from disclosure_findings f join disclosure_checks dc on {_SUBJECT} "  # noqa: S608
        "where dc.id = %s",
        (check_row_id,),
    ).fetchone()
    return row[0] if row else None


def _latest(conn: psycopg.Connection, finding_id: int) -> tuple[str, int | None] | None:
    row = conn.execute(
        "select status, disclosure_check_id from disclosure_finding_events "
        "where finding_id = %s order by id desc limit 1",
        (finding_id,),
    ).fetchone()
    return (row[0], row[1]) if row else None


def status(conn: psycopg.Connection, finding_id: int) -> FindingStatus:
    """A finding's current status: its latest event.

    Args:
        conn: Database connection.
        finding_id: The finding.

    Returns:
        The status.

    Raises:
        FindingError: For an unknown finding.
    """
    latest = _latest(conn, finding_id)
    if latest is None:
        raise FindingError(f"no finding {finding_id}")
    return cast(FindingStatus, latest[0])


def history(
    conn: psycopg.Connection, finding_id: int
) -> list[tuple[FindingStatus, datetime, str | None]]:
    """A finding's status changes, oldest first.

    Args:
        conn: Database connection.
        finding_id: The finding.

    Returns:
        ``(status, at, reason)`` per change.
    """
    rows = conn.execute(
        "select status, at, reason from disclosure_finding_events where finding_id = %s "
        "order by id",
        (finding_id,),
    ).fetchall()
    return [(cast(FindingStatus, s), at, reason) for s, at, reason in rows]


def _event(
    conn: psycopg.Connection,
    finding_id: int,
    new_status: FindingStatus,
    check_row_id: int | None,
    actor: str,
    reason: str | None = None,
) -> None:
    conn.execute(
        "insert into disclosure_finding_events (finding_id, status, disclosure_check_id, actor, "
        "reason) values (%s, %s, %s, %s, %s)",
        (finding_id, new_status, check_row_id, actor, reason),
    )


# The finding's result rows whose latest review is a confirmation: the evidence
# a person checked, most recent first. A confirmation made during a dispute
# counts too, though it adds no status event (final review).
_CONFIRMED_ROWS = f"""
    select dc.id from disclosure_findings f join disclosure_checks dc on {_SUBJECT}
    join lateral (
        select r.id, r.decision from disclosure_check_reviews r
        where r.disclosure_check_id = dc.id order by r.id desc limit 1
    ) latest on true
    where f.id = %s and latest.decision = 'confirmed'
    order by latest.id desc
"""


def _confirmed_rows(conn: psycopg.Connection, finding_id: int) -> list[int]:
    return [r for (r,) in conn.execute(_CONFIRMED_ROWS, (finding_id,)).fetchall()]


def _confirmed_row(conn: psycopg.Connection, finding_id: int) -> int | None:
    """The row of the finding's latest confirmation: the evidence a person checked."""
    rows = _confirmed_rows(conn, finding_id)
    if rows:
        return rows[0]
    row = conn.execute(
        "select disclosure_check_id from disclosure_finding_events "
        "where finding_id = %s and status = 'verified' order by id desc limit 1",
        (finding_id,),
    ).fetchone()
    return row[0] if row else None


def on_decision(
    conn: psycopg.Connection, check_row_id: int, decision: str, reviewer: str, reason: str
) -> None:
    """Update a finding after a review decision; called by ``store.decide``.

    A confirmed miss creates the finding if needed and makes it ``verified``. A
    dismissal withdraws a finding that exists; a miss never confirmed stays
    unnamed.

    Args:
        conn: Connection with write access, inside the decision's transaction.
        check_row_id: The decided row.
        decision: ``confirmed`` or ``dismissed``.
        reviewer: Who decided.
        reason: Why.
    """
    finding = finding_for(conn, check_row_id)
    if decision == "dismissed":
        # Only dismissing evidence a person confirmed withdraws a public finding.
        # Dismissing a replacement row nobody confirmed (a rewording, an unclear
        # result) clears that row and leaves the finding as it was (final review).
        was_confirmed = conn.execute(
            "select 1 from disclosure_check_reviews where disclosure_check_id = %s "
            "and decision = 'confirmed'",
            (check_row_id,),
        ).fetchone()
        if (
            finding is not None
            and was_confirmed is not None
            and status(conn, finding) in ("verified", "disputed")
        ):
            _event(conn, finding, "withdrawn", check_row_id, reviewer, reason)
        return
    row = conn.execute(
        "select check_id, tier, season, company_id, meeting_id, ballot_item_id, filing_id, "
        "outcome from disclosure_checks where id = %s",
        (check_row_id,),
    ).fetchone()
    if row is None or row[7] != "misses":
        return
    if finding is None:
        created = conn.execute(
            "insert into disclosure_findings (check_id, tier, season, company_id, meeting_id, "
            "ballot_item_id, filing_id) values (%s, %s, %s, %s, %s, %s, %s) returning id",
            row[:7],
        ).fetchone()
        assert created is not None
        finding = created[0]
    latest = _latest(conn, finding)
    # A dispute decides its own outcome; a repeat confirmation of the same row adds nothing.
    if latest is not None and (latest[0] == "disputed" or latest == ("verified", check_row_id)):
        return
    _event(conn, finding, "verified", check_row_id, reviewer)


def on_result(conn: psycopg.Connection, check_row_id: int) -> None:
    """Resolve a finding whose check now passes; called by the check run.

    Args:
        conn: Connection with write access.
        check_row_id: The live result row just recorded (or left unchanged).
    """
    outcome = conn.execute(
        "select outcome from disclosure_checks where id = %s", (check_row_id,)
    ).fetchone()
    finding = finding_for(conn, check_row_id)
    if outcome is None or outcome[0] != "meets" or finding is None:
        return
    if status(conn, finding) in ("verified", "disputed"):
        _event(conn, finding, "resolved", check_row_id, "pipeline")


def open_dispute(
    conn: psycopg.Connection, finding_id: int, raised_by: str, summary: str, reviewer: str
) -> int:
    """Record a correction request; the finding shows as ``disputed`` until it closes.

    Args:
        conn: Connection with write access.
        finding_id: The finding.
        raised_by: ``company``, ``public``, or ``reviewer``.
        summary: What the request says.
        reviewer: Who recorded it.

    Returns:
        The dispute's id.

    Raises:
        FindingError: For an unknown ``raised_by``, a blank summary, or a finding
            that isn't ``verified`` or ``resolved``.
    """
    if raised_by not in _RAISED_BY:
        raise FindingError(f"raised_by must be one of {', '.join(_RAISED_BY)}")
    if not summary.strip():
        raise FindingError("a summary is required")
    current = status(conn, finding_id)
    if current not in ("verified", "resolved"):
        raise FindingError(
            f"finding {finding_id} is {current}; only a public, live finding can be disputed"
        )
    row = conn.execute(
        "insert into disclosure_disputes (finding_id, raised_by, summary) values (%s, %s, %s) "
        "returning id",
        (finding_id, raised_by, summary.strip()),
    ).fetchone()
    assert row is not None
    _event(
        conn, finding_id, "disputed", _confirmed_row(conn, finding_id), reviewer, summary.strip()
    )
    return row[0]


def close_dispute(
    conn: psycopg.Connection,
    dispute_id: int,
    outcome: Literal["upheld", "withdrawn"],
    reviewer: str,
    reason: str,
) -> None:
    """Close a dispute: the finding stands (``upheld``) or is withdrawn.

    Withdrawal records a dismissal on the finding's latest confirmed row, even
    if a re-run has since replaced it, so the review history stays complete.

    Args:
        conn: Connection with write access.
        dispute_id: The dispute.
        outcome: ``upheld`` or ``withdrawn``.
        reviewer: Who decided.
        reason: Why; required.

    Raises:
        FindingError: For an unknown or closed dispute, or a blank reason.
    """
    if not reason.strip():
        raise FindingError("a reason is required")
    row = conn.execute(
        "select finding_id, closed_at is not null from disclosure_disputes where id = %s",
        (dispute_id,),
    ).fetchone()
    if row is None:
        raise FindingError(f"no dispute {dispute_id}")
    finding_id, closed = row
    if closed:
        raise FindingError(f"dispute {dispute_id} is closed")
    conn.execute(
        "update disclosure_disputes set closed_at = now(), outcome = %s, close_reason = %s "
        "where id = %s",
        (outcome, reason.strip(), dispute_id),
    )
    confirmed = _confirmed_row(conn, finding_id)
    if outcome == "withdrawn":
        # Every row a person confirmed is dismissed, so none stays counted as verified.
        for row_id in _confirmed_rows(conn, finding_id) or [confirmed]:
            conn.execute(
                "insert into disclosure_check_reviews (disclosure_check_id, decision, "
                "reviewer, reason) values (%s, 'dismissed', %s, %s)",
                (row_id, reviewer, reason.strip()),
            )
        _event(conn, finding_id, "withdrawn", confirmed, reviewer, reason.strip())
    elif status(conn, finding_id) == "disputed":
        # Upheld: back to the status before the dispute. A finding the company had
        # already corrected stays resolved (final review); otherwise verified, on
        # the evidence a person checked most recently.
        before = conn.execute(
            """
            select status, disclosure_check_id from disclosure_finding_events
            where finding_id = %s and id < (
                select max(id) from disclosure_finding_events
                where finding_id = %s and status = 'disputed')
            order by id desc limit 1
            """,
            (finding_id, finding_id),
        ).fetchone()
        if before is not None and before[0] == "resolved":
            _event(conn, finding_id, "resolved", before[1], reviewer, reason.strip())
        else:
            _event(conn, finding_id, "verified", confirmed, reviewer, reason.strip())
