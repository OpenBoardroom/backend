"""Tests for importing index members from an iShares holdings file."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from openboardroom import holdings as holdings_module
from openboardroom.cli import main
from openboardroom.holdings import Holding, membership_rows, read_holdings

FIXTURE = Path(__file__).parent / "fixtures" / "holdings_small.csv"
START = date(2027, 1, 1)
ALPHABET = "0001652044"
APPLE = "0000320193"
BERKSHIRE = "0001067983"
EDGAR = {
    "AAPL": (APPLE, "Apple Inc."),
    "GOOGL": (ALPHABET, "Alphabet Inc."),
    "GOOG": (ALPHABET, "Alphabet Inc."),
    "BRK-B": (BERKSHIRE, "Berkshire Hathaway Inc"),
}


def holding(ticker: str, weight: str, asset_class: str = "Equity") -> Holding:
    return Holding(ticker, ticker, asset_class, Decimal(weight))


def test_read_holdings_skips_preamble() -> None:
    """The preamble and footer are skipped; every row between is read."""
    rows = read_holdings(FIXTURE)
    assert [(h.ticker, h.asset_class) for h in rows] == [
        ("AAPL", "Equity"),
        ("GOOGL", "Equity"),
        ("GOOG", "Equity"),
        ("BRKB", "Equity"),
        ("XTSLA", "Money Market"),
        ("ESZ6", "Futures"),
        ("USD", "Cash"),
    ]
    assert rows[0].weight == Decimal("11.28")


def test_membership_rows_folds_share_classes() -> None:
    """Two share classes of one CIK make one row, keeping the existing ticker."""
    rows, unmapped = membership_rows(
        [holding("GOOGL", "3.5"), holding("GOOG", "2.8")],
        EDGAR,
        {ALPHABET: "GOOGL"},
        "sp500",
        START,
        {},
    )
    assert unmapped == []
    assert [(r.cik, r.ticker) for r in rows] == [(ALPHABET, "GOOGL")]


def test_membership_rows_prefers_heavier_class_when_new() -> None:
    """Without an existing ticker, the heavier share class names the company."""
    rows, _ = membership_rows(
        [holding("GOOGL", "2.8"), holding("GOOG", "3.5")], EDGAR, {}, "sp500", START, {}
    )
    assert [r.ticker for r in rows] == ["GOOG"]


def test_membership_rows_drops_non_equity() -> None:
    """Cash, futures and money-market lines are neither rows nor unmapped."""
    rows, unmapped = membership_rows(
        read_holdings(FIXTURE), EDGAR, {}, "sp500", START, {"BRKB": "BRK-B"}
    )
    assert [r.ticker for r in rows] == ["AAPL", "BRK-B", "GOOGL"]
    assert unmapped == []


def test_membership_rows_new_company_takes_alias_target_ticker() -> None:
    """A new company named by an aliased line takes EDGAR's ticker, so discover can match it."""
    brown_forman = "0000014693"
    edgar = {"BF-B": (brown_forman, "BROWN FORMAN CORP")}
    rows, _ = membership_rows(
        [holding("BF B", "0.02")], edgar, {}, "sp500", START, {"BF B": "BF-B"}
    )
    assert [(r.cik, r.ticker) for r in rows] == [(brown_forman, "BF-B")]


def test_membership_rows_reports_unmapped() -> None:
    """A ticker EDGAR lacks is reported until an alias maps it."""
    holdings = [holding("BRKB", "2.4")]
    rows, unmapped = membership_rows(holdings, EDGAR, {}, "sp500", START, {})
    assert (rows, unmapped) == ([], ["BRKB"])
    rows, unmapped = membership_rows(holdings, EDGAR, {}, "sp500", START, {"BRKB": "BRK-B"})
    assert unmapped == []
    assert [r.cik for r in rows] == [BERKSHIRE]


def test_membership_rows_values() -> None:
    """Rows are open-ended, approximate memberships of the given index."""
    (row,), _ = membership_rows([holding("AAPL", "11")], EDGAR, {}, "sp500", START, {})
    assert row.index == "sp500"
    assert row.start_date == date(2027, 1, 1)
    assert row.end_date is None
    assert row.dates_approximate is True
    assert row.name == "Apple Inc."


class FakeEdgar:
    """Stands in for EdgarClient, serving a fixed ticker file."""

    def __init__(self, _settings: object) -> None:
        """Accept the settings the real client takes."""

    def __enter__(self) -> "FakeEdgar":
        """Enter the context like the real client."""
        return self

    def __exit__(self, *_: object) -> None:
        """Leave the context like the real client."""

    def company_tickers(self) -> dict[str, Any]:
        """Return EDGAR's ticker file without BRK-B, so BRKB can't be mapped."""
        return {
            str(i): {"cik_str": int(cik), "ticker": ticker, "title": title}
            for i, (ticker, (cik, title)) in enumerate(EDGAR.items())
            if ticker != "BRK-B"  # leaves BRKB unmapped
        }


def test_holdings_cli_fails_on_unmapped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Unmapped tickers go to stderr and nothing reaches stdout."""
    monkeypatch.setenv("OBR_DATABASE_URL", "postgres://unused")
    monkeypatch.setenv("OBR_EDGAR_USER_AGENT", "Test Org test@example.org")
    monkeypatch.setattr(holdings_module, "EdgarClient", FakeEdgar)
    code = main(
        ["companies", "holdings", str(FIXTURE), "--index", "sp500", "--start", "2027-01-01"]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "BRKB" in captured.err.splitlines()
    assert captured.out == ""


@pytest.mark.parametrize(
    "row",
    ['"AAPL","APPLE","Tech","Equity","1","abc"', '"AAPL","APPLE","Tech"'],
    ids=["bad weight", "short row"],
)
def test_read_holdings_rejects_malformed_rows(tmp_path: Path, row: str) -> None:
    """A bad weight or a short row is a ValueError naming the file and ticker."""
    path = tmp_path / "holdings.csv"
    path.write_text(f"Ticker,Name,Sector,Asset Class,Market Value,Weight (%)\n{row}\n")
    with pytest.raises(ValueError, match="holdings.csv"):
        read_holdings(path)


def test_read_holdings_accepts_market_weight_column_and_dash_for_futures(tmp_path: Path) -> None:
    """IVV's file names the weight column `Market Weight`."""
    path = tmp_path / "holdings.csv"
    path.write_text(
        "Ticker,Name,Type,Asset Class,Market Weight\n"
        '"AAPL","APPLE","EQUITY","Equity","7.70"\n'
        '"ESH7","S&P500 EMINI","INDEX","Futures","-"\n'
    )
    assert read_holdings(path) == [
        Holding(ticker="AAPL", name="APPLE", asset_class="Equity", weight=Decimal("7.70")),
        Holding(ticker="ESH7", name="S&P500 EMINI", asset_class="Futures", weight=Decimal(0)),
    ]
