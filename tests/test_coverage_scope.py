"""Tests that coverage follows every index in COVERED_INDEXES, on the meeting date (BR-76)."""

import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import psycopg
from llm_replay import Recorder, mock_client
from llm_replay import stream_response as stream

from openboardroom.companies import COVERED_INDEXES, covered_companies, sync_companies
from openboardroom.config import Settings
from openboardroom.edgar import EdgarClient, RateLimiter
from openboardroom.extract.llm import LlmSettings
from openboardroom.pipeline.discover import discover
from openboardroom.pipeline.extract import ExtractResult, extract_direct
from openboardroom.quality import scope

FIXTURES = Path(__file__).resolve().parent / "fixtures"
HEADER = "cik,ticker,name,index,start_date,end_date,dates_approximate\n"
A = "0000000001,AAA,A Inc.,{index},{start},{end},false\n"
B = "0000000002,BBB,B Inc.,sp500,2027-01-01,,false\n"
C = "0000000003,CCC,C Inc.,sp100,2026-01-01,2026-12-31,false\n"
B_CIK = "0000000002"


def seed(conn: psycopg.Connection, tmp_path: Path, *rows: str) -> None:
    path = tmp_path / "companies.csv"
    path.write_text(HEADER + "".join(rows))
    sync_companies(conn, path)


def ids(conn: psycopg.Connection, start: date, end: date) -> list[str]:
    return [c.ticker for c in covered_companies(conn, COVERED_INDEXES, start, end)]


def test_covered_companies_pools_indexes(conn: psycopg.Connection, tmp_path: Path) -> None:
    seed(
        conn,
        tmp_path,
        A.format(index="sp100", start="2026-01-01", end="2026-12-31"),
        A.format(index="sp500", start="2027-01-01", end=""),
    )

    found = covered_companies(conn, COVERED_INDEXES, date(2026, 12, 1), date(2027, 2, 1))

    assert [c.ticker for c in found] == ["AAA"]
    assert [(m.start, m.end) for m in found[0].memberships] == [
        (date(2026, 1, 1), date(2026, 12, 31)),
        (date(2027, 1, 1), None),
    ]
    assert found[0].membership_start == date(2026, 1, 1)
    assert found[0].membership_end is None


def test_sp500_only_company_not_covered_in_2026(conn: psycopg.Connection, tmp_path: Path) -> None:
    seed(conn, tmp_path, B)

    assert ids(conn, date(2026, 3, 1), date(2026, 6, 30)) == []


def test_left_sp100_not_covered_in_2027(conn: psycopg.Connection, tmp_path: Path) -> None:
    seed(conn, tmp_path, C)

    assert ids(conn, date(2027, 3, 1), date(2027, 6, 30)) == []


def test_discover_polls_sp500_company(conn: psycopg.Connection, tmp_path: Path) -> None:
    seed(conn, tmp_path, B)
    submissions: dict[str, Any] = {
        "cik": B_CIK,
        "name": "B Inc.",
        "tickers": ["BBB"],
        "filings": {
            "recent": {
                "accessionNumber": ["0000000002-27-000001"],
                "filingDate": ["2027-02-10"],
                "form": ["DEF 14A"],
                "items": [""],
                "primaryDocument": ["b-def14a.htm"],
            },
            "files": [],
        },
    }
    tickers = {"0": {"cik_str": 2, "ticker": "BBB", "title": "B Inc."}}

    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        files = {"CIK0000000002.json": submissions, "company_tickers.json": tickers}
        return httpx.Response(200, json=files[name]) if name in files else httpx.Response(404)

    settings = Settings(
        database_url="postgresql://u:p@localhost/db",
        edgar_user_agent="Test Org test@example.org",
        edgar_max_rps=10.0,
        cache_dir=Path("./cache"),
    )
    limiter = RateLimiter(10.0, clock=lambda: 0.0, sleep=lambda _: None)
    with EdgarClient(
        settings, transport=httpx.MockTransport(handler), limiter=limiter, sleep=lambda _: None
    ) as client:
        result = discover(conn, client, date(2027, 2, 1), date(2027, 2, 28))

    assert result.new == 1
    row = conn.execute("select accession, form from filings").fetchone()
    assert row == ("0000000002-27-000001", "DEF 14A")


def test_extract_sets_2026_meeting_of_sp500_only_company_out_of_scope(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    # Extraction checks the meeting date against every membership, so B (an
    # sp500 member only from 2027) is out of scope for a 2026 meeting.
    seed(conn, tmp_path, B)
    conn.execute(
        "insert into filings (accession, company_id, cik, form, filed_at, source_url, stage) "
        "select '0000000002-26-000001', id, cik, 'DEF 14A', '2026-10-01', "
        "'https://www.sec.gov/x', 'fetched' from companies where cik = %s",
        (B_CIK,),
    )
    text = (FIXTURES / "filings" / "aapl-2024-def14a.txt").read_text(encoding="utf-8")
    (tmp_path / "0000000002-26-000001.txt").write_text(
        text.replace("February 28, 2024", "November 20, 2026"), encoding="utf-8"
    )
    message = json.loads((FIXTURES / "llm" / "aapl-2024.message.json").read_text(encoding="utf-8"))
    block = next(b for b in message["content"] if b["type"] == "text")
    output = json.loads(block["text"])
    output["meeting"]["date"] = "2026-11-20"
    output["meeting"]["date_quote"] = output["meeting"]["date_quote"].replace(
        "February 28, 2024", "November 20, 2026"
    )
    block["text"] = json.dumps(output)

    settings = LlmSettings(model="claude-opus-5-5", effort="high", max_tokens=64000)
    result = extract_direct(conn, mock_client(Recorder(stream(message))), settings, tmp_path)

    assert result == ExtractResult(checked=0, in_review=0, out_of_scope=1, failed=0, submitted=0)
    row = conn.execute("select stage from filings").fetchone()
    assert row == ("out_of_scope",)


def test_quality_scope_2027_includes_sp500_company(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    seed(conn, tmp_path, B)

    in_2027 = scope.not_checked(conn, 2027, date(2027, 6, 30))
    in_2026 = scope.not_checked(conn, 2026, date(2026, 11, 30))

    assert [ticker for ticker, _ in in_2027] == ["BBB"]
    assert in_2026 == []
