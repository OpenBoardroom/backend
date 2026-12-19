"""Import index members from an iShares holdings file (the `companies holdings` command)."""

import argparse
import csv
import sys
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openboardroom.companies import (
    CSV_COLUMNS,
    DEFAULT_CSV,
    CompanyRow,
    read_companies_csv,
    ticker_key,
)
from openboardroom.config import ConfigError, Settings
from openboardroom.edgar import EdgarClient, EdgarError

EQUITY = "Equity"
WEIGHT_COLUMNS = ("Weight (%)", "Market Weight")


@dataclass(frozen=True)
class Holding:
    """One line of a holdings file.

    Attributes:
        ticker: Ticker as the file writes it.
        name: Holding name as the file writes it.
        asset_class: The file's Asset Class (`Equity`, `Cash`, `Futures`, ...).
        weight: Percentage of the fund.
    """

    ticker: str
    name: str
    asset_class: str
    weight: Decimal


def read_holdings(path: Path) -> list[Holding]:
    """Read the holdings from an iShares holdings CSV.

    Skips the preamble up to the row starting `Ticker,` and stops at the first
    blank line, where the footer begins.

    Args:
        path: The downloaded holdings file.

    Returns:
        Every holding row, in file order.

    Raises:
        ValueError: If there is no `Ticker` header row, a required column is
            missing, or a row is short or has a weight that isn't a number.
    """
    with path.open(newline="", encoding="utf-8-sig") as f:
        lines = f.read().splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("Ticker,")), None)
    if start is None:
        raise ValueError(f"{path}: no row starting 'Ticker,'")
    body: list[str] = []
    for line in lines[start:]:
        if not line.strip():
            break
        body.append(line)
    reader = csv.DictReader(body)
    required = ("Ticker", "Name", "Asset Class")
    fields = reader.fieldnames or []
    # OEF's file calls the weight "Weight (%)"; IVV's calls it "Market Weight".
    weight_column = next((c for c in WEIGHT_COLUMNS if c in fields), None)
    if weight_column is None or any(c not in fields for c in required):
        raise ValueError(
            f"{path}: expected columns {[*required, ' or '.join(WEIGHT_COLUMNS)]}, got {fields}"
        )
    holdings: list[Holding] = []
    for r in reader:
        try:
            # A short row leaves the missing columns None, so .strip() raises.
            asset_class = r["Asset Class"].strip()
            raw_weight = r[weight_column].replace(",", "").strip()
            # IVV writes "-" for the weight of futures and of equity lines under 0.005%.
            weight = Decimal(0) if raw_weight == "-" else Decimal(raw_weight)
            holdings.append(
                Holding(
                    ticker=r["Ticker"].strip(),
                    name=r["Name"].strip(),
                    asset_class=asset_class,
                    weight=weight,
                )
            )
        except (AttributeError, InvalidOperation):
            raise ValueError(
                f"{path}: line {reader.line_num} is malformed (short row or bad weight): "
                f"{r.get('Ticker')!r}"
            ) from None
    return holdings


def _edgar_ticker(group: list[Holding], aliases: dict[str, str]) -> str:
    """The heaviest class's ticker, as EDGAR writes it (`BF B` aliased to `BF-B`)."""
    heaviest = max(group, key=lambda h: h.weight).ticker
    return aliases.get(heaviest, heaviest)


def membership_rows(
    holdings: list[Holding],
    edgar: dict[str, tuple[str, str]],
    existing_tickers: dict[str, str],
    index: str,
    start: date,
    aliases: dict[str, str],
) -> tuple[list[CompanyRow], list[str]]:
    """Turn holdings into one membership row per company.

    Only Equity lines count; cash, futures and money-market lines are dropped.
    Share classes of one company fold into one row by CIK.

    Args:
        holdings: Lines from `read_holdings`.
        edgar: Normalized ticker (see `ticker_key`) to `(cik, title)`.
        existing_tickers: CIK to the ticker `data/companies.csv` already uses.
        index: Index the holdings belong to (`sp500`).
        start: First day of membership for every row.
        aliases: Holdings ticker to the EDGAR ticker, for tickers the two write
            differently (`BRKB` to `BRK-B`). A new company named by an aliased
            line takes the EDGAR ticker, which discover matches.

    Returns:
        The rows sorted by ticker, and the sorted Equity tickers EDGAR
        couldn't map to a CIK.
    """
    # Per CIK: the company's title and its holdings, so the heaviest can name it.
    by_cik: dict[str, tuple[str, list[Holding]]] = {}
    unmapped: set[str] = set()
    for h in holdings:
        if h.asset_class != EQUITY:
            continue
        found = edgar.get(ticker_key(aliases.get(h.ticker, h.ticker)))
        if found is None:
            unmapped.add(h.ticker)
            continue
        cik, title = found
        by_cik.setdefault(cik, (title, []))[1].append(h)
    rows = [
        CompanyRow(
            cik=cik,
            ticker=existing_tickers.get(cik) or _edgar_ticker(group, aliases),
            name=title,
            index=index,
            start_date=start,
            end_date=None,
            dates_approximate=True,
        )
        for cik, (title, group) in by_cik.items()
    ]
    return sorted(rows, key=lambda r: r.ticker), sorted(unmapped)


def _edgar_by_ticker(client: EdgarClient) -> dict[str, tuple[str, str]]:
    """Map normalized tickers to `(10-digit CIK, title)` from EDGAR's ticker file."""
    mapping: dict[str, tuple[str, str]] = {}
    for entry in client.company_tickers().values():
        try:
            mapping[ticker_key(str(entry["ticker"]))] = (
                f"{int(entry['cik_str']):010d}",
                str(entry["title"]),
            )
        except (KeyError, TypeError, ValueError):
            raise EdgarError(
                f"EDGAR company tickers file has a malformed entry: {entry!r}"
            ) from None
    return mapping


def _parse_alias(raw: str) -> tuple[str, str]:
    holding_ticker, sep, edgar_ticker = raw.partition("=")
    if not sep or not holding_ticker.strip() or not edgar_ticker.strip():
        raise argparse.ArgumentTypeError(f"expected HOLDING=EDGAR, got {raw!r}")
    return holding_ticker.strip(), edgar_ticker.strip()


def _run_holdings(args: argparse.Namespace) -> int:
    try:
        settings = Settings.from_env()
        holdings = read_holdings(args.path)
        existing = (
            {r.cik: r.ticker for r in read_companies_csv(args.csv)} if args.csv.exists() else {}
        )
        with EdgarClient(settings) as client:
            edgar = _edgar_by_ticker(client)
    except (ConfigError, ValueError, OSError, EdgarError) as exc:
        print(f"companies holdings failed: {exc}", file=sys.stderr)
        return 1
    rows, unmapped = membership_rows(
        holdings, edgar, existing, args.index, args.start, dict(args.alias)
    )
    if unmapped:
        # Nothing on stdout: the output is meant to be appended to the CSV as is.
        print("\n".join(unmapped), file=sys.stderr)
        return 1
    writer = csv.writer(sys.stdout, lineterminator="\n")
    for r in rows:
        values = {
            "cik": r.cik,
            "ticker": r.ticker,
            "name": r.name,
            "index": r.index,
            "start_date": r.start_date.isoformat(),
            "end_date": r.end_date.isoformat() if r.end_date else "",
            "dates_approximate": "true" if r.dates_approximate else "false",
        }
        writer.writerow([values[c] for c in CSV_COLUMNS])
    return 0


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the `companies holdings` arguments to `parser` and set its handler.

    Args:
        parser: The `holdings` subcommand parser.
    """
    parser.add_argument("path", type=Path, help="iShares holdings CSV")
    parser.add_argument("--index", required=True, help="index the holdings belong to (sp500)")
    parser.add_argument(
        "--start", required=True, type=date.fromisoformat, help="first day of membership"
    )
    parser.add_argument(
        "--alias",
        action="append",
        default=[],
        type=_parse_alias,
        metavar="HOLDING=EDGAR",
        help="map a holdings ticker to its EDGAR ticker (repeatable)",
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=DEFAULT_CSV,
        help=f"companies CSV whose tickers to keep (default: {DEFAULT_CSV})",
    )
    parser.set_defaults(func=_run_holdings)
