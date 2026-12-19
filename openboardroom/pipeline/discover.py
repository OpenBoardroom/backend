"""Discover stage: find new proxy and vote-result filings on EDGAR (spec §6.1)."""

import argparse
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

import psycopg

from openboardroom.companies import (
    COVERED_INDEXES,
    CikRange,
    MembershipRange,
    SubParsers,
    covered_companies,
    ticker_key,
)
from openboardroom.config import Settings
from openboardroom.edgar import EdgarClient, EdgarError, request_summary
from openboardroom.pipeline.edgar_rows import Row, fill_item_tags, insert_filing, is_results_form
from openboardroom.pipeline.results_gaps import find_gaps, resolve_found
from openboardroom.quality.notes import record_note

PROXY_FORMS = ("DEF 14A", "DEFA14A")
# Item 5.07 of Form 8-K: Submission of Matters to a Vote of Security Holders.
RESULTS_ITEM = "5.07"
# Membership is judged at the meeting date (spec §4), which isn't known until
# extraction. A proxy precedes its meeting by under about six months and a 5.07
# 8-K follows it within days, so a filing is kept when a membership overlaps
# [filed - MEMBERSHIP_LOOKBACK, filed + 180 days]; extraction checks the exact
# meeting date.
MEMBERSHIP_LOOKAHEAD = timedelta(days=180)
# A 5.07 8-K is filed within four business days after the meeting, so a
# membership that ended up to 14 days before it still covers the meeting.
MEMBERSHIP_LOOKBACK = timedelta(days=14)
# Filed by a successor issuer; a person links its CIK to the company (spec §4).
SUCCESSOR_FORM = "8-K12B"
# A board's say-on-pay frequency decision may be reported in a 10-Q or 10-K
# (Form 8-K General Instruction B.3), so those are kept for 150 days after a
# meeting with a frequency vote (Item 5.07(d); BR-45), and for no other meeting.
PERIODIC_FORMS = ("10-Q", "10-K")
FREQUENCY_WINDOW = timedelta(days=150)
# The parallel arrays read from `filings.recent` and from each paged file.
FIELDS = ("form", "filingDate", "accessionNumber", "primaryDocument", "items")


@dataclass(frozen=True)
class SuccessorNotice:
    """An 8-K12B filed under a covered company's CIK, for a person to review.

    Attributes:
        company_id: The covered company.
        ticker: The company's ticker.
        cik: The CIK it was filed under.
        accession: Accession number.
        filed: EDGAR filing date.
    """

    company_id: int
    ticker: str
    cik: str
    accession: str
    filed: date


@dataclass(frozen=True)
class CikDriftNotice:
    """A covered company whose ticker EDGAR maps to a CIK the company doesn't have.

    A successor issuer files under a new CIK that discovery never polls until it
    is linked, so ticker drift is how a new filer is noticed (spec §4).

    Attributes:
        company_id: The covered company.
        ticker: The company's ticker.
        edgar_cik: The 10-digit CIK EDGAR maps the ticker to, or None when the
            ticker is missing from EDGAR's ticker file.
    """

    company_id: int
    ticker: str
    edgar_cik: str | None


@dataclass(frozen=True)
class DiscoverResult:
    """What a discover run found.

    Attributes:
        new: Filings inserted.
        existing: Filings found that were already stored.
        successor_notices: 8-K12B filings seen, which are reported, not stored.
        cik_drift: Covered companies whose ticker EDGAR maps to an unlinked CIK,
            or doesn't list.
        notes: New data-quality notes, counted by kind (see ``quality.notes``).
    """

    new: int
    existing: int
    successor_notices: list[SuccessorNotice] = field(default_factory=lambda: [])
    cik_drift: list[CikDriftNotice] = field(default_factory=lambda: [])
    notes: dict[str, int] = field(default_factory=lambda: {})


def _within(day: date, first: date, last: date | None) -> bool:
    return first <= day and (last is None or day <= last)


def _overlaps(cik_range: CikRange, start: date, end: date) -> bool:
    return cik_range.valid_from <= end and (
        cik_range.valid_to is None or cik_range.valid_to >= start
    )


def _could_cover_meeting(filed: date, membership: MembershipRange) -> bool:
    """Whether `membership` overlaps [filed - LOOKBACK, filed + LOOKAHEAD] inclusive."""
    return membership.start <= filed + MEMBERSHIP_LOOKAHEAD and (
        membership.end is None or membership.end >= filed - MEMBERSHIP_LOOKBACK
    )


def _parse_date(raw: object, cik: str, source: str) -> date:
    try:
        return date.fromisoformat(str(raw))
    except ValueError:
        raise EdgarError(f"CIK {cik} ({source}): unparseable date {raw!r}") from None


def _document_name(raw: object) -> str | None:
    """EDGAR's `primaryDocument`, or None if it is missing, empty, or blank.

    An empty name would make the document URL the filing's directory index,
    which fetch would then store as if it were the filing itself.
    """
    name = "" if raw is None else str(raw).strip()
    return name or None


def _rows(table: Mapping[str, Any], cik: str, source: str) -> list[Row]:
    """Zip EDGAR's parallel arrays into rows, refusing arrays that don't line up."""
    columns: dict[str, list[Any]] = {}
    for name in FIELDS:
        column = table.get(name)
        if not isinstance(column, list):
            raise EdgarError(f"CIK {cik} ({source}): missing array {name!r}")
        columns[name] = cast(list[Any], column)
    lengths = {name: len(column) for name, column in columns.items()}
    if len(set(lengths.values())) > 1:
        raise EdgarError(f"CIK {cik} ({source}): filing arrays differ in length {lengths}")
    return [
        Row(
            form=str(form),
            filed=_parse_date(filed, cik, source),
            accession=str(accession),
            primary_document=_document_name(primary_document),
            items=str(items or ""),
        )
        for form, filed, accession, primary_document, items in zip(
            *(columns[name] for name in FIELDS), strict=True
        )
    ]


def _object(value: object, cik: str, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EdgarError(f"CIK {cik}: submissions JSON has no {path!r} object")
    return cast(dict[str, Any], value)


def _submissions(client: EdgarClient, cik: str, start: date) -> list[Row]:
    """Read a CIK's recent filings, plus any older pages that reach back to `start`."""
    filings = _object(client.submissions(cik).get("filings"), cik, "filings")
    rows = _rows(_object(filings.get("recent"), cik, "filings.recent"), cik, "filings.recent")
    oldest = min((row.filed for row in rows), default=None)
    # Strictly after: EDGAR splits recent by count, so filings dated `oldest`
    # may continue on the first page.
    if oldest is not None and start > oldest:
        return rows
    for page in filings.get("files", []):
        info = _object(page, cik, "filings.files[]")
        name = str(info["name"])
        if _parse_date(info["filingTo"], cik, name) >= start:
            rows += _rows(client.submissions_page(name), cik, name)
    return rows


def _edgar_ciks_by_ticker(client: EdgarClient) -> dict[str, str]:
    """Map normalized tickers to 10-digit CIKs from EDGAR's company tickers file."""
    ciks: dict[str, str] = {}
    for entry in client.company_tickers().values():
        try:
            ciks[ticker_key(str(entry["ticker"]))] = f"{int(entry['cik_str']):010d}"
        except (KeyError, TypeError, ValueError):
            raise EdgarError(
                f"EDGAR company tickers file has a malformed entry: {entry!r}"
            ) from None
    return ciks


def _is_kept(row: Row) -> bool:
    if row.form in PROXY_FORMS:
        return True
    items = {item.strip() for item in row.items.split(",")}
    return is_results_form(row.form) and RESULTS_ITEM in items


@dataclass(frozen=True)
class _FrequencyMeeting:
    meeting_id: int
    meeting_date: date
    searched_through: date | None


def _frequency_meetings(conn: psycopg.Connection, company_id: int) -> list[_FrequencyMeeting]:
    """The company's stored meetings with a say-on-pay frequency vote."""
    rows = conn.execute(
        "select distinct m.id, m.meeting_date, m.frequency_searched_through from meetings m "
        "join filings f on f.id = m.proxy_filing_id "
        "join ballot_items bi on bi.meeting_id = m.id where f.company_id = %s "
        "and bi.category = 'say_on_pay_frequency' and bi.status <> 'withdrawn' "
        "and m.meeting_date is not null",
        (company_id,),
    ).fetchall()
    return [_FrequencyMeeting(*row) for row in rows]


def _fetch_from(start: date, meetings: list[_FrequencyMeeting]) -> date:
    """How far back to read submissions: to the earliest meeting whose 10-Q search is unfinished."""
    unfinished = [
        m.meeting_date
        for m in meetings
        if m.searched_through is None or m.searched_through < m.meeting_date + FREQUENCY_WINDOW
    ]
    return min([start, *unfinished])


def _after_frequency_vote(row: Row, meetings: list[_FrequencyMeeting]) -> bool:
    return row.form in PERIODIC_FORMS and any(
        m.meeting_date <= row.filed <= m.meeting_date + FREQUENCY_WINDOW for m in meetings
    )


def _record_coverage(conn: psycopg.Connection, company_id: int, start: date, end: date) -> None:
    """Merge ``start``..``end`` into the span discovery has searched for the company.

    Overlapping or adjacent spans join. A span that doesn't touch the stored one
    replaces it only if it reaches later, so coverage never vouches for a gap.
    """
    conn.execute(
        """
        insert into discovery_coverage as dc (company_id, polled_from, polled_through)
        values (%(company)s, %(start)s, %(end)s)
        on conflict (company_id) do update set
            polled_from = case
                when excluded.polled_from <= dc.polled_through + 1
                     and excluded.polled_through + 1 >= dc.polled_from
                    then least(dc.polled_from, excluded.polled_from)
                when excluded.polled_through > dc.polled_through then excluded.polled_from
                else dc.polled_from end,
            polled_through = case
                when excluded.polled_from <= dc.polled_through + 1
                     and excluded.polled_through + 1 >= dc.polled_from
                    then greatest(dc.polled_through, excluded.polled_through)
                when excluded.polled_through > dc.polled_through then excluded.polled_through
                else dc.polled_through end
        """,
        {"company": company_id, "start": start, "end": end},
    )


def discover(
    conn: psycopg.Connection,
    client: EdgarClient,
    start: date,
    end: date,
    *,
    today: date | None = None,
    cache_dir: Path | None = None,
) -> DiscoverResult:
    """Record new filings of the companies covered during `start`..`end`.

    Covered means a member of any index in `COVERED_INDEXES`.

    Every CIK range of each covered company is polled. A DEF 14A, DEFA14A, or
    8-K or 8-K/A listing item 5.07 is kept only if its filing date is inside the window
    and inside the range of the CIK it was filed under, and one of the
    company's memberships (not just their merged span) overlaps
    [filed - `MEMBERSHIP_LOOKBACK`, filed + `MEMBERSHIP_LOOKAHEAD`]. Companies
    and memberships are selected over the window widened the same way. Kept filings are inserted
    at stage `discovered` under that CIK; ones already stored are counted.
    8-K12B filings dated inside the window are returned as successor notices
    and never stored. EDGAR's ticker file is read once: a covered company
    whose ticker maps to a CIK it doesn't have, or is missing, is returned as
    a CIK drift notice. A results 8-K/A gets a ``results_in_amendment``
    data-quality note. Then, per company, results the item tag leaves out
    are looked for (``results_gaps.find_gaps``). A 10-Q or 10-K is kept when it
    was filed within 150 days after one of the company's stored meetings with a
    say-on-pay frequency vote. Each company polled has `start`..`end` (no later
    than today) merged into its ``discovery_coverage``. The caller commits.

    Args:
        conn: Connection with write access.
        client: EDGAR client.
        start: First day of the window.
        end: Last day of the window.
        today: The day of the run, for gap detection; today when None.
        cache_dir: Root of the filing cache, where gap detection caches the
            documents it reads; none when None.

    Returns:
        Counts of new and already-stored filings, and any successor and CIK
        drift notices.

    Raises:
        EdgarError: If EDGAR fails or returns submissions that can't be read.
    """
    new = existing = 0
    notes: dict[str, int] = {}
    notices: list[SuccessorNotice] = []
    drift: list[CikDriftNotice] = []
    edgar_ciks = _edgar_ciks_by_ticker(client)
    run_day = today or datetime.now(UTC).date()
    # Widened so every membership that could match a filing dated in the window
    # is listed, even one starting after `end` or ending before `start`.
    covered = covered_companies(
        conn, COVERED_INDEXES, start - MEMBERSHIP_LOOKBACK, end + MEMBERSHIP_LOOKAHEAD
    )
    for company in covered:
        edgar_cik = edgar_ciks.get(ticker_key(company.ticker))
        linked = {
            row[0]
            for row in conn.execute(
                "select cik from company_ciks where company_id = %s", (company.company_id,)
            ).fetchall()
        }
        if edgar_cik not in linked:
            drift.append(CikDriftNotice(company.company_id, company.ticker, edgar_cik))
        # covered_companies listed the CIKs in use over the widened dates; a
        # filing must be inside the real window, so poll only those used in it.
        read: list[tuple[CikRange, Row]] = []
        frequency_meetings = _frequency_meetings(conn, company.company_id)
        polled = [c for c in company.ciks if _overlaps(c, start, end)]
        fetch_from = _fetch_from(start, frequency_meetings)
        for cik_range in polled:
            submissions = _submissions(client, cik_range.cik, fetch_from)
            read += [(cik_range, row) for row in submissions]
            fill_item_tags(conn, submissions)
            for row in submissions:
                # A frequency meeting's 10-Qs and 10-Ks are kept whatever the
                # window, so a meeting stored after the season was discovered
                # still gets them on the next run (final review).
                periodic = (
                    _after_frequency_vote(row, frequency_meetings)
                    and row.filed <= run_day
                    and _within(row.filed, cik_range.valid_from, cik_range.valid_to)
                )
                if periodic:
                    if insert_filing(conn, company.company_id, cik_range.cik, row) is None:
                        existing += 1
                    else:
                        new += 1
                    continue
                if not _within(row.filed, start, end):
                    continue
                if row.form == SUCCESSOR_FORM:
                    # Only the window applies: a notice exists to fix CIK ranges
                    # and memberships, so it must not be hidden by them.
                    notices.append(
                        SuccessorNotice(
                            company.company_id,
                            company.ticker,
                            cik_range.cik,
                            row.accession,
                            row.filed,
                        )
                    )
                    continue
                kept = _is_kept(row) and any(
                    _could_cover_meeting(row.filed, m) for m in company.memberships
                )
                if not (kept and _within(row.filed, cik_range.valid_from, cik_range.valid_to)):
                    continue
                filing_id = insert_filing(conn, company.company_id, cik_range.cik, row)
                if filing_id is None:
                    existing += 1
                    continue
                new += 1
                if row.form == "8-K/A" and record_note(
                    conn, "results_in_amendment", company.company_id,
                    f"form 8-K/A; EDGAR item tag {row.items}", filing_id=filing_id,
                ):  # fmt: skip
                    notes["results_in_amendment"] = notes.get("results_in_amendment", 0) + 1
        gaps = find_gaps(
            conn, client, company, read, since=start, until=end,
            today=run_day, cache_dir=cache_dir,
        )  # fmt: skip
        if polled and start <= min(end, run_day):
            _record_coverage(conn, company.company_id, start, min(end, run_day))
        if polled:
            for meeting in frequency_meetings:
                conn.execute(
                    "update meetings set frequency_searched_through = "
                    "greatest(frequency_searched_through, %s) where id = %s",
                    (run_day, meeting.meeting_id),
                )
        new += len(gaps.collected)
        for kind, count in gaps.notes.items():
            notes[kind] = notes.get(kind, 0) + count
    return DiscoverResult(
        new=new, existing=existing, successor_notices=notices, cik_drift=drift, notes=notes
    )


class DiscoverError(ValueError):
    """Raised when a filing can't be added by hand."""


@dataclass(frozen=True)
class AddResult:
    """What adding a filing by hand did.

    Attributes:
        status: ``added``, or ``already_stored`` when discovery already has it.
        note: Whether a ``results_untagged`` note was recorded (5.07 isn't tagged).
    """

    status: Literal["added", "already_stored"]
    note: bool


def add_filing(
    conn: psycopg.Connection, client: EdgarClient, accession: str, ticker: str
) -> AddResult:
    """Add one results filing by accession, however EDGAR tags it (BR-34's fallback).

    For a 5.07 that neither the item tag nor gap detection finds. The caller commits.

    Args:
        conn: Connection with write access.
        client: EDGAR client.
        accession: The filing's accession number.
        ticker: The covered company that filed it.

    Returns:
        Whether it was added, and whether an untagged-results note was recorded.

    Raises:
        DiscoverError: When the company isn't covered, the accession isn't in its
            EDGAR submissions, or the filing isn't an 8-K or 8-K/A.
        EdgarError: When EDGAR fails.
    """
    company = conn.execute(
        "select id from companies where upper(ticker) = upper(%s)", (ticker,)
    ).fetchone()
    if company is None:
        raise DiscoverError(f"{ticker} isn't a covered company")
    ciks = conn.execute(
        "select cik from company_ciks where company_id = %s order by valid_from", (company[0],)
    ).fetchall()
    # date.min reads every page: a manual add may name an old filing.
    found = next(
        ((cik, row) for (cik,) in ciks for row in _submissions(client, cik, date.min)
         if row.accession == accession),
        None,
    )  # fmt: skip
    if found is None:
        raise DiscoverError(f"{accession} isn't in {ticker}'s EDGAR submissions")
    cik, row = found
    if not is_results_form(row.form):
        raise DiscoverError(f"{accession} is a {row.form}, not an 8-K or 8-K/A")
    filing_id = insert_filing(conn, company[0], cik, row)
    if filing_id is None:
        return AddResult("already_stored", note=False)
    tag = row.items or "(none)"
    note = RESULTS_ITEM not in {item.strip() for item in row.items.split(",")}
    if note:
        record_note(conn, "results_untagged", company[0],
                    f"added by hand; EDGAR item tag {tag}", filing_id=filing_id)  # fmt: skip
    if row.form == "8-K/A":
        record_note(conn, "results_in_amendment", company[0],
                    f"form 8-K/A; EDGAR item tag {tag}", filing_id=filing_id)  # fmt: skip
    resolve_found(conn, company[0])
    return AddResult("added", note=note)


def _run(args: argparse.Namespace) -> int:
    filing: str | None = args.filing
    company: str | None = args.company
    since: date | None = args.since
    until: date | None = args.until
    if filing is not None:
        if company is None:
            args.parser.error("--filing needs --company TICKER")
    elif since is None or until is None:
        args.parser.error("--since and --until are required (or --filing with --company)")
    settings = Settings.from_env()
    started = time.monotonic()
    try:
        with EdgarClient(settings) as client, psycopg.connect(settings.database_url) as conn:
            try:
                if filing is not None and company is not None:
                    added = add_filing(conn, client, filing, company)
                    print(
                        f"discover: added {filing} for {company}"
                        if added.status == "added"
                        else f"discover: {filing} is already stored"
                    )
                    return 0
                assert since is not None and until is not None  # checked above
                result = discover(conn, client, since, until, cache_dir=settings.cache_dir)
            finally:
                # Reported on failure too: a run that stops early still used the budget.
                elapsed = time.monotonic() - started
                print(request_summary(client.requests_made, elapsed), file=sys.stderr)
    except EdgarError as exc:
        print(f"discover failed: {exc}", file=sys.stderr)
        return 1
    except DiscoverError as exc:
        print(f"discover: {exc}", file=sys.stderr)
        return 1
    print(f"discover: {result.new} new, {result.existing} existing")
    if result.notes:
        found = ", ".join(f"{count} {kind}" for kind, count in sorted(result.notes.items()))
        print(f"data-quality notes: {found}")
    for notice in result.successor_notices:
        print(
            f"covered company {notice.ticker} (CIK {notice.cik}) filed an 8-K12B on "
            f"{notice.filed} ({notice.accession}); check whether its filer CIK changed"
        )
    for drift in result.cik_drift:
        if drift.edgar_cik is None:
            print(f"{drift.ticker}: EDGAR's ticker file doesn't list this ticker; check it")
        else:
            print(
                f"{drift.ticker}: EDGAR now maps this ticker to CIK {drift.edgar_cik}, which "
                "isn't linked; add it to data/company_ciks.csv after checking the 8-K12B"
            )
    return 0


def register(subparsers: SubParsers) -> None:
    """Add the `discover` command to the `obr` parser.

    Args:
        subparsers: The object returned by the top-level `add_subparsers`.
    """
    parser = subparsers.add_parser("discover", help="Find new filings on EDGAR.")
    parser.add_argument("--since", type=date.fromisoformat, help="First day (YYYY-MM-DD).")
    parser.add_argument("--until", type=date.fromisoformat, help="Last day (YYYY-MM-DD).")
    parser.add_argument(
        "--filing",
        metavar="ACCESSION",
        help="add one 8-K or 8-K/A by accession, however EDGAR tags it (needs --company)",
    )
    parser.add_argument("--company", metavar="TICKER", help="the company that filed --filing")
    parser.set_defaults(func=_run, parser=parser)
