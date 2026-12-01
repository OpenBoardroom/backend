"""Tests for the voting-procedures and discovery-coverage schema (BR-45)."""

import psycopg
import pytest
from psycopg import sql
from review_seed import seed_filing


def _item(conn: psycopg.Connection) -> tuple[int, int, int]:
    seeded = seed_filing(conn)
    row = conn.execute(
        "select bi.id, m.id, f.company_id from ballot_items bi join meetings m "
        "on m.id = bi.meeting_id join filings f on f.id = m.proxy_filing_id "
        "where f.id = %s order by bi.id limit 1",
        (seeded.filing_id,),
    ).fetchone()
    assert row is not None
    return row[0], row[1], row[2]


def test_10q_and_10k_forms_allowed(conn: psycopg.Connection) -> None:
    _, _, company = _item(conn)
    for form, accession in (("10-Q", "0000320193-26-000301"), ("10-K", "0000320193-26-000302")):
        conn.execute(
            "insert into filings (accession, company_id, cik, form, filed_at, source_url) "
            "values (%s, %s, '0000320193', %s, '2026-05-01', 'https://x')",
            (accession, company, form),
        )


def test_effect_needs_its_quote(conn: psycopg.Connection) -> None:
    item, _, _ = _item(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "insert into item_vote_procedures (ballot_item_id, abstentions_effect, "
            "broker_non_votes_effect, broker_non_votes_quote) "
            "values (%s, 'no_effect', 'not_stated', null)",
            (item,),
        )


def test_deadline_and_quote_go_together(conn: psycopg.Connection) -> None:
    _, meeting, _ = _item(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update meetings set proposal_deadline = '2026-09-01' where id = %s",
                     (meeting,))  # fmt: skip


def test_procedures_run_kind(conn: psycopg.Connection) -> None:
    seeded = seed_filing(conn)
    conn.execute(
        "insert into extraction_runs (filing_id, kind, status) "
        "values (%s, 'procedures', 'submitted')",
        (seeded.filing_id,),
    )


@pytest.mark.parametrize("table", ["item_vote_procedures", "discovery_coverage"])
def test_web_ro_reads_neither(role_urls: dict[str, str], table: str) -> None:
    with (
        psycopg.connect(role_urls["web_ro"]) as web,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        web.execute(sql.SQL("select count(*) from {}").format(sql.Identifier(table)))
