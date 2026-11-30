"""Storing check results (versioned) and their reviews (only ever added) (BR-35).

A result row is never edited: a changed result gets a new row and the old one
is marked superseded, keeping its reviews. A row's review state is derived:
``not_needed`` for ``meets`` and ``not_applicable``, otherwise the latest
review's decision, or ``pending``.
"""

from typing import Literal

import psycopg
from psycopg import sql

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
