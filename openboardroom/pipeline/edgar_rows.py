"""A filing as EDGAR's submissions list it, and storing one (shared by discovery stages)."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time

import psycopg

from openboardroom.edgar import document_url

# Results are sometimes filed in an amendment (BNY's 2026 results came in an
# 8-K/A of an unrelated 8-K; BR-34).
RESULTS_FORMS = ("8-K", "8-K/A")


@dataclass(frozen=True)
class Row:
    """One filing from a submissions list."""

    form: str
    filed: date
    accession: str
    primary_document: str | None
    items: str


def is_results_form(form: str) -> bool:
    """Whether a filing's form can carry vote results (8-K or 8-K/A).

    Args:
        form: The EDGAR form type.

    Returns:
        True for ``8-K`` and ``8-K/A``.
    """
    return form in RESULTS_FORMS


def insert_filing(conn: psycopg.Connection, company_id: int, cik: str, row: Row) -> int | None:
    """Store a filing at ``discovered``, with EDGAR's item tag.

    An already-stored filing gets its item tag filled in when it has none.

    Args:
        conn: Connection with write access.
        company_id: The company.
        cik: The CIK it was filed under.
        row: The filing.

    Returns:
        Its id, or None when it was already stored.
    """
    inserted = conn.execute(
        """
        insert into filings
            (accession, company_id, cik, form, filed_at, source_url, primary_document,
             edgar_items)
        values (%s, %s, %s, %s, %s, %s, %s, %s)
        -- A stored filing only gets its item tag filled in, if it has none (BR-35).
        on conflict (accession) do update
            set edgar_items = coalesce(filings.edgar_items, excluded.edgar_items)
        returning id, xmax = 0
        """,
        (
            row.accession,
            company_id,
            cik,
            row.form,
            # EDGAR gives a date only; midnight UTC keeps filed_at::date
            # equal to it whatever the session time zone.
            datetime.combine(row.filed, time(), tzinfo=UTC),
            # Without a primary document this is the filing's directory,
            # still a valid link to its source.
            document_url(cik, row.accession, row.primary_document or ""),
            row.primary_document,
            row.items or None,
        ),
    ).fetchone()
    # xmax = 0 only for a row this statement inserted.
    return inserted[0] if inserted and inserted[1] else None


def fill_item_tags(conn: psycopg.Connection, rows: list[Row]) -> int:
    """Fill in EDGAR's item tag for stored filings that have none (BR-35).

    Discovery reads every row of a company's submissions; a filing stored
    before tags were kept, or one it doesn't keep (an 8-K whose tag omits
    5.07), gets its tag here.

    Args:
        conn: Connection with write access.
        rows: Submissions rows just read.

    Returns:
        How many filings were updated.
    """
    tagged = [(row.accession, row.items) for row in rows if row.items]
    if not tagged:
        return 0
    return conn.execute(
        """
        update filings f set edgar_items = v.items
        from unnest(%s::text[], %s::text[]) as v(accession, items)
        where f.accession = v.accession and f.edgar_items is null
        """,
        ([a for a, _ in tagged], [i for _, i in tagged]),
    ).rowcount
