"""Running every check over a season, from stored data only (BR-35)."""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from openboardroom.quality import findings, scope
from openboardroom.quality.checks import CHECKS, Check, CheckContext
from openboardroom.quality.store import SubjectColumn, record

_Subject = tuple[Check, Any, int, SubjectColumn, int]


def _subject(
    check: Check, subject: Any, company_id: int, column: SubjectColumn, subject_id: int
) -> _Subject:
    return (check, subject, company_id, column, subject_id)


@dataclass(frozen=True)
class RunResult:
    """What a run recorded.

    Attributes:
        new: First results.
        unchanged: Results that match the live row.
        changed: Results that superseded a live row.
        by_outcome: Every result this run, counted by outcome.
    """

    new: int = 0
    unchanged: int = 0
    changed: int = 0
    by_outcome: dict[str, int] = field(default_factory=lambda: {})


def run_checks(
    conn: psycopg.Connection, season: int, today: date, text_dir: Path, raw_dir: Path
) -> RunResult:
    """Evaluate every check for every subject in the season, and store the results.

    Each subject's results commit together. No API calls are made.

    Args:
        conn: Connection with write access (autocommit outside tests).
        season: The meetings' year.
        today: The day of the run.
        text_dir: Converted filings (``cache/text``).
        raw_dir: Raw filings (``cache/raw``).

    Returns:
        Counts of what was recorded.
    """
    ctx = CheckContext(today=today, text_dir=text_dir, raw_dir=raw_dir)
    # The published methodology reads the definitions from here (part C).
    for check in CHECKS:
        conn.execute(
            """
            insert into disclosure_check_definitions (check_id, tier, phase, subject, basis)
            values (%s, %s, %s, %s, %s)
            on conflict (check_id) do update set tier = excluded.tier, phase = excluded.phase,
                subject = excluded.subject, basis = excluded.basis
            """,
            (check.id, check.tier, check.phase, check.subject, check.basis),
        )
    recorded: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    held = scope.meetings(conn, season, today)
    every = scope.meetings(conn, season, today, held_only=False)
    subjects: list[_Subject] = []
    # Proxy checks cover every meeting with a published proxy, upcoming ones
    # included; results checks only meetings already held (spec update 2026-11-30).
    for check in CHECKS:
        meetings = every if check.phase == "proxy" else held
        if check.subject == "meeting":
            subjects += [_subject(check, m, m.company_id, "meeting_id", m.meeting_id)
                         for m in meetings]  # fmt: skip
        elif check.subject == "proxy":
            subjects += [_subject(check, m, m.company_id, "filing_id", m.proxy_filing_id)
                         for m in meetings]  # fmt: skip
    held_items = {i.ballot_item_id for i in scope.items(conn, season, today)}
    for item in scope.items(conn, season, today, held_only=False):
        subjects += [_subject(c, item, item.company_id, "ballot_item_id", item.ballot_item_id)
                     for c in CHECKS if c.subject == "item"
                     and (c.phase == "proxy" or item.ballot_item_id in held_items)]  # fmt: skip
    for filing in scope.results_filings(conn, season, today):
        subjects += [_subject(c, filing, filing.company_id, "filing_id", filing.filing_id)
                     for c in CHECKS if c.subject == "filing"]  # fmt: skip
    seen: set[tuple[str, str, int]] = set()
    for check, subject, company_id, column, subject_id in subjects:
        seen.add((check.id, column, subject_id))
        with conn.transaction():
            result = check.evaluate(conn, subject, ctx)
            recorded[record(conn, check, season, company_id, column, subject_id, result)] += 1
            live = conn.execute(
                sql.SQL(
                    "select id from disclosure_checks where check_id = %s and {} = %s "
                    "and superseded_at is null"
                ).format(sql.Identifier(column)),
                (check.id, subject_id),
            ).fetchone()
            if live is not None:
                findings.on_result(conn, live[0])
        outcomes[result.outcome] += 1
    # A subject no longer in scope (a meeting moved out of the season, a results
    # filing replaced by the one vote results link to) would otherwise stay live
    # beside its replacement and be counted twice (final review).
    live = conn.execute(
        "select id, check_id, meeting_id, ballot_item_id, filing_id from disclosure_checks "
        "where season = %s and superseded_at is null",
        (season,),
    ).fetchall()
    stale = [
        row_id for row_id, check_id, meeting_id, item_id, filing_id in live
        if not {(check_id, "meeting_id", meeting_id), (check_id, "ballot_item_id", item_id),
                (check_id, "filing_id", filing_id)} & seen
    ]  # fmt: skip
    if stale:
        conn.execute(
            "update disclosure_checks set superseded_at = now() where id = any(%s)", (stale,)
        )
    return RunResult(recorded["new"], recorded["unchanged"], recorded["changed"], dict(outcomes))
