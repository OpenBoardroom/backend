"""Finding vote results that EDGAR's item tag leaves out (BR-34).

Discovery keeps an 8-K only when EDGAR tags it with item 5.07. Salesforce's
2026 results 8-K has an Item 5.07 section but is tagged ``5.02,9.01``. So for
each stored meeting held a week ago or more with no results filing, the
company's other 8-Ks and 8-K/As from the two weeks after the meeting are read,
and any with an Item 5.07 heading is collected. Each find, and each meeting
still without results, is recorded as a data-quality note.
"""

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

import psycopg

from openboardroom.companies import CikRange, CoveredCompany
from openboardroom.edgar import EdgarClient, EdgarError
from openboardroom.pipeline.edgar_rows import Row, insert_filing, is_results_form
from openboardroom.quality.notes import record_note, resolve_missing
from openboardroom.text import to_text

# A 5.07 8-K is due within four business days; a week leaves room.
WAIT = timedelta(days=7)
# How far after the meeting a results filing is looked for.
SEARCH = timedelta(days=14)
# A results filing stored within this long after the meeting counts as found.
FOUND = timedelta(days=30)
# The item's heading, at the start of a line; a mention mid-sentence doesn't count.
_HEADING = re.compile(r"(?im)^\s*item\s*5\.07\b")


@dataclass(frozen=True)
class GapResult:
    """What gap detection found for one company.

    Attributes:
        collected: Accessions of results filings stored.
        notes: New data-quality notes, counted by kind.
    """

    collected: list[str] = field(default_factory=lambda: [])
    notes: dict[str, int] = field(default_factory=lambda: {})


def has_results_heading(text: str) -> bool:
    """Whether a document's text has an Item 5.07 heading at the start of a line.

    Args:
        text: Plain text of the document.

    Returns:
        True when it does.
    """
    return _HEADING.search(text) is not None


def _waiting_meetings(
    conn: psycopg.Connection, company_id: int, since: date, today: date
) -> list[tuple[int, date]]:
    """Held meetings (a week or more ago, on or after ``since``) with no results filing."""
    rows = conn.execute(
        """
        select m.id, m.meeting_date from meetings m
        where m.company_id = %(company)s
          and m.meeting_date between %(since)s and %(held)s
          and not exists (
              select 1 from filings f
              where f.company_id = m.company_id and f.form in ('8-K', '8-K/A')
                and f.filed_at::date between m.meeting_date and m.meeting_date + %(found)s
          )
        order by m.meeting_date
        """,
        {"company": company_id, "since": since, "held": today - WAIT, "found": FOUND.days},
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def resolve_found(conn: psycopg.Connection, company_id: int) -> None:
    """Resolve missing-results notes for meetings whose results filing is now stored.

    Args:
        conn: Connection with write access.
        company_id: The company.
    """
    rows = conn.execute(
        """
        select n.meeting_id from data_quality_notes n join meetings m on m.id = n.meeting_id
        where n.kind = 'results_missing' and n.resolved_at is null and n.company_id = %s
          and exists (
              select 1 from filings f
              where f.company_id = m.company_id and f.form in ('8-K', '8-K/A')
                and f.filed_at::date between m.meeting_date and m.meeting_date + %s
          )
        """,
        (company_id, FOUND.days),
    ).fetchall()
    for (meeting_id,) in rows:
        resolve_missing(conn, meeting_id)


def _stored(conn: psycopg.Connection, accession: str) -> bool:
    return (
        conn.execute("select 1 from filings where accession = %s", (accession,)).fetchone()
        is not None
    )


def _text(client: EdgarClient, cik: str, row: Row) -> str | None:
    """The candidate's text, or None when EDGAR doesn't have its document (404)."""
    if not row.primary_document:
        return None
    try:
        return to_text(client.document(cik, row.accession, row.primary_document))
    except EdgarError as error:
        if error.status == 404:
            return None
        raise


def _count(notes: dict[str, int], kind: str) -> None:
    notes[kind] = notes.get(kind, 0) + 1


def find_gaps(
    conn: psycopg.Connection,
    client: EdgarClient,
    company: CoveredCompany,
    rows: list[tuple[CikRange, Row]],
    *,
    since: date,
    today: date,
) -> GapResult:
    """Collect a company's results filings that the item tag leaves out.

    Args:
        conn: Connection with write access, inside the caller's transaction.
        client: EDGAR client (rate limit and User-Agent apply).
        company: The covered company.
        rows: Every submissions row read for it, with the CIK range it came from.
        since: The discovery window's first day; earlier meetings aren't searched,
            since their candidates may not be in ``rows``.
        today: The day of the run.

    Returns:
        The filings collected and the notes recorded.

    Raises:
        EdgarError: When EDGAR refuses or can't be reached (a 404 skips the candidate).
    """
    result = GapResult()
    resolve_found(conn, company.company_id)
    for meeting_id, meeting_date in _waiting_meetings(conn, company.company_id, since, today):
        last = meeting_date + SEARCH
        found = False
        for cik_range, row in rows:
            if not (
                is_results_form(row.form)
                and meeting_date <= row.filed <= last
                and cik_range.valid_from <= row.filed
                and (cik_range.valid_to is None or row.filed <= cik_range.valid_to)
                and not _stored(conn, row.accession)
            ):
                continue
            text = _text(client, cik_range.cik, row)
            if text is None or not has_results_heading(text):
                continue
            filing_id = insert_filing(conn, company.company_id, cik_range.cik, row)
            # Not stored a moment ago (``_stored``), so this inserted it, and a
            # new filing has no notes yet.
            assert filing_id is not None
            found = True
            result.collected.append(row.accession)
            tag = row.items or "(none)"
            record_note(conn, "results_untagged", company.company_id,
                        f"Item 5.07 heading in the document; EDGAR item tag {tag}",
                        filing_id=filing_id)  # fmt: skip
            _count(result.notes, "results_untagged")
            if row.form == "8-K/A":
                record_note(conn, "results_in_amendment", company.company_id,
                            f"form 8-K/A; EDGAR item tag {tag}", filing_id=filing_id)  # fmt: skip
                _count(result.notes, "results_in_amendment")
        if found:
            resolve_missing(conn, meeting_id)
        elif record_note(
            conn, "results_missing", company.company_id,
            f"searched 8-K and 8-K/A filed {meeting_date}..{last}", meeting_id=meeting_id,
        ):  # fmt: skip
            _count(result.notes, "results_missing")
    return result
