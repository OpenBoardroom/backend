"""Tests for EDGAR filing discovery (spec §6.1). HTTP is faked with httpx.MockTransport.

The submissions fixtures are trimmed copies of real EDGAR JSON (downloaded
2026-11-21). ``submissions_page.json`` is synthetic: same shape as a real
``filings.files`` page, with made-up accessions. ``company_tickers.json`` is
synthetic, in the real shape of https://www.sec.gov/files/company_tickers.json.
"""

import json
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, cast

import httpx
import psycopg
import pytest
from review_seed import seed_filing

from openboardroom.cli import main
from openboardroom.companies import sync_companies
from openboardroom.config import Settings
from openboardroom.edgar import EdgarClient, EdgarError, RateLimiter
from openboardroom.pipeline.discover import (
    CikDriftNotice,
    DiscoverResult,
    SuccessorNotice,
    discover,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
EDGAR = FIXTURES / "edgar"
XOM = FIXTURES / "companies_xom.csv"
XOM_CIKS = FIXTURES / "company_ciks_xom.csv"
HEADER = "cik,ticker,name,index,start_date,end_date,dates_approximate\n"
APPLE_PAGE = "CIK0000320193-submissions-001.json"

SEASON = (date(2026, 1, 1), date(2026, 12, 31))


def load(name: str) -> dict[str, Any]:
    return json.loads((EDGAR / name).read_text())


class FakeEdgar:
    """Serves submissions JSON by file name and records every requested name."""

    def __init__(self, files: dict[str, Any]) -> None:
        """Map EDGAR file names (``CIK0000320193.json``) to the JSON to return.

        ``company_tickers.json`` is served from the fixture unless ``files`` replaces it.
        """
        self.files: dict[str, Any] = {"company_tickers.json": load("company_tickers.json"), **files}
        self.requested: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        """Answer a request with the named file's JSON, or 404."""
        name = request.url.path.rsplit("/", 1)[-1]
        self.requested.append(name)
        if name not in self.files:
            return httpx.Response(404)
        value = self.files[name]
        if isinstance(value, bytes):  # a document
            return httpx.Response(200, content=value)
        if isinstance(value, int):  # an error status
            return httpx.Response(value)
        return httpx.Response(200, json=value)

    def client(self) -> EdgarClient:
        """Return a real EdgarClient that talks to this fake, with no rate-limit waits."""
        settings = Settings(
            database_url="postgresql://u:p@localhost/db",
            edgar_user_agent="Test Org test@example.org",
            edgar_max_rps=10.0,
            cache_dir=Path("./cache"),
        )
        limiter = RateLimiter(10.0, clock=lambda: 0.0, sleep=lambda _: None)
        return EdgarClient(
            settings,
            transport=httpx.MockTransport(self.handler),
            limiter=limiter,
            sleep=lambda _: None,
        )


def apple_edgar() -> FakeEdgar:
    return FakeEdgar(
        {
            "CIK0000320193.json": load("submissions_aapl.json"),
            APPLE_PAGE: load("submissions_page.json"),
        }
    )


def xom_edgar() -> FakeEdgar:
    return FakeEdgar(
        {
            "CIK0000034088.json": load("submissions_xom_0000034088.json"),
            "CIK0002115436.json": load("submissions_xom_0002115436.json"),
        }
    )


def apple_only(tmp_path: Path, *memberships: str) -> Path:
    """Write a companies CSV with one AAPL row per ``start,end`` membership."""
    path = tmp_path / "companies.csv"
    rows = "".join(f"0000320193,AAPL,Apple Inc.,sp100,{m},false\n" for m in memberships)
    path.write_text(HEADER + rows)
    return path


def stored(conn: psycopg.Connection) -> list[tuple[str, str, str, str]]:
    rows = conn.execute(
        "select filed_at::date::text, form, accession, cik from filings "
        "order by filed_at, accession"
    ).fetchall()
    return [tuple(r) for r in rows]


def run(conn: psycopg.Connection, edgar: FakeEdgar, start: date, end: date) -> DiscoverResult:
    with edgar.client() as client:
        return discover(conn, client, start, end)


def test_discovers_proxy_supplement_and_results(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    edgar = FakeEdgar({"CIK0000320193.json": load("submissions_aapl.json")})

    result = run(conn, edgar, date(2026, 1, 1), date(2026, 12, 31))

    assert result.new == 3
    assert result.existing == 0
    assert stored(conn) == [
        ("2026-01-08", "DEF 14A", "0001308179-26-000008", "0000320193"),
        ("2026-01-08", "DEFA14A", "0001308179-26-000009", "0000320193"),
        ("2026-02-24", "8-K", "0001140361-26-006577", "0000320193"),
    ]
    row = conn.execute(
        "select stage, source_url, primary_document from filings "
        "where accession = '0001308179-26-000008'"
    ).fetchone()
    assert row == (
        "discovered",
        "https://www.sec.gov/Archives/edgar/data/320193/000130817926000008/aapl014016-def14a.htm",
        "aapl014016-def14a.htm",
    )
    # filings.recent reaches back past 2026, so no paged file is read.
    assert APPLE_PAGE not in edgar.requested


def test_8k_without_507_ignored(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    run(conn, apple_edgar(), *SEASON)

    accessions = {r[2] for r in stored(conn)}
    # 2026-01-29 earnings (2.02,9.01) and 2026-04-20 (5.02) are 8-Ks without 5.07.
    assert "0000320193-26-000005" not in accessions
    assert "0001140361-26-015711" not in accessions


def test_rerun_is_noop(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    run(conn, apple_edgar(), *SEASON)

    again = run(conn, apple_edgar(), *SEASON)

    assert again == DiscoverResult(new=0, existing=3)
    assert conn.execute("select count(*) from filings").fetchone() == (3,)


def test_company_with_no_filings_in_window(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))

    result = run(conn, apple_edgar(), date(2026, 3, 1), date(2026, 3, 31))

    assert result.new == 0
    assert stored(conn) == []


def test_reads_paged_file_for_older_window(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2010-01-01,"))
    edgar = apple_edgar()

    result = run(conn, edgar, date(2015, 1, 1), date(2015, 12, 31))

    assert APPLE_PAGE in edgar.requested
    assert result.new == 2
    assert [(r[0], r[1]) for r in stored(conn)] == [
        ("2015-01-28", "DEF 14A"),
        ("2015-03-10", "8-K"),
    ]


def test_membership_limits_window(conn: psycopg.Connection, tmp_path: Path) -> None:
    """Apple leaves on 2026-01-31, so its 2026-02-24 results 8-K is outside its membership."""
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,2026-01-31"))

    result = run(conn, apple_edgar(), *SEASON)

    assert result.new == 2
    assert [r[2] for r in stored(conn)] == ["0001308179-26-000008", "0001308179-26-000009"]


def synthetic_submissions(*rows: tuple[str, str, str, str]) -> dict[str, Any]:
    """Build submissions JSON from (form, filingDate, accession, items) rows."""
    return {
        "cik": "320193",
        "filings": {
            "recent": {
                "form": [r[0] for r in rows],
                "filingDate": [r[1] for r in rows],
                "accessionNumber": [r[2] for r in rows],
                "items": [r[3] for r in rows],
                "primaryDocument": ["doc.htm" for _ in rows],
            },
            "files": [],
        },
    }


def test_membership_gap_excludes_filings(conn: psycopg.Connection, tmp_path: Path) -> None:
    """A filing whose lookahead falls in the gap between memberships is excluded.

    2026-04-15 looks ahead to 2026-10-12, overlapping neither membership, even
    though it is inside their merged span; 2026-07-01 reaches 2026-12-28, past
    the second membership's start.
    """
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,2026-03-31", "2026-12-01,"))
    edgar = FakeEdgar(
        {
            "CIK0000320193.json": synthetic_submissions(
                ("DEFA14A", "2026-07-01", "0009999999-26-000002", ""),
                ("DEFA14A", "2026-04-15", "0009999999-26-000001", ""),
            )
        }
    )

    result = run(conn, edgar, *SEASON)

    assert result.new == 1
    assert [r[2] for r in stored(conn)] == ["0009999999-26-000002"]


def test_proxy_filed_before_membership_start_is_kept(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    """A proxy for a January meeting is filed in December, before a 2026-01-01 membership."""
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    edgar = FakeEdgar(
        {
            "CIK0000320193.json": synthetic_submissions(
                ("DEF 14A", "2025-12-10", "0009999999-25-000001", "")
            )
        }
    )

    result = run(conn, edgar, date(2025, 9, 1), date(2026, 12, 31))

    assert result.new == 1
    assert [r[2] for r in stored(conn)] == ["0009999999-25-000001"]


def test_filing_long_before_membership_is_dropped(conn: psycopg.Connection, tmp_path: Path) -> None:
    """2025-03-01 is more than 180 days before a 2026-01-01 membership."""
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    edgar = FakeEdgar(
        {
            "CIK0000320193.json": synthetic_submissions(
                ("DEF 14A", "2025-03-01", "0009999999-25-000001", "")
            )
        }
    )

    result = run(conn, edgar, date(2025, 1, 1), date(2026, 12, 31))

    assert result.new == 0
    assert stored(conn) == []


def one_filing(form: str, filed: str, items: str = "") -> FakeEdgar:
    """EDGAR serving Apple with one synthetic filing."""
    return FakeEdgar(
        {"CIK0000320193.json": synthetic_submissions((form, filed, "0009999999-26-000001", items))}
    )


def test_short_window_before_membership_start_finds_proxy(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    """A December-only run still polls a company whose membership starts in January."""
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))

    result = run(conn, one_filing("DEF 14A", "2025-12-10"), date(2025, 12, 1), date(2025, 12, 31))

    assert result.new == 1


def test_results_8k_shortly_after_membership_end_is_kept(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    """The meeting fell inside the membership; its 5.07 8-K came a few days after it ended."""
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,2026-01-31"))

    result = run(conn, one_filing("8-K", "2026-02-05", "5.07"), *SEASON)

    assert result.new == 1


def test_results_8k_long_after_membership_end_is_dropped(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,2026-01-31"))

    result = run(conn, one_filing("8-K", "2026-02-24", "5.07"), *SEASON)

    assert result.new == 0


@pytest.mark.parametrize(
    ("membership", "filed", "kept"),
    [
        # 180 and 181 days before a 2026-01-01 start.
        ("2026-01-01,", "2025-07-05", True),
        ("2026-01-01,", "2025-07-04", False),
        # 14 and 15 days after a 2026-01-31 end.
        ("2026-01-01,2026-01-31", "2026-02-14", True),
        ("2026-01-01,2026-01-31", "2026-02-15", False),
    ],
)
def test_membership_match_boundaries(
    conn: psycopg.Connection, tmp_path: Path, membership: str, filed: str, kept: bool
) -> None:
    sync_companies(conn, apple_only(tmp_path, membership))

    result = run(conn, one_filing("DEFA14A", filed), date(2025, 7, 1), date(2026, 3, 31))

    assert result.new == int(kept)


@pytest.mark.parametrize("document", ["", "   "])
def test_empty_primary_document_stored_as_null(
    conn: psycopg.Connection, tmp_path: Path, document: str
) -> None:
    """An empty name would point fetch at the filing's directory index, not the proxy."""
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    submissions = synthetic_submissions(("DEF 14A", "2026-01-08", "0009999999-26-000001", ""))
    submissions["filings"]["recent"]["primaryDocument"] = [document]

    result = run(conn, FakeEdgar({"CIK0000320193.json": submissions}), *SEASON)

    assert result.new == 1
    row = conn.execute(
        "select primary_document from filings where accession = '0009999999-26-000001'"
    ).fetchone()
    assert row == (None,)


def test_xom_filings_come_from_both_ciks(conn: psycopg.Connection) -> None:
    """2026 proxy and results come from the old CIK; later supplements from the new one."""
    sync_companies(conn, XOM, XOM_CIKS)

    result = run(conn, xom_edgar(), *SEASON)

    rows = stored(conn)
    old = [r for r in rows if r[3] == "0000034088"]
    new = [r for r in rows if r[3] == "0002115436"]
    assert [r[1] for r in old].count("DEF 14A") == 1
    assert [r[1] for r in old].count("DEFA14A") == 10
    assert [(r[0], r[1], r[2]) for r in old if r[1] == "8-K"] == [
        ("2026-05-29", "8-K", "0000034088-26-000078")
    ]
    assert all(r[0] <= "2026-06-30" for r in old)
    assert [(r[0], r[1]) for r in new] == [("2026-10-16", "DEFA14A"), ("2026-11-12", "DEFA14A")]
    assert result.new == 14
    url = conn.execute(
        "select source_url from filings where accession = '0001193125-26-457440'"
    ).fetchone()
    assert url == (
        "https://www.sec.gov/Archives/edgar/data/2115436/000119312526457440/d173488ddefa14a.htm",
    )


def test_cik_not_in_use_during_window_not_polled(conn: psycopg.Connection) -> None:
    """Companies are selected over widened dates, but only CIKs used in the window are polled."""
    sync_companies(conn, XOM, XOM_CIKS)
    edgar = xom_edgar()

    run(conn, edgar, date(2026, 1, 1), date(2026, 6, 30))

    assert "CIK0000034088.json" in edgar.requested
    assert "CIK0002115436.json" not in edgar.requested


def test_filing_outside_cik_range_excluded(conn: psycopg.Connection) -> None:
    """A filing under a CIK is kept only while that CIK is in use for the company."""
    sync_companies(conn, XOM, XOM_CIKS)
    conn.execute("update company_ciks set valid_to = '2026-04-30' where cik = '0000034088'")

    run(conn, xom_edgar(), *SEASON)

    old = [r for r in stored(conn) if r[3] == "0000034088"]
    assert old
    assert all(r[0] <= "2026-04-30" for r in old)
    assert "0000034088-26-000078" not in {r[2] for r in old}


def test_8k12b_reported_not_stored(conn: psycopg.Connection) -> None:
    sync_companies(conn, XOM, XOM_CIKS)
    company = conn.execute("select id from companies where ticker = 'XOM'").fetchone()
    assert company is not None

    result = run(conn, xom_edgar(), *SEASON)

    assert result.successor_notices == [
        SuccessorNotice(
            company_id=company[0],
            ticker="XOM",
            cik="0002115436",
            accession="0001193125-26-291990",
            filed=date(2026, 7, 1),
        )
    ]
    assert conn.execute(
        "select count(*) from filings where accession = '0001193125-26-291990'"
    ).fetchone() == (0,)


def test_mismatched_arrays_raise_naming_cik(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    body = synthetic_submissions(("DEF 14A", "2026-01-08", "0009999999-26-000001", ""))
    body["filings"]["recent"]["items"] = []
    edgar = FakeEdgar({"CIK0000320193.json": body})

    with pytest.raises(EdgarError, match="0000320193"):
        run(conn, edgar, *SEASON)


def test_bad_filing_date_raises_naming_cik(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    body = synthetic_submissions(("DEF 14A", "Jan 8 2026", "0009999999-26-000001", ""))
    edgar = FakeEdgar({"CIK0000320193.json": body})

    with pytest.raises(EdgarError, match="0000320193"):
        run(conn, edgar, *SEASON)


@pytest.mark.parametrize(
    ("body", "missing"),
    [
        ({"cik": "320193"}, "filings"),
        ({"filings": {"files": []}}, "filings.recent"),
        ({"filings": {"recent": {"form": []}}}, "filingDate"),
    ],
)
def test_malformed_submissions_raise_naming_cik(
    conn: psycopg.Connection, tmp_path: Path, body: dict[str, Any], missing: str
) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    edgar = FakeEdgar({"CIK0000320193.json": body})

    with pytest.raises(EdgarError, match=f"0000320193.*{missing}"):
        run(conn, edgar, *SEASON)


def test_reads_page_when_start_equals_oldest_recent_date(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    """EDGAR splits recent by count, so one day's filings can straddle recent and a page."""
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    body = synthetic_submissions(("DEFA14A", "2026-03-10", "0009999999-26-000002", ""))
    body["filings"]["files"] = [
        {"name": "page-001.json", "filingFrom": "2026-01-01", "filingTo": "2026-03-10"}
    ]
    page = synthetic_submissions(("DEF 14A", "2026-03-10", "0009999999-26-000001", ""))
    edgar = FakeEdgar({"CIK0000320193.json": body, "page-001.json": page["filings"]["recent"]})

    result = run(conn, edgar, date(2026, 3, 10), date(2026, 3, 31))

    assert result.new == 2
    assert "0009999999-26-000001" in {r[2] for r in stored(conn)}


def xom_linked_only_to_old_cik(tmp_path: Path) -> Path:
    path = tmp_path / "companies.csv"
    path.write_text(HEADER + "0000034088,XOM,Exxon Mobil Corp,sp100,2026-01-01,,true\n")
    return path


def test_cik_drift_reported(conn: psycopg.Connection, tmp_path: Path) -> None:
    """EDGAR maps XOM to a CIK the company doesn't have yet: a new filer to link."""
    sync_companies(conn, xom_linked_only_to_old_cik(tmp_path))
    company = conn.execute("select id from companies where ticker = 'XOM'").fetchone()
    assert company is not None

    result = run(conn, xom_edgar(), *SEASON)

    assert result.cik_drift == [
        CikDriftNotice(company_id=company[0], ticker="XOM", edgar_cik="0002115436")
    ]


def test_no_drift_when_cik_linked(conn: psycopg.Connection, tmp_path: Path) -> None:
    """Linked CIKs give no notice, matching BRK.B to EDGAR's BRK-B."""
    path = tmp_path / "companies.csv"
    path.write_text(
        HEADER
        + "0000320193,aapl,Apple Inc.,sp100,2026-01-01,,false\n"
        + "0001067983,BRK.B,Berkshire Hathaway Inc.,sp100,2026-01-01,,false\n"
    )
    sync_companies(conn, path)
    edgar = apple_edgar()
    edgar.files["CIK0001067983.json"] = synthetic_submissions()

    result = run(conn, edgar, *SEASON)

    assert result.cik_drift == []
    assert edgar.requested.count("company_tickers.json") == 1


def test_missing_ticker_reported(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    company = conn.execute("select id from companies where ticker = 'AAPL'").fetchone()
    assert company is not None
    edgar = apple_edgar()
    edgar.files["company_tickers.json"] = {
        "0": {"cik_str": 789019, "ticker": "MSFT", "title": "MICROSOFT CORP"}
    }

    result = run(conn, edgar, *SEASON)

    assert result.cik_drift == [
        CikDriftNotice(company_id=company[0], ticker="AAPL", edgar_cik=None)
    ]


def test_malformed_ticker_entry_raises(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    edgar = apple_edgar()
    edgar.files["company_tickers.json"] = {"0": {"ticker": "AAPL"}}

    with pytest.raises(EdgarError, match="malformed entry"):
        run(conn, edgar, *SEASON)


CliEnv = Callable[..., None]


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch, role_urls: dict[str, str]) -> CliEnv:
    """Point `obr` at the test database and replace `discover` with ``fake``."""

    def setup(fake: Callable[..., DiscoverResult]) -> None:
        monkeypatch.setenv("OBR_DATABASE_URL", role_urls["pipeline_rw"])
        monkeypatch.setenv("OBR_EDGAR_USER_AGENT", "Test Org test@example.org")
        monkeypatch.setattr("openboardroom.pipeline.discover.discover", fake)

    return setup


def test_cli_prints_counts_and_notices(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    seen: list[tuple[date, date]] = []

    def fake(
        conn: psycopg.Connection, client: EdgarClient, start: date, end: date, **_: object
    ) -> Any:
        seen.append((start, end))
        notice = SuccessorNotice(7, "XOM", "0002115436", "0001193125-26-291990", date(2026, 7, 1))
        drift = CikDriftNotice(7, "XOM", "0002115436")
        missing = CikDriftNotice(8, "GONE", None)
        return DiscoverResult(
            new=14, existing=2, successor_notices=[notice], cik_drift=[drift, missing]
        )

    cli_env(fake)

    code = main(["discover", "--since", "2026-01-01", "--until", "2026-12-31"])

    out = capsys.readouterr().out
    assert code == 0
    assert seen == [SEASON]
    assert "14 new, 2 existing" in out
    assert (
        "covered company XOM (CIK 0002115436) filed an 8-K12B on 2026-07-01 "
        "(0001193125-26-291990); check whether its filer CIK changed"
    ) in out
    assert (
        "XOM: EDGAR now maps this ticker to CIK 0002115436, which isn't linked; "
        "add it to data/company_ciks.csv after checking the 8-K12B"
    ) in out
    assert "GONE" in out


def test_discover_cli_reports_request_rate(
    cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:

    def fake(*_: object, **__: object) -> DiscoverResult:
        return DiscoverResult(new=0, existing=0)

    cli_env(fake)

    code = main(["discover", "--since", "2026-01-01", "--until", "2026-12-31"])

    assert code == 0
    err = capsys.readouterr().err
    assert re.search(r"^EDGAR: \d+ requests in \d+ s \([\d.]+ per second\)$", err, re.M)


def test_cli_exits_nonzero_on_edgar_error(
    cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake(*_: object, **__: object) -> DiscoverResult:
        raise EdgarError("EDGAR returned HTTP 503 for https://data.sec.gov/x")

    cli_env(fake)

    code = main(["discover", "--since", "2026-01-01", "--until", "2026-12-31"])

    assert code != 0
    assert "HTTP 503" in capsys.readouterr().err


BNY_AMENDMENT = "0001193125-26-161599"


def bny_only(tmp_path: Path) -> Path:
    path = tmp_path / "companies_bny.csv"
    path.write_text(
        HEADER + "0001390777,BNY,Bank of New York Mellon Corp,sp100,2026-01-01,,false\n"
    )
    return path


def test_amendment_tagged_507_is_collected_with_a_note(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    sync_companies(conn, bny_only(tmp_path))

    result = run(conn, FakeEdgar({"CIK0001390777.json": load("submissions_bny.json")}), *SEASON)

    assert ("2026-04-17", "8-K/A", BNY_AMENDMENT, "0001390777") in stored(conn)
    assert result.notes == {"results_in_amendment": 1}
    note = conn.execute(
        "select n.kind, n.evidence from data_quality_notes n join filings f on f.id = n.filing_id "
        "where f.accession = %s",
        (BNY_AMENDMENT,),
    ).fetchone()
    assert note is not None and note[0] == "results_in_amendment"
    assert "8-K/A" in note[1] and "5.02,5.07" in note[1]

    again = run(conn, FakeEdgar({"CIK0001390777.json": load("submissions_bny.json")}), *SEASON)
    assert again.notes == {}


def test_amendment_without_507_is_ignored(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, bny_only(tmp_path))
    submissions = load("submissions_bny.json")
    recent = submissions["filings"]["recent"]
    recent["items"][recent["accessionNumber"].index(BNY_AMENDMENT)] = "5.02"

    run(conn, FakeEdgar({"CIK0001390777.json": submissions}), *SEASON)

    assert BNY_AMENDMENT not in {r[2] for r in stored(conn)}


CRM_RESULTS = "0001108524-26-000131"


def crm_only(tmp_path: Path) -> Path:
    path = tmp_path / "companies_crm.csv"
    path.write_text(HEADER + '0001108524,CRM,"Salesforce, Inc.",sp100,2026-01-01,,false\n')
    return path


def test_add_filing_by_hand(conn: psycopg.Connection, tmp_path: Path) -> None:
    from openboardroom.pipeline.discover import AddResult, add_filing

    sync_companies(conn, crm_only(tmp_path))
    edgar = FakeEdgar({"CIK0001108524.json": load("submissions_crm.json")})

    with edgar.client() as client:
        first = add_filing(conn, client, CRM_RESULTS, "CRM")
        second = add_filing(conn, client, CRM_RESULTS, "CRM")

    assert first == AddResult("added", note=True)
    assert second == AddResult("already_stored", note=False)
    assert conn.execute(
        "select form, stage from filings where accession = %s", (CRM_RESULTS,)
    ).fetchone() == ("8-K", "discovered")
    evidence = conn.execute("select evidence from data_quality_notes").fetchone()
    assert evidence is not None
    assert evidence[0].startswith("added by hand") and "5.02,9.01" in evidence[0]


def test_add_filing_refuses(conn: psycopg.Connection, tmp_path: Path) -> None:
    from openboardroom.pipeline.discover import DiscoverError, add_filing

    sync_companies(conn, crm_only(tmp_path))
    edgar = FakeEdgar({"CIK0001108524.json": load("submissions_crm.json")})

    with edgar.client() as client:
        with pytest.raises(DiscoverError, match="isn't in CRM's EDGAR submissions"):
            add_filing(conn, client, "0000000000-26-000001", "CRM")
        with pytest.raises(DiscoverError, match="not an 8-K or 8-K/A"):
            add_filing(conn, client, "0001108524-26-000086", "CRM")  # a DEFA14A
        with pytest.raises(DiscoverError, match="isn't a covered company"):
            add_filing(conn, client, CRM_RESULTS, "NOPE")


def test_cli_filing_mode_and_note_lines(
    cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from openboardroom.pipeline.discover import AddResult

    def fake_discover(*_: object, **__: object) -> DiscoverResult:
        return DiscoverResult(new=1, existing=0, notes={"results_untagged": 1})

    def fake_add(conn: object, client: object, accession: str, ticker: str) -> AddResult:
        return AddResult("added", note=True)

    cli_env(fake_discover)
    monkeypatch.setattr("openboardroom.pipeline.discover.add_filing", fake_add)

    assert main(["discover", "--filing", CRM_RESULTS, "--company", "CRM"]) == 0
    assert f"discover: added {CRM_RESULTS} for CRM" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["discover", "--filing", CRM_RESULTS])
    with pytest.raises(SystemExit):
        main(["discover", "--since", "2026-01-01"])

    assert main(["discover", "--since", "2026-01-01", "--until", "2026-12-31"]) == 0
    assert "data-quality notes: 1 results_untagged" in capsys.readouterr().out


def test_add_a_tagged_amendment_by_hand(conn: psycopg.Connection, tmp_path: Path) -> None:
    from openboardroom.pipeline.discover import AddResult, add_filing

    sync_companies(conn, bny_only(tmp_path))
    edgar = FakeEdgar({"CIK0001390777.json": load("submissions_bny.json")})

    with edgar.client() as client:
        assert add_filing(conn, client, BNY_AMENDMENT, "BNY") == AddResult("added", note=False)

    assert [k for (k,) in conn.execute("select kind from data_quality_notes").fetchall()] == [
        "results_in_amendment"
    ]


def test_cli_reports_a_refused_filing(
    cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from openboardroom.pipeline.discover import DiscoverError

    def fake_add(*_: object) -> object:
        raise DiscoverError("NOPE isn't a covered company")

    def fake_discover(*_: object, **__: object) -> DiscoverResult:
        return DiscoverResult(new=0, existing=0)

    cli_env(fake_discover)
    monkeypatch.setattr("openboardroom.pipeline.discover.add_filing", fake_add)

    assert main(["discover", "--filing", CRM_RESULTS, "--company", "NOPE"]) == 1
    assert "discover: NOPE isn't a covered company" in capsys.readouterr().err


def test_discover_stores_the_item_tag(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    run(conn, apple_edgar(), *SEASON)
    tag = "select edgar_items from filings where accession = '0001140361-26-006577'"
    assert conn.execute(tag).fetchone() == ("5.07,9.01",)

    conn.execute("update filings set edgar_items = null where accession = '0001140361-26-006577'")
    conn.execute("update filings set edgar_items = 'kept' where form = 'DEF 14A'")
    run(conn, apple_edgar(), *SEASON)

    assert conn.execute(tag).fetchone() == ("5.07,9.01",)
    assert conn.execute("select edgar_items from filings where form = 'DEF 14A'").fetchone() == (
        "kept",
    )


# --- 10-Qs and 10-Ks for say-on-pay frequency meetings, and coverage (BR-45) --------

APPLE_PROXY = "0001308179-26-000008"


def _with_filings(rows: list[tuple[str, str, str]]) -> dict[str, Any]:
    """Apple's submissions with extra (form, filed, accession) rows in filings.recent."""
    submissions = load("submissions_aapl.json")
    recent = submissions["filings"]["recent"]
    for form, filed, accession in rows:
        for name, column in recent.items():
            if isinstance(column, list):
                cast(list[Any], column).append(
                    {"form": form, "filingDate": filed, "accessionNumber": accession,
                     "primaryDocument": f"{accession}.htm"}.get(name, "")
                )  # fmt: skip
    return submissions


def test_discover_collects_10q_10k_for_frequency_meetings_only(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    seed_filing(conn, APPLE_PROXY, stage="published", meeting_date=date(2026, 2, 24))
    extra = [
        ("10-Q", "2026-05-01", "0000320193-26-000301"),  # inside 150 days
        ("10-Q", "2026-07-31", "0000320193-26-000302"),  # after 2026-07-24
        ("10-K", "2026-10-31", "0000320193-26-000303"),
    ]

    run(conn, FakeEdgar({"CIK0000320193.json": _with_filings(extra)}), *SEASON)
    assert not [r for r in stored(conn) if r[1] in ("10-Q", "10-K")]

    conn.execute("update ballot_items set category = 'say_on_pay_frequency' where number = '2'")
    result = run(conn, FakeEdgar({"CIK0000320193.json": _with_filings(extra)}), *SEASON)

    assert [r for r in stored(conn) if r[1] in ("10-Q", "10-K")] == [
        ("2026-05-01", "10-Q", "0000320193-26-000301", "0000320193")
    ]
    assert result.new == 1


def _coverage(conn: psycopg.Connection) -> tuple[str, str]:
    row = conn.execute(
        "select polled_from::text, polled_through::text from discovery_coverage"
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def test_discover_records_coverage(conn: psycopg.Connection, tmp_path: Path) -> None:
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))

    def poll(start: date, end: date, today: date = date(2027, 1, 31)) -> tuple[str, str]:
        edgar = FakeEdgar({"CIK0000320193.json": load("submissions_aapl.json")})
        with edgar.client() as client:
            discover(conn, client, start, end, today=today)
        return _coverage(conn)

    # A run can't have searched past today.
    assert poll(date(2026, 1, 1), date(2026, 6, 30), today=date(2026, 5, 31)) == (
        "2026-01-01",
        "2026-05-31",
    )
    assert poll(date(2026, 1, 1), date(2026, 6, 30)) == ("2026-01-01", "2026-06-30")
    assert poll(date(2026, 3, 1), date(2026, 11, 30)) == ("2026-01-01", "2026-11-30")
    # An older, shorter run never moves coverage backwards.
    assert poll(date(2026, 1, 1), date(2026, 2, 1)) == ("2026-01-01", "2026-11-30")
    # A run after a gap can't vouch for the gap: coverage restarts at it.
    assert poll(date(2026, 12, 10), date(2026, 12, 31)) == ("2026-12-10", "2026-12-31")
    # An earlier run that doesn't touch it doesn't change it.
    assert poll(date(2026, 1, 1), date(2026, 3, 1)) == ("2026-12-10", "2026-12-31")


def test_10q_found_for_a_meeting_stored_after_the_season_run(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    # Final review: the season is discovered before its proxies are extracted.
    # A later short run must go back for the meeting's 10-Qs and only then
    # vouch for them.
    sync_companies(conn, apple_only(tmp_path, "2026-01-01,"))
    extra = [("10-Q", "2026-05-01", "0000320193-26-000301")]

    def poll(start: date, end: date) -> None:
        edgar = FakeEdgar({"CIK0000320193.json": _with_filings(extra)})
        with edgar.client() as client:
            discover(conn, client, start, end, today=date(2026, 11, 30))

    poll(*SEASON)
    seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=date(2026, 2, 24))
    conn.execute("update ballot_items set category = 'say_on_pay_frequency' where number = '2'")
    assert conn.execute("select frequency_searched_through from meetings").fetchall() == [(None,)]

    poll(date(2026, 11, 29), date(2026, 11, 30))

    assert ("2026-05-01", "10-Q", "0000320193-26-000301", "0000320193") in stored(conn)
    assert conn.execute("select frequency_searched_through::text from meetings").fetchall() == [
        ("2026-11-30",)
    ]
