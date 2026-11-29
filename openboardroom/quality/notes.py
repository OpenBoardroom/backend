"""Internal data-quality notes: one per finding, with its evidence (BR-34).

A note states what was found and where ("Item 5.07 heading in the document;
EDGAR item tag 5.02,9.01"), never a judgment, and every company gets the same
checks. Notes are never public; they are the evidence base for the
data-quality feature (#35).
"""

from typing import Literal

import psycopg

NoteKind = Literal["results_untagged", "results_in_amendment", "results_missing"]


def record_note(
    conn: psycopg.Connection,
    kind: NoteKind,
    company_id: int,
    evidence: str,
    *,
    filing_id: int | None = None,
    meeting_id: int | None = None,
) -> bool:
    """Record a note unless one of that kind already covers the subject.

    Args:
        conn: Connection with write access, inside the caller's transaction.
        kind: What was found.
        company_id: The company.
        evidence: What was found and where, as facts.
        filing_id: The filing, for ``results_untagged`` and ``results_in_amendment``.
        meeting_id: The meeting, for ``results_missing``.

    Returns:
        True when inserted, False when the note already existed.
    """
    row = conn.execute(
        """
        insert into data_quality_notes (kind, company_id, filing_id, meeting_id, evidence)
        values (%s, %s, %s, %s, %s)
        on conflict on constraint data_quality_notes_subject_key do nothing
        returning id
        """,
        (kind, company_id, filing_id, meeting_id, evidence),
    ).fetchone()
    return row is not None


def resolve_missing(conn: psycopg.Connection, meeting_id: int) -> int:
    """Mark a meeting's open ``results_missing`` note resolved (its results were found).

    Args:
        conn: Connection with write access.
        meeting_id: The meeting.

    Returns:
        How many notes were resolved (0 or 1).
    """
    return conn.execute(
        "update data_quality_notes set resolved_at = now() "
        "where kind = 'results_missing' and meeting_id = %s and resolved_at is null",
        (meeting_id,),
    ).rowcount


def open_missing(conn: psycopg.Connection) -> set[int]:
    """Meetings with an unresolved ``results_missing`` note.

    Args:
        conn: Database connection.

    Returns:
        Their ids.
    """
    rows = conn.execute(
        "select meeting_id from data_quality_notes "
        "where kind = 'results_missing' and resolved_at is null"
    ).fetchall()
    return {row[0] for row in rows}
