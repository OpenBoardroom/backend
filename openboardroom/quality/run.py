"""Running every check over a season, from stored data only (BR-35)."""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import psycopg

from openboardroom.quality import scope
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
    recorded: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    meetings = scope.meetings(conn, season, today)
    subjects: list[_Subject] = []
    for check in CHECKS:
        if check.subject == "meeting":
            subjects += [_subject(check, m, m.company_id, "meeting_id", m.meeting_id)
                         for m in meetings]  # fmt: skip
        elif check.subject == "proxy":
            subjects += [_subject(check, m, m.company_id, "filing_id", m.proxy_filing_id)
                         for m in meetings]  # fmt: skip
    for item in scope.items(conn, season, today):
        subjects += [_subject(c, item, item.company_id, "ballot_item_id", item.ballot_item_id)
                     for c in CHECKS if c.subject == "item"]  # fmt: skip
    for filing in scope.results_filings(conn, season, today):
        subjects += [_subject(c, filing, filing.company_id, "filing_id", filing.filing_id)
                     for c in CHECKS if c.subject == "filing"]  # fmt: skip
    for check, subject, company_id, column, subject_id in subjects:
        with conn.transaction():
            result = check.evaluate(conn, subject, ctx)
            recorded[record(conn, check, season, company_id, column, subject_id, result)] += 1
        outcomes[result.outcome] += 1
    return RunResult(recorded["new"], recorded["unchanged"], recorded["changed"], dict(outcomes))
