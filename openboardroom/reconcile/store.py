"""Linking 8-Ks to meetings, matching their results to items, and writing them.

Spec §6.5 and its update of 2026-11-28. An 8-K belongs to the stored meeting
on the date it states. Items match by number and part; nominees by name
(see ``names``). Anything that doesn't line up
is a problem, and a problem sends the 8-K to review.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, cast

import psycopg

from openboardroom.reconcile import names
from openboardroom.reconcile.outcome import Counts, Kind, Standard, compute

# A stored meeting this soon before an 8-K makes a results read worth a call.
RECENT_DAYS = 60


@dataclass(frozen=True)
class EightK:
    """A fetched 8-K waiting for its results read.

    Attributes:
        filing_id: The 8-K.
        accession: Its accession number.
        company_id: The company.
        filed_at: The 8-K's filing date.
        has_recent_meeting: Whether the company has a stored meeting in the
            ``RECENT_DAYS`` before the 8-K; without one it is set aside
            without a call.
    """

    filing_id: int
    accession: str
    company_id: int
    filed_at: date
    has_recent_meeting: bool


@dataclass(frozen=True)
class StoredItem:
    """A ballot item as matching sees it."""

    id: int
    number: str
    title: str | None
    category: str | None
    status: str
    standard: Standard
    nominees: list[tuple[int, str]] = field(default_factory=lambda: [])


@dataclass(frozen=True)
class MeetingItems:
    """A meeting's items, with what outcomes need."""

    meeting_id: int
    shares_outstanding: int | None
    items: list[StoredItem]


@dataclass(frozen=True)
class ResultRow:
    """One ``vote_results`` row to write."""

    ballot_item_id: int
    nominee_id: int | None
    counts: Counts
    outcome: str | None
    computed_outcome: str | None
    outcome_quote: str | None

    @property
    def disagrees(self) -> bool:
        """Whether the stated and computed outcomes both exist and differ."""
        return bool(
            self.outcome and self.computed_outcome and self.outcome != self.computed_outcome
        )


@dataclass(frozen=True)
class MatchResult:
    """What matching a results read found.

    Attributes:
        problems: Each mismatch; any sends the 8-K to review.
        rows: The rows that matched, ready to write.
    """

    problems: list[str]
    rows: list[ResultRow]


def pending_8ks(
    conn: psycopg.Connection,
    limit: int | None = None,
    accession: str | None = None,
    *,
    include_submitted: bool = False,
    stage: str = "fetched",
) -> list[EightK]:
    """Fetched 8-Ks with no results read waiting on a batch, in id order.

    Args:
        conn: Database connection.
        limit: At most this many; all when None.
        accession: Only this filing, when given.
        include_submitted: Also 8-Ks waiting on a batch (collect finds them again).
        stage: The 8-Ks' stage; ``in_review`` for a recheck.

    Returns:
        The 8-Ks.
    """
    rows = conn.execute(
        """
        select f.id, f.accession, f.company_id, f.filed_at::date, exists (
            select 1 from meetings m
            where m.company_id = f.company_id
              and m.meeting_date between f.filed_at::date - %(days)s and f.filed_at::date
        )
        from filings f
        where f.form in ('8-K', '8-K/A') and f.stage = %(stage)s
          and (%(accession)s::text is null or f.accession = %(accession)s)
          and (%(submitted)s or not exists (
              select 1 from extraction_runs r where r.filing_id = f.id and r.status = 'submitted'
          ))
        order by f.id
        limit %(limit)s
        """,
        {
            "days": RECENT_DAYS,
            "accession": accession,
            "limit": limit,
            "submitted": include_submitted,
            "stage": stage,
        },  # fmt: skip
    ).fetchall()
    return [EightK(*row) for row in rows]


def latest_meeting_before(conn: psycopg.Connection, company_id: int, day: date) -> int | None:
    """The company's most recent stored meeting on or before ``day``.

    Args:
        conn: Database connection.
        company_id: The company.
        day: The 8-K's filing date.

    Returns:
        The meeting id, or None.
    """
    row = conn.execute(
        "select id from meetings where company_id = %s and meeting_date <= %s "
        "order by meeting_date desc, id desc limit 1",
        (company_id, day),
    ).fetchone()
    return row[0] if row else None


def meeting_for(conn: psycopg.Connection, company_id: int, day: date) -> int | None:
    """The company's stored meeting on exactly ``day``, the date the 8-K states.

    Args:
        conn: Database connection.
        company_id: The company.
        day: The meeting date the 8-K states.

    Returns:
        The meeting id, or None.
    """
    row = conn.execute(
        "select id from meetings where company_id = %s and meeting_date = %s "
        "order by id desc limit 1",
        (company_id, day),
    ).fetchone()
    return row[0] if row else None


def items_for(conn: psycopg.Connection, meeting_id: int) -> MeetingItems:
    """A meeting's items, standards, and nominees, in ballot order.

    Args:
        conn: Database connection.
        meeting_id: The meeting.

    Returns:
        The items and the meeting's share count.
    """
    meeting = conn.execute(
        "select shares_outstanding from meetings where id = %s", (meeting_id,)
    ).fetchone()
    rows = conn.execute(
        """
        select bi.id, bi.number, bi.title, bi.category, bi.status, bi.vote_base,
               bi.vote_threshold_pct, bi.abstentions_count_against,
               array(select n.id from nominees n where n.ballot_item_id = bi.id
                     order by n.position),
               array(select n.name from nominees n where n.ballot_item_id = bi.id
                     order by n.position)
        from ballot_items bi where bi.meeting_id = %s order by bi.id
        """,
        (meeting_id,),
    ).fetchall()
    items = [
        StoredItem(
            row[0], row[1], row[2], row[3], row[4],
            Standard(row[5], cast(Decimal | None, row[6]), row[7]),
            list(zip(row[8], row[9], strict=True)),
        )
        for row in rows
    ]  # fmt: skip
    return MeetingItems(meeting_id, meeting[0] if meeting else None, items)


def prompt_items(meeting: MeetingItems) -> list[dict[str, object]]:
    """The items as the results prompt shows them: number, title, category, nominees.

    Args:
        meeting: The meeting's items.

    Returns:
        One object per item.
    """
    return [
        {"number": i.number, "title": i.title, "category": i.category,
         "nominees": [name for _, name in i.nominees]}
        for i in meeting.items
    ]  # fmt: skip


def _kind(item: StoredItem) -> Kind:
    return "frequency" if item.category == "say_on_pay_frequency" else "item"


def _row(
    item_id: int,
    nominee_id: int | None,
    entry: dict[str, Any],
    standard: Standard,
    shares: int | None,
    kind: Kind,
    problems: list[str],
    label: str,
) -> ResultRow:
    counts = Counts.from_read(entry["counts"])
    stated = entry["stated_outcome"]
    computed = None if stated == "not_presented" else compute(standard, counts, shares, kind=kind)
    if stated and computed and stated != computed:
        problems.append(f"{label}: the 8-K says {stated}, the counts give {computed}")
    return ResultRow(item_id, nominee_id, counts, stated, computed, entry["outcome_quote"] or None)


def pair_nominees(
    stored: list[tuple[int, str]], read: list[str], label: str
) -> tuple[dict[int, int], list[str]]:
    """Pair each nominee the 8-K read names with one stored nominee.

    Args:
        stored: The item's stored nominees, as ``(id, name)``.
        read: The names the read gives, in order.
        label: The item, for messages ("item 1").

    Returns:
        ``{read index: stored nominee id}`` for the names that pair, and one
        problem per name that pairs with none or several, per repeated name,
        per pair of stored nominees that can't be told apart, and per stored
        nominee left without a result.
    """
    parsed = [(nominee_id, name, names.parse(name)) for nominee_id, name in stored]
    problems: list[str] = []
    for i, (_, first, a) in enumerate(parsed):
        for _, second, b in parsed[i + 1 :]:
            if names.compatible(a, b):
                problems.append(
                    f"{label}: stored nominees {first} and {second} can't be told apart"
                )
    pairs: dict[int, int] = {}
    for index, name in enumerate(read):
        candidates = [(nid, sname) for nid, sname, p in parsed
                      if names.compatible(names.parse(name), p)]  # fmt: skip
        if not candidates:
            problems.append(f"{label}: nominee {name} isn't one we stored")
        elif len(candidates) > 1:
            which = " and ".join(sname for _, sname in candidates)
            problems.append(f"{label}: nominee {name} could be {which}")
        elif candidates[0][0] in pairs.values():
            problems.append(f"{label}: the 8-K read names {name} twice")
        else:
            pairs[index] = candidates[0][0]
    for nominee_id, name, _ in parsed:
        if nominee_id not in pairs.values():
            problems.append(f"{label}: stored nominee {name} has no result")
    return pairs, problems


def _nominee_rows(
    item: StoredItem, entry: dict[str, Any], shares: int | None, problems: list[str]
) -> list[ResultRow]:
    label = f"item {item.number}"
    pairs, found = pair_nominees(item.nominees, [n["name"] for n in entry["nominees"]], label)
    problems += found
    return [
        _row(item.id, pairs[i], nominee, item.standard, shares, "nominee", problems,
             f"{label}, {nominee['name']}")
        for i, nominee in enumerate(entry["nominees"])
        if i in pairs
    ]  # fmt: skip


def _has_votes(entry: dict[str, Any]) -> bool:
    entries = [entry, *entry["nominees"]]
    return any(v is not None for e in entries for v in e["counts"].values())


def stored_elsewhere(conn: psycopg.Connection, filing_id: int, rows: list[ResultRow]) -> list[str]:
    """Rows that already have results from another 8-K (an amendment, say).

    Args:
        conn: Database connection.
        filing_id: The 8-K being reconciled.
        rows: Rows from ``match``.

    Returns:
        One problem per item with results from another filing.
    """
    item_ids = sorted({row.ballot_item_id for row in rows})
    found = conn.execute(
        """
        select distinct bi.number, f.accession from vote_results vr
        join ballot_items bi on bi.id = vr.ballot_item_id
        join filings f on f.id = vr.source_filing_id
        where vr.ballot_item_id = any(%s) and vr.source_filing_id <> %s
        order by bi.number, f.accession
        """,
        (item_ids, filing_id),
    ).fetchall()
    return [f"item {number} already has results from {accession}" for number, accession in found]


def match(read: dict[str, Any], meeting: MeetingItems) -> MatchResult:
    """Match a checked results read to the meeting's stored items.

    Args:
        read: The model's output, already passed by ``results.problems``.
        meeting: The meeting's stored items.

    Returns:
        Every mismatch, and the rows that matched.
    """
    ours = {item.number: item for item in meeting.items}
    problems: list[str] = []
    rows: list[ResultRow] = []
    seen: set[str] = set()
    for entry in read["items"]:
        key = f"{entry['number']}{entry['part']}"
        item = ours.get(key)
        if item is None:
            problems.append(f"item {key} isn't on the ballot we stored")
            continue
        if key in seen:
            problems.append(f"item {key} appears twice in the 8-K read")
            continue
        seen.add(key)
        if item.status == "withdrawn" and _has_votes(entry):
            problems.append(f"item {key} is withdrawn, but the 8-K read reports votes on it")
            continue
        shares = meeting.shares_outstanding
        rows.append(
            _row(item.id, None, entry, item.standard, shares, _kind(item), problems,
                 f"item {key}")
        )  # fmt: skip
        if item.nominees or entry["nominees"]:
            rows += _nominee_rows(item, entry, shares, problems)
    for item in meeting.items:
        if item.number not in seen and item.status == "active":
            problems.append(f"item {item.number} has no result in the 8-K")
    return MatchResult(problems, rows)


def write_results(
    conn: psycopg.Connection, filing_id: int, run_id: int | None, rows: list[ResultRow]
) -> int:
    """Insert result rows, keeping any row already stored (published ones included).

    Args:
        conn: Database connection, inside the caller's transaction.
        filing_id: The 8-K the results come from.
        run_id: The reconcile run that read them, if any.
        rows: Rows from ``match``.

    Returns:
        How many rows were inserted.
    """
    inserted = 0
    for row in rows:
        c = row.counts
        cursor = conn.execute(
            """
            insert into vote_results (
                ballot_item_id, nominee_id, votes_for, votes_against, abstentions,
                votes_withheld, broker_non_votes, votes_one_year, votes_two_years,
                votes_three_years, outcome, computed_outcome, outcome_quote,
                source_filing_id, extraction_run_id
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (ballot_item_id, nominee_id) do nothing
            """,
            (
                row.ballot_item_id, row.nominee_id, c.votes_for, c.against, c.abstain,
                c.withheld, c.broker_non_votes, c.one_year, c.two_years, c.three_years,
                row.outcome, row.computed_outcome, row.outcome_quote, filing_id, run_id,
            ),
        )  # fmt: skip
        inserted += cursor.rowcount
    return inserted
