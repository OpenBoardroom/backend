"""Tests on the committed company data files (data/companies.csv, data/company_ciks.csv)."""

import hashlib
import re
from collections import Counter
from datetime import date
from pathlib import Path

import psycopg
import pytest

from openboardroom.companies import SyncResult, read_companies_csv, sync_companies

DATA = Path(__file__).resolve().parent.parent / "data"
COMPANIES = DATA / "companies.csv"
CIKS = DATA / "company_ciks.csv"


def test_sp100_rows_end_with_2026() -> None:
    """From 2027 the S&P 500 list alone defines coverage, so every sp100 row ends 2026-12-31."""
    rows = [r for r in read_companies_csv(COMPANIES) if r.index == "sp100"]
    assert rows
    assert all(r.end_date == date(2026, 12, 31) for r in rows)


def test_sp500_rows_start_2027() -> None:
    """The sp500 rows are open-ended, dated 2027-01-01 and flagged approximate."""
    rows = [r for r in read_companies_csv(COMPANIES) if r.index == "sp500"]
    assert 495 <= len(rows) <= 510
    assert all(r.start_date == date(2027, 1, 1) for r in rows)
    assert all(r.end_date is None for r in rows)
    assert all(r.dates_approximate is True for r in rows)


def test_no_cik_twice_within_an_index() -> None:
    """Each company appears once per index."""
    counts = Counter((r.index, r.cik) for r in read_companies_csv(COMPANIES))
    assert [key for key, n in counts.items() if n > 1] == []


def _ivv_source() -> tuple[str, str]:
    """The IVV file name and sha256 recorded in the companies.csv header."""
    comments = [line for line in COMPANIES.read_text().splitlines() if line.startswith("#")]
    text = "\n".join(comments)
    assert "IVV" in text
    match = re.search(r"data/sources/(IVV_holdings_[0-9-]+\.csv), sha256 ([0-9a-f]+)", text)
    assert match, "header must name the IVV file and its sha256"
    name, recorded = match.groups()
    return name, recorded


def test_header_records_ivv_source() -> None:
    """The header names the IVV file and records a full sha256."""
    _, recorded = _ivv_source()
    assert len(recorded) == 64


def test_recorded_sha256_matches_saved_ivv_file() -> None:
    """The recorded sha256 matches the saved IVV file, where that file exists.

    ``data/sources/`` is gitignored (BlackRock's terms forbid redistribution),
    so a fresh clone, CI included, has no file to hash.
    """
    name, recorded = _ivv_source()
    path = DATA / "sources" / name
    if not path.exists():
        pytest.skip(f"{path.name} is not saved here (data/sources/ is gitignored)")
    assert recorded == hashlib.sha256(path.read_bytes()).hexdigest()


def test_real_data_syncs_idempotently(conn: psycopg.Connection) -> None:
    """The committed files load into an empty database, and a second sync changes nothing."""
    first = sync_companies(conn, COMPANIES, CIKS)
    assert first.added > 0
    assert sync_companies(conn, COMPANIES, CIKS) == SyncResult(added=0, updated=0)
