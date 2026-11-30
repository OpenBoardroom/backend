"""The `obr quality` commands: check, review, show, report (BR-35)."""

import argparse
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TextIO

import psycopg

from openboardroom.companies import SubParsers
from openboardroom.config import (
    ConfigError,
    cache_dir_from_env,
    database_url_from_env,
    review_settings_from_env,
)
from openboardroom.quality.findings import FindingError, close_dispute, open_dispute, status
from openboardroom.quality.report import render, tally
from openboardroom.quality.run import run_checks
from openboardroom.quality.store import (
    QualityError,
    decide,
    decide_meeting,
    pending,
    pending_for_meeting,
    review_state,
)

CHOICES = "[c]onfirm  [d]ismiss  [m] this check for the whole meeting  [s]kip  [q]uit > "


def _reason(ask: Callable[[str], str], out: TextIO) -> str | None:
    reason = ask("reason > ").strip()
    if not reason:
        print("a reason is required", file=out)
        return None
    return reason


def review_session(
    conn: psycopg.Connection,
    reviewer: str,
    ask: Callable[[str], str],
    out: TextIO,
    *,
    season: int | None = None,
    only: str | None = None,
) -> int:
    """Walk the results waiting for review, oldest first.

    Args:
        conn: Connection with write access (autocommit outside tests).
        reviewer: Who decides.
        ask: Reads one answer for a prompt.
        out: Where to print.
        season: Only this season, when given.
        only: Only this check, when given.

    Returns:
        How many results were decided.
    """
    decided = 0
    for item in pending(conn, season):
        if only is not None and item.check_id != only:
            continue
        if review_state(conn, item.id) != "pending":
            continue  # decided for its whole meeting earlier in this session
        print(f"\n{item.ticker} · {item.check_id} ({item.tier}) · {item.subject_label}", file=out)
        print(f"  {item.outcome}: {item.evidence}", file=out)
        if item.source_url:
            print(f"  {item.source_url}", file=out)
        while True:
            choice = ask(CHOICES).strip().lower()
            if choice == "q":
                return decided
            if choice == "s":
                break
            if choice in ("c", "d"):
                reason = _reason(ask, out)
                if reason is None:
                    continue
                decision = "confirmed" if choice == "c" else "dismissed"
                decide(conn, item.id, decision, reviewer, reason)
                decided += 1
                break
            if choice == "m" and item.meeting_id is not None:
                batch = pending_for_meeting(conn, item.meeting_id, item.check_id, item.outcome)
                print(f"  {len(batch)} {item.outcome} results of {item.check_id} at this meeting:",
                      file=out)  # fmt: skip
                for other in batch:
                    print(f"    {other.subject_label}: {other.evidence}", file=out)
                if ask("decide all of these? [y/n] > ").strip().lower() != "y":
                    continue
                which = ask("confirm or dismiss them? [c/d] > ").strip().lower()
                if which not in ("c", "d"):
                    continue
                reason = _reason(ask, out)
                if reason is None:
                    continue
                decision = "confirmed" if which == "c" else "dismissed"
                decided += decide_meeting(conn, item.meeting_id, item.check_id, item.outcome,
                                          decision, reviewer, reason)  # fmt: skip
                break
    return decided


def _today() -> datetime:
    return datetime.now(UTC)


def _check(args: argparse.Namespace) -> int:
    cache = cache_dir_from_env()
    with psycopg.connect(database_url_from_env(), autocommit=True) as conn:
        result = run_checks(conn, args.season, _today().date(), cache / "text", cache / "raw")
    o = result.by_outcome
    print(
        f"quality check: {result.new} new, {result.unchanged} unchanged, {result.changed} changed; "
        f"meets {o.get('meets', 0)}, misses {o.get('misses', 0)}, "
        f"not_applicable {o.get('not_applicable', 0)}, unclear {o.get('unclear', 0)}"
    )
    return 0


def _review(args: argparse.Namespace) -> int:
    settings = review_settings_from_env()
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        decided = review_session(conn, settings.reviewer, input, sys.stdout,
                                 season=args.season, only=args.check)  # fmt: skip
    print(f"\n{decided} decisions recorded")
    return 0


def _show(args: argparse.Namespace) -> int:
    with psycopg.connect(database_url_from_env()) as conn:
        rows = conn.execute(
            """
            select dc.id, dc.check_id, dc.tier, dc.outcome, dc.evidence,
                   (select f.id from disclosure_findings f where f.check_id = dc.check_id
                      and f.meeting_id is not distinct from dc.meeting_id
                      and f.ballot_item_id is not distinct from dc.ballot_item_id
                      and f.filing_id is not distinct from dc.filing_id)
            from disclosure_checks dc join companies c on c.id = dc.company_id
            where upper(c.ticker) = upper(%s) and dc.season = %s and dc.superseded_at is null
            order by dc.tier desc, dc.check_id, dc.id
            """,
            (args.ticker, args.season),
        ).fetchall()
        if not rows:
            print(f"quality: no results for {args.ticker} in {args.season}", file=sys.stderr)
            return 1
        for row_id, check_id, tier, outcome, evidence, finding in rows:
            state = review_state(conn, row_id)
            public = f"finding {finding} ({status(conn, finding)})" if finding else ""
            print(f"{tier:8} {check_id:28} {outcome:14} {state:10} {evidence} {public}".rstrip())
    return 0


def _report(args: argparse.Namespace) -> int:
    with psycopg.connect(database_url_from_env()) as conn:
        render(tally(conn, args.season, _today().date()), sys.stdout,
               by_company=args.by_company, conn=conn, season=args.season)  # fmt: skip
    return 0


def _dispute_open(args: argparse.Namespace) -> int:
    settings = review_settings_from_env()
    with psycopg.connect(settings.database_url, autocommit=True) as conn, conn.transaction():
        dispute = open_dispute(conn, args.finding, args.raised_by, args.summary, settings.reviewer)
    print(f"dispute {dispute} opened on finding {args.finding}")
    return 0


def _dispute_close(args: argparse.Namespace) -> int:
    settings = review_settings_from_env()
    with psycopg.connect(settings.database_url, autocommit=True) as conn, conn.transaction():
        close_dispute(conn, args.dispute, args.outcome, settings.reviewer, args.reason)
    print(f"dispute {args.dispute} closed: {args.outcome}")
    return 0


def _guarded(action: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    def run(args: argparse.Namespace) -> int:
        try:
            return action(args)
        except (ConfigError, QualityError, FindingError) as error:
            print(f"quality: {error}", file=sys.stderr)
            return 1

    return run


def register(subparsers: SubParsers) -> None:
    """Add the `quality` command and its subcommands to the `obr` parser.

    Args:
        subparsers: The object returned by the top-level `add_subparsers`.
    """
    parser = subparsers.add_parser(
        "quality", help="Check vote disclosures in two tiers, review misses, and report."
    )
    commands = parser.add_subparsers(dest="quality_command", required=True)
    year = _today().year

    def add(
        name: str, help_text: str, action: Callable[[argparse.Namespace], int]
    ) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--season", type=int, default=year, help="the meetings' year")
        sub.set_defaults(func=_guarded(action))
        return sub

    add("check", "Run every check over the season (no API calls).", _check)
    review = add("review", "Confirm or dismiss misses (needs OBR_REVIEWER).", _review)
    review.add_argument("--check", help="only this check id")
    show = add("show", "Print a company's results for the season.", _show)
    show.add_argument("ticker")
    dispute = commands.add_parser(
        "dispute", help="Record a correction request on a public finding (needs OBR_REVIEWER)."
    )
    disputes = dispute.add_subparsers(dest="dispute_command", required=True)
    opened = disputes.add_parser("open", help="Open a dispute; the finding shows as disputed.")
    opened.add_argument("finding", type=int, help="the finding's id")
    opened.add_argument("--raised-by", required=True, choices=("company", "public", "reviewer"))
    opened.add_argument(
        "--summary",
        required=True,
        help="what the request says; shown publicly, so state it neutrally and leave out "
        "personal details",
    )
    opened.set_defaults(func=_guarded(_dispute_open))
    closed = disputes.add_parser(
        "close", help="Close a dispute: the finding is upheld or withdrawn."
    )
    closed.add_argument("dispute", type=int, help="the dispute's id")
    closed.add_argument("--outcome", required=True, choices=("upheld", "withdrawn"))
    closed.add_argument(
        "--reason",
        required=True,
        help="why; shown publicly, so state it as a neutral fact about the filing",
    )
    closed.set_defaults(func=_guarded(_dispute_close))
    report = add("report", "Print the season's counts per check.", _report)
    report.add_argument("--by-company", action="store_true", help="also per company, per check")
