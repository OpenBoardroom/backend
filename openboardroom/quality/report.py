"""A season's vote-disclosure tallies: per check, and optionally per company (BR-35).

Counts only, never a score or a ranking: one number per company reads as a
judgment. Only misses a person confirmed count as misses; unclear results
never do, and pending ones are shown as awaiting review.
"""

from dataclasses import dataclass
from datetime import date
from typing import TextIO

import psycopg

from openboardroom.quality.checks import CHECKS
from openboardroom.quality.scope import meetings, not_checked

TIER_NAMES = {"required": "Required disclosures", "practice": "Filing practices"}
_COUNTS = """
    count(*),
    count(distinct dc.company_id),
    count(*) filter (where dc.outcome = 'meets'),
    count(*) filter (where dc.outcome = 'misses' and r.decision = 'confirmed'),
    count(*) filter (where dc.outcome = 'not_applicable'),
    count(*) filter (where dc.outcome in ('misses', 'unclear') and r.decision is null)
"""
_FROM = """
    from disclosure_checks dc
    left join lateral (
        select decision from disclosure_check_reviews
        where disclosure_check_id = dc.id order by id desc limit 1
    ) r on true
    where dc.season = %s and dc.superseded_at is null
"""


@dataclass(frozen=True)
class TallyRow:
    """One check's counts for the season (or for one company)."""

    check_id: str
    tier: str
    subjects: int
    companies: int
    meets: int
    confirmed_misses: int
    not_applicable: int
    pending: int


@dataclass(frozen=True)
class Tally:
    """A season's counts, and the covered companies not checked."""

    rows: list[TallyRow]
    not_checked: list[tuple[str, str]]
    upcoming: list[tuple[str, date]]


def tally(conn: psycopg.Connection, season: int, today: date) -> Tally:
    """Count a season's live results per check, in registry order.

    Args:
        conn: Database connection.
        season: The meetings' year.
        today: The day of the report, for the not-checked list.

    Returns:
        One row per check, and the not-checked companies.
    """
    rows: list[TallyRow] = []
    for check in CHECKS:
        counts = conn.execute(
            f"select {_COUNTS} {_FROM} and dc.check_id = %s",  # noqa: S608 - fixed fragments
            (season, check.id),
        ).fetchone()
        assert counts is not None
        rows.append(TallyRow(check.id, check.tier, *counts))
    upcoming = [(m.ticker, m.meeting_date)
                for m in meetings(conn, season, today, held_only=False)
                if m.meeting_date >= today]  # fmt: skip
    return Tally(rows, not_checked(conn, season, today), upcoming)


def _by_company(conn: psycopg.Connection, season: int) -> list[tuple[str, TallyRow]]:
    found = conn.execute(
        f"""
        select c.ticker, dc.check_id, dc.tier, {_COUNTS}
        {_FROM.replace("from disclosure_checks dc", "from disclosure_checks dc join companies c on c.id = dc.company_id")}
        group by c.ticker, dc.check_id, dc.tier
        order by c.ticker, dc.check_id
        """,  # noqa: S608, E501 - fixed fragments
        (season,),
    ).fetchall()
    return [(row[0], TallyRow(*row[1:])) for row in found]


def _line(row: TallyRow) -> str:
    return (
        f"meets {row.meets}, confirmed misses {row.confirmed_misses}, "
        f"not applicable {row.not_applicable}, awaiting review {row.pending}"
    )


def render(
    result: Tally,
    out: TextIO,
    *,
    by_company: bool = False,
    conn: psycopg.Connection | None = None,
    season: int | None = None,
) -> None:
    """Print a tally, by tier, then (optionally) per company.

    Args:
        result: From ``tally``.
        out: Where to print.
        by_company: Also print each company's counts per check.
        conn: Database connection, needed for ``by_company``.
        season: The season, needed for ``by_company``.
    """
    for tier, name in TIER_NAMES.items():
        print(name, file=out)
        for row in (r for r in result.rows if r.tier == tier):
            print(f"  {row.check_id}: {row.subjects} checked at {row.companies} companies; "
                  f"{_line(row)}", file=out)  # fmt: skip
    if by_company and conn is not None and season is not None:
        print("By company", file=out)
        for ticker, row in _by_company(conn, season):
            print(f"  {ticker} {row.check_id}: {_line(row)}", file=out)
    if result.upcoming:
        listed = ", ".join(f"{ticker} ({day})" for ticker, day in result.upcoming)
        print(f"Upcoming meetings checked on their proxies: {listed}", file=out)
    if result.not_checked:
        listed = ", ".join(f"{ticker} ({reason})" for ticker, reason in result.not_checked)
        print(f"Not checked: {listed}", file=out)
